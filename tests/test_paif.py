"""`pydependencycheck check`: PAIF hand-over, linked to the DAGs that use each package."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from pydependencycheck.cli import cli
from pydependencycheck.imports import FileUsage, import_names
from pydependencycheck.scanner import DependencyScanner

SCHEMA = json.loads((Path(__file__).parent / "paif-1.0.schema.json").read_text())


def _validate(doc: dict) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(doc, SCHEMA)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "requirements.txt").write_text(
        "PyYAML==6.0.1\nrequests==2.31.0\nbeautifulsoup4==4.12.0\nunusedpkg==1.0\n"
    )
    dags = tmp_path / "dags"
    dags.mkdir()
    (dags / "orders.py").write_text(
        "import yaml\nimport requests\nfrom bs4 import BeautifulSoup\nfrom airflow import DAG\n"
        "with DAG('orders_daily') as dag:\n    pass\n"
    )
    (dags / "billing.py").write_text(
        "import requests\nfrom airflow.decorators import dag\n@dag(schedule=None)\ndef billing():\n    pass\n"
    )
    return tmp_path


def _check(project, *extra, network=None):
    runner = CliRunner()
    args = ["check", "--path", str(project), *extra]
    if network is None:
        result = runner.invoke(cli, args)
    else:
        licenses, stale = network
        with patch("pydependencycheck.licenses.LicenseAnalyzer.analyze_project_licenses", return_value=licenses), patch(
            "pydependencycheck.health.PackageStalenessChecker.find_stale_packages", return_value=stale
        ), patch("pydependencycheck.scanner.DependencyScanner.check_vulnerabilities", return_value=[]):
            result = runner.invoke(cli, args)
    return result


def test_renamed_imports_are_not_reported_unused(project):
    scanner = DependencyScanner(str(project))
    scanner.scan()
    assert [d["name"] for d in scanner.find_dead_dependencies()] == ["unusedpkg"]
    assert "yaml" in import_names("PyYAML") and "bs4" in import_names("beautifulsoup4")


def test_usage_finds_files_and_dags(project):
    usage = FileUsage(str(project))
    assert usage.files_using("requests") == ["dags/billing.py", "dags/orders.py"]
    assert usage.dags_using("requests") == ["billing", "orders_daily"]
    assert usage.dags_using("PyYAML") == ["orders_daily"]


def test_offline_check_is_valid_paif(project):
    result = _check(project, "--offline", "--fail-on", "never")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    _validate(doc)
    rules = {(f["rule_id"], f["resource"]["id"]) for f in doc["findings"]}
    assert ("DEPCHECK.UNUSED", "pypi.package:unusedpkg") in rules
    assert ("DEPCHECK.UNUSED", "pypi.package:pyyaml") not in rules
    assert ("DEPCHECK.COVERAGE.OFFLINE", f"python.project:{project.name}") in rules
    assert doc["scope"]["key"].startswith("python.project:")
    assert not any(f["rule_id"].startswith("DEPCHECK.VULN") for f in doc["findings"])


def test_licence_and_stale_findings_reach_the_dags(project, tmp_path):
    licenses = {
        "packages": [
            {"name": "pyyaml", "licenses": ["MIT"], "risk": "permissive"},
            {"name": "requests", "licenses": ["GPL-3.0"], "risk": "copyleft"},
            {"name": "beautifulsoup4", "licenses": [], "risk": "unknown"},
            {"name": "unusedpkg", "licenses": ["Proprietary"], "risk": "restricted"},
        ]
    }
    out = tmp_path / "out" / "deps.paif.json"
    result = _check(
        project, "--output", str(out), "--used-by", "beam.pipeline:jobs/x.py", network=(licenses, ["requests"])
    )
    assert result.exit_code == 1  # restricted licence is high
    doc = json.loads(out.read_text())
    _validate(doc)
    by_rule = {}
    for f in doc["findings"]:
        by_rule.setdefault(f["rule_id"], []).append(f)
    copyleft = by_rule["DEPCHECK.LICENSE.COPYLEFT"][0]
    related = {(r["id"], r["relation"]) for r in copyleft["related_resources"]}
    assert ("airflow.dag:orders_daily", "downstream") in related
    assert ("airflow.dag:billing", "downstream") in related
    assert ("file:dags/orders.py", "downstream") in related
    assert ("beam.pipeline:jobs/x.py", "downstream") in related
    assert (f"python.project:{project.name}", "part_of") in related
    assert by_rule["DEPCHECK.LICENSE.RESTRICTED"][0]["severity"] == "high"
    assert "could not be determined" in by_rule["DEPCHECK.LICENSE.UNKNOWN"][0]["message"]
    assert by_rule["DEPCHECK.STALE"][0]["resource"]["id"] == "pypi.package:requests"


def test_bad_input_exits_2_with_a_reason(project, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = _check(empty, "--offline")
    assert result.exit_code == 2
    assert "no requirements.txt" in result.stderr
    result = _check(project, "--offline", "--used-by", "orders")
    assert result.exit_code == 2


def test_sbom_and_vex_point_to_pydeepmesh(project, tmp_path):
    result = CliRunner().invoke(cli, ["export", "--path", str(project), "--output", str(tmp_path / "s.json")])
    assert result.exit_code == 0
    assert "pydeepmesh sbom" in result.stderr


def test_scan_json_says_who_imports_each_package(project, tmp_path):
    out = tmp_path / "scan.json"
    result = CliRunner().invoke(cli, ["scan", "--path", str(project), "--format", "json", "--output", str(out)])
    assert result.exit_code == 0, result.output
    doc = json.loads(out.read_text())
    assert doc["project"]["name"] == project.name
    used = {d["name"].lower(): d["used_by"] for d in doc["dependencies"]}
    assert used["requests"] == {
        "files": [str(Path("dags/billing.py")), str(Path("dags/orders.py"))],
        "dags": ["billing", "orders_daily"],
    }
    assert used["pyyaml"]["dags"] == ["orders_daily"]  # imported as yaml
    assert used["unusedpkg"] == {"files": [], "dags": []}
