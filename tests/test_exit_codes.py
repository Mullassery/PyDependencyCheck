"""The CI exit-code contract: 0 pass, 1 policy violation, 2 no verdict.

See "CI Exit Codes & Failure Modes" in the README. Anything missing, unreadable
or unreachable has to be 2; it must never look like a pass.
"""

import json
import subprocess
import sys
from unittest.mock import patch

import pytest
import requests
from click.testing import CliRunner
from pydependencycheck.cli import cli
from pydependencycheck.scanner import DependencyScanner

pytest.importorskip("pydependencycheck._pydependencycheck")

OSV = "pydependencycheck._pydependencycheck.security.scan_package"


def run(*args):
    return CliRunner().invoke(cli, [str(a) for a in args])


def run_main(*args, code=None):
    """The real process, because main() is what maps crashes to 2."""
    program = code or "from pydependencycheck.cli import main; main()"
    return subprocess.run([sys.executable, "-c", program, *map(str, args)], capture_output=True, text=True, timeout=60)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "requirements.txt").write_text("requests==2.32.0\n")
    (tmp_path / "app.py").write_text("import requests\n")
    return tmp_path


def test_gate_pass_and_violation(project):
    assert run("gate", "--path", project, "--offline").exit_code == 0
    assert run("gate", "--path", project, "--offline", "--min-health", "101").exit_code == 1


BROKEN = {
    "nothing to scan": {},
    "only an unsupported file": {"Pipfile": "[packages]\nrequests = '*'\n"},
    "only a lock file": {"poetry.lock": ""},
    "broken TOML": {"pyproject.toml": "[project\ndependencies = ["},
    "wrong type": {"pyproject.toml": '[project]\nname = "x"\ndependencies = "requests"\n'},
    "bad requirement in pyproject": {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["requests 2.0"]\n'},
    "merge conflict": {"requirements.txt": "<<<<<<< HEAD\nrequests==2.0\n=======\n"},
    "broken setup.py": {"setup.py": "setup(install_requires=["},
    "broken setup.cfg": {"setup.cfg": "install_requires = x\n"},
    "computed install_requires": {"setup.py": "from setuptools import setup\nsetup(install_requires=read())\n"},
    "missing include": {"requirements.txt": "requests==2.0\n-r base.txt\n"},
    "only an unread include": {"requirements.txt": "-r deps/base.in\n", "deps/base.in": "requests\n"},
}


@pytest.mark.parametrize("files", BROKEN.values(), ids=BROKEN.keys())
@pytest.mark.parametrize(
    "command", [["gate", "--offline"], ["check", "--offline", "--fail-on", "never"], ["health", "--offline"], ["scan"]]
)
def test_missing_or_unparseable_input_is_2(tmp_path, files, command):
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    result = run(*command, "--path", tmp_path)
    assert result.exit_code == 2, result.output
    assert "error:" in result.stderr


def test_non_utf8_requirements_is_2(tmp_path):
    (tmp_path / "requirements.txt").write_bytes("requests==2.0\n".encode("utf-16"))
    assert run("gate", "--path", tmp_path, "--offline").exit_code == 2


def test_valid_requirement_syntax_is_not_an_error(tmp_path):
    (tmp_path / "constraints.txt").write_text("idna<4\n")
    (tmp_path / "requirements.txt").write_text(
        "# comment\n--index-url https://example.invalid/simple\n-c constraints.txt\n"
        "requests[socks]>=2.0,<3 ; python_version >= '3.8'  # why\n"
        "flask==3.0.0 \\\n    --hash=sha256:abc \\\n    --hash=sha256:def\n"
        "a\nzope.interface~=5.0\nx===1.0\npkg @ https://example.invalid/pkg.whl\n"
        "git+https://example.invalid/repo.git\n./local\nurllib3 (>=1.0)\n"
    )
    scanner = DependencyScanner(str(tmp_path))
    scanner.scan()
    assert scanner.errors == []
    assert len(scanner.notes) == 2  # the two that name no package


def test_empty_but_readable_manifest_passes(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = []\n')
    (tmp_path / "uv.lock").write_text("")
    result = run("gate", "--path", tmp_path, "--offline")
    assert result.exit_code == 0, result.output
    assert "uv.lock is not read" in result.stderr


def test_osv_outage_is_2_not_a_clean_bill(project):
    with patch(OSV, side_effect=RuntimeError("no route")), patch(
        "pydependencycheck.health.PackageStalenessChecker.find_stale_packages", return_value=[]
    ):
        for command in (["gate"], ["health"], ["remediate"]):
            result = run(*command, "--path", project)
            assert result.exit_code == 2, result.output
            assert "OSV" in result.stderr
            assert "PASSED" not in result.output


def test_incomplete_beats_violation(project):
    """1 promises a complete result, so a failed lookup wins over a low score."""
    with patch(OSV, side_effect=RuntimeError("no route")), patch(
        "pydependencycheck.health.PackageStalenessChecker.find_stale_packages", return_value=[]
    ):
        assert run("gate", "--path", project, "--min-health", "101").exit_code == 2


@pytest.mark.parametrize("status,expected", [(503, 2), (404, 0)])
def test_licence_lookup_failure(project, status, expected):
    response = requests.Response()
    response.status_code = status
    with patch("pydependencycheck.licenses.requests.get", return_value=response):
        assert run("licenses", "--path", project, "--fail-on-restricted").exit_code == expected


def test_check_still_writes_the_document_when_incomplete(tmp_path):
    (tmp_path / "requirements.txt").write_text("requests==2.0\n!!!\n")
    out = tmp_path / "out.json"
    assert run("check", "--path", tmp_path, "--offline", "--output", out).exit_code == 2
    rules = [f["rule_id"] for f in json.loads(out.read_text())["findings"]]
    assert "DEPCHECK.SCAN.FAILED" in rules


def test_drift_without_a_snapshot_is_2(project):
    with patch("pydependencycheck.storage.SnapshotStorage.get_latest_snapshot", return_value=None):
        assert run("drift", "--path", project).exit_code == 2


@pytest.mark.parametrize("args", [[], ["gate", "--nope"], ["gate", "--path", "/no/such/dir"], ["nope"]])
def test_usage_errors_are_2(args):
    assert run_main(*args).returncode == 2


def test_help_and_version_are_0():
    assert run_main("--help").returncode == 0
    assert run_main("--version").returncode == 0


@pytest.mark.parametrize("raised,expected", [("RuntimeError('boom')", 2), ("KeyboardInterrupt()", 130)])
def test_crash_is_2_and_interrupt_is_130(project, raised, expected):
    code = (
        "import pydependencycheck.cli as c\n"
        f"def boom(*a, **k): raise {raised}\n"
        "c._compute_health = boom\nc.main()"
    )
    result = run_main("gate", "--path", project, code=code)
    assert result.returncode == expected, result.stderr


def test_family_code_reaches_the_shell(tmp_path):
    assert run_main("family", "--inbox", tmp_path / "missing").returncode == 2
