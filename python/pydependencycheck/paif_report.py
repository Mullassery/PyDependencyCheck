"""PyDependencyCheck results as PAIF 1.0 findings (``pydependencycheck check``).

What this tool hands over, and only this (see the family's ownership map):

* ``DEPCHECK.UNUSED``: a declared distribution no file imports.
* ``DEPCHECK.STALE``: no release on PyPI for over a year.
* ``DEPCHECK.LICENSE.RESTRICTED`` / ``COPYLEFT`` / ``UNKNOWN`` / ``CONFLICT``.
* ``DEPCHECK.HEALTH.LOW``: the project's health score is under ``--min-health``.
* ``DEPCHECK.SOURCE.UNPARSED``: a Python file that could not be read, so its
  imports are not counted.
* ``DEPCHECK.COVERAGE.OFFLINE``: ``--offline`` skipped the PyPI checks.

Vulnerability matching belongs to PyDeepMesh, so it is not emitted here.

Resources are ``pypi.package:<normalized name>`` (PyDeepMesh uses the same
ids, so both tools' findings on a package meet), ``part_of`` the
``python.project:<name>``. Each package is linked ``downstream`` to the files
that import it and to the Airflow DAGs those files define
(``airflow.dag:<dag_id>``), so a problem in a library reaches the pipelines
that run it in PyBlastRadius and in the merged report.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

from . import _paif
from .imports import FileUsage, normalize

TOOL = "PyDependencyCheck"
CATEGORY = "supply_chain"
_MAX_FILES = 25
_LICENSE_RULES = {
    "restricted": ("DEPCHECK.LICENSE.RESTRICTED", "high"),
    "copyleft": ("DEPCHECK.LICENSE.COPYLEFT", "medium"),
    "unknown": ("DEPCHECK.LICENSE.UNKNOWN", "low"),
}


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("pydependencycheck")
    except Exception:  # pragma: no cover - uninstalled checkout
        return "0.0.0+unknown"


def project_name(path: str) -> str:
    """``[project] name`` from pyproject.toml, else the directory name."""
    pyproject = os.path.join(path, "pyproject.toml")
    if os.path.isfile(pyproject):
        with open(pyproject, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        section = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
        name = section and re.search(r"^name\s*=\s*[\"']([^\"']+)[\"']", section.group(1), re.M)
        if name:
            return name.group(1)
    return os.path.basename(os.path.abspath(path)) or "project"


def package_id(name: str) -> str:
    return f"pypi.package:{normalize(name)}"


def new_document(command: Sequence[str], path: str, inputs: Sequence[str]) -> _paif.PaifDocument:
    return _paif.PaifDocument(
        TOOL,
        _version(),
        command=command,
        inputs=inputs,
        scope=_paif.scope_from(key="python.project:" + os.path.abspath(path)),
    )


class Builder:
    """Adds one project's findings, each linked to where the package is used."""

    def __init__(self, doc: _paif.PaifDocument, path: str, usage: FileUsage, extra_used_by: Iterable[str] = ()):
        self.doc = doc
        self.path = path
        self.usage = usage
        self.project = "python.project:" + project_name(path)
        self.extra = list(extra_used_by)

    def related(self, name: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = [{"id": self.project, "relation": "part_of"}]
        for dag in self.usage.dags_using(name):
            out.append({"id": f"airflow.dag:{dag}", "relation": "downstream", "distance": 1})
        for rid in self.extra:
            out.append({"id": rid, "relation": "downstream", "distance": 1})
        for f in self.usage.files_using(name)[:_MAX_FILES]:
            out.append({"id": f"file:{f}", "relation": "downstream", "distance": 1})
        return out

    def _evidence(self, dep: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
        files = self.usage.files_using(dep["name"])
        evidence = {
            "package": dep["name"],
            "version_spec": dep.get("version"),
            "declared_in": dep.get("source") or dep.get("file"),
            "direct": bool(dep.get("direct", True)),
            "importing_files": len(files),
            "airflow_dags": self.usage.dags_using(dep["name"]),
        }
        evidence.update(extra)
        return {k: v for k, v in evidence.items() if v is not None}

    def add(self, rule: str, severity: str, dep: Dict[str, Any], message: str, recommendation: str, **extra: Any):
        return self.doc.add(
            rule,
            severity,
            CATEGORY,
            package_id(dep["name"]),
            message,
            evidence=self._evidence(dep, **extra),
            recommendation=recommendation,
            related=self.related(dep["name"]),
            resource_name=dep["name"],
        )

    # -- findings ---------------------------------------------------------

    def unused(self, deps: Sequence[Dict[str, Any]], dead: Sequence[Dict[str, str]]) -> None:
        by_name = {normalize(d["name"]): d for d in deps}
        for item in dead:
            if item.get("confidence") != "High":
                continue  # Medium/Low mean "imported once": used, not unused
            dep = by_name.get(normalize(item["name"]), {"name": item["name"]})
            self.add(
                "DEPCHECK.UNUSED",
                "low",
                dep,
                f"{dep['name']} is declared but no Python file under {self.path} imports it.",
                "Remove it from the requirements, or move it to an optional/dev group if it is a "
                "plugin or CLI that is used without an import.",
                confidence="high",
            )

    def stale(self, deps: Sequence[Dict[str, Any]], stale_names: Sequence[str], threshold_days: int) -> None:
        by_name = {normalize(d["name"]): d for d in deps}
        for name in stale_names:
            dep = by_name.get(normalize(name), {"name": name})
            self.add(
                "DEPCHECK.STALE",
                "low",
                dep,
                f"{name} has had no release on PyPI in over {threshold_days} days.",
                "Check that it is still maintained; plan a replacement if it is abandoned.",
                stale_after_days=threshold_days,
            )

    def licenses(
        self,
        deps: Sequence[Dict[str, Any]],
        report: Dict[str, Any],
        conflicts: Sequence[str],
        project_license: Optional[str],
    ) -> None:
        by_name = {normalize(d["name"]): d for d in deps}
        for pkg in report.get("packages", []):
            rule = _LICENSE_RULES.get(pkg.get("risk"))
            if not rule:
                continue
            dep = by_name.get(normalize(pkg["name"]), {"name": pkg["name"]})
            names = ", ".join(pkg.get("licenses") or []) or "none found"
            if pkg["risk"] == "unknown":
                message = (
                    f"The licence of {pkg['name']} could not be determined (PyPI metadata: {names}); "
                    "it may be missing, non-standard, or PyPI was unreachable."
                )
            else:
                message = f"{pkg['name']} is {pkg['risk']}-licensed ({names})."
            self.add(
                rule[0],
                rule[1],
                dep,
                message,
                "Confirm the licence with legal before shipping, or replace the package.",
                licenses=list(pkg.get("licenses") or []),
                license_risk=pkg["risk"],
            )
        for conflict in conflicts:
            self.doc.add(
                "DEPCHECK.LICENSE.CONFLICT",
                "high",
                CATEGORY,
                self.project,
                f"A dependency licence conflicts with the project licence {project_license}: {conflict}",
                evidence={"project_license": project_license, "conflict": conflict},
                recommendation="Replace the dependency, or relicense with legal's agreement.",
                discriminator=conflict,
            )

    def health(self, score: Any, min_health: int, offline: bool) -> None:
        if score.score >= min_health:
            return
        self.doc.add(
            "DEPCHECK.HEALTH.LOW",
            "medium",
            CATEGORY,
            self.project,
            f"Dependency health is {score.score}/100 ({score.rating}), under the minimum of {min_health}.",
            evidence={
                "score": score.score,
                "rating": score.rating,
                "min_health": min_health,
                "components": {
                    "vulnerabilities": score.vulnerabilities_score,
                    "maintenance": score.maintenance_score,
                    "complexity": score.complexity_score,
                    "quality": score.quality_score,
                },
                "issues": list(score.issues or []),
                "offline": offline,
            },
            recommendation="; ".join(score.recommendations or []) or "Work through the other findings first.",
        )

    def unparsed(self) -> None:
        for rel, error in sorted(self.usage.unparsed.items()):
            self.doc.add(
                "DEPCHECK.SOURCE.UNPARSED",
                "low",
                CATEGORY,
                f"file:{rel}",
                f"{rel} could not be parsed ({error}); its imports are not counted, so packages "
                "used only there may be reported as unused.",
                evidence={"error": error},
                recommendation="Fix the file, or exclude it from the project path.",
                path=rel,
                related=[{"id": self.project, "relation": "part_of"}],
            )

    def scan_errors(self, errors: Sequence[str]) -> None:
        for error in errors:
            self.doc.add(
                "DEPCHECK.SCAN.FAILED",
                "medium",
                CATEGORY,
                self.project,
                f"Part of the dependency scan did not run: {error}. Its findings are missing from this report.",
                evidence={"error": error},
                recommendation="Reinstall pydependencycheck with its native extension and run again.",
                discriminator=error,
            )

    def offline(self) -> None:
        self.doc.add(
            "DEPCHECK.COVERAGE.OFFLINE",
            "info",
            CATEGORY,
            self.project,
            "--offline: licence and staleness checks (PyPI) were skipped; only unused packages "
            "and the offline health score were checked.",
            evidence={"skipped": ["licenses", "staleness"]},
            recommendation="Run without --offline where PyPI is reachable.",
        )


def exit_code(doc: _paif.PaifDocument, fail_on: str) -> int:
    if fail_on == "never" or doc.worst is None:
        return 0
    return int(_paif.SEVERITIES.index(doc.worst) <= _paif.SEVERITIES.index(fail_on))
