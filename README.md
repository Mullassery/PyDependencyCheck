# PyDependencyCheck

<!-- badges:start -->
[![PyPI Version](https://img.shields.io/pypi/v/pydependencycheck?logo=pypi&logoColor=white)](https://pypi.org/project/pydependencycheck/)
[![PyPI Downloads](https://img.shields.io/pypi/dm/pydependencycheck?label=downloads%2Fmonth&logo=pypi&logoColor=white)](https://pypistats.org/packages/pydependencycheck)
[![Python Versions](https://img.shields.io/pypi/pyversions/pydependencycheck?logo=python&logoColor=white)](https://pypi.org/project/pydependencycheck/)
[![License](https://img.shields.io/github/license/Mullassery/PyDependencyCheck)](https://github.com/Mullassery/PyDependencyCheck/blob/main/LICENSE)

[![CI](https://github.com/Mullassery/PyDependencyCheck/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Mullassery/PyDependencyCheck/actions/workflows/ci.yml)
[![Rust](https://img.shields.io/badge/rust-stable-orange.svg)](https://www.rust-lang.org/)

[![GitHub Stars](https://img.shields.io/github/stars/Mullassery/PyDependencyCheck?style=social)](https://github.com/Mullassery/PyDependencyCheck/stargazers)
[![GitHub Forks](https://img.shields.io/github/forks/Mullassery/PyDependencyCheck?style=social)](https://github.com/Mullassery/PyDependencyCheck/forks)
[![Last Commit](https://img.shields.io/github/last-commit/Mullassery/PyDependencyCheck)](https://github.com/Mullassery/PyDependencyCheck/commits/main)
[![Open Issues](https://img.shields.io/github/issues/Mullassery/PyDependencyCheck)](https://github.com/Mullassery/PyDependencyCheck/issues)
<!-- badges:end -->

Dependency intelligence and supply-chain security for Python projects. Scan dependencies, track provenance, detect unused packages, check licenses, generate signed SBOMs, and gate CI builds.

> **Not to be confused with [PyDeepMesh](../PyDeepMesh):** PyDeepMesh builds repository dependency graphs and matches advisories across ecosystems; PyDependencyCheck explains *why* each Python dependency exists, who added it, and whether it is used.

> **Not affiliated with [OWASP Dependency-Check](https://owasp.org/www-project-dependency-check/):** the names are similar, but OWASP Dependency-Check is a separate multi-language SCA tool. PyDependencyCheck is a Python-specific CLI focused on provenance and governance.

## CI Exit Codes & Failure Modes

`PyDependencyCheck`, `PyTaskWireCheck`, `CodeAtlas` and `PyBeamGuard` use the same exit codes:

| Code | Meaning | In CI |
| --- | --- | --- |
| `0` | **Pass**: the check covered all its inputs and nothing reached the threshold | Continue |
| `1` | **Policy violation**: the check covered all its inputs and a finding reached the threshold | Fix the finding |
| `2` | **No verdict**: bad flag or config, missing or unreadable input, parse error, failed lookup, or crash | Fix the run |
| `130` | Interrupted (`Ctrl-C`) | Run again |

- `2` wins over `1`: if part of the input could not be checked, the result is `2` even when there are findings.
- Settings that relax the threshold, such as `--fail-on never`, turn off `1`, never `2`.
- An input you name but that is missing is an error. It is not treated as empty.

In PyDependencyCheck:

- **`1`**: `gate` misses a limit, `check` has a finding at `--fail-on` (default `high`), or `licenses --fail-on-restricted` finds a restricted license.
- **`2`**: a dependency file is missing or cannot be parsed, OSV or PyPI does not answer, or `drift` has no baseline. `check` still writes its report, with a `DEPCHECK.SCAN.FAILED` finding.
- **Can still be `0`**: `--offline` skips the OSV and PyPI lookups because you asked it to. Packages without an exact version are not checked for vulnerabilities, and Pipfiles are not read; both are printed as notes. A source file that cannot be parsed is a low finding (`DEPCHECK.SOURCE.UNPARSED`).

## Which project do I need?

Part of the Mullassery open-source family. These tools have similar names — here is the short version of who does what:

| If you need to… | Use |
| --- | --- |
| Build a repository's dependency graph and match it against vulnerability advisories (Python, Rust, Node, containers) | [PyDeepMesh](../PyDeepMesh) |
| Understand *why* a Python dependency exists, who added it, and whether it is actually used | [PyDependencyCheck](../PyDependencyCheck) |
| Statically analyze a **dbt** project (risky tests, test blast radius, cost) | [PyDBTGuard](../PyDBTGuard) |
| Statically analyze **Apache Beam / Dataflow** pipelines (cost, hot keys, reliability) | [PyBeamGuard](../PyBeamGuard) |
| Validate **Airflow** DAGs and dbt runs | [PyAirflowTester](../PyAirflowTester) |
| Simulate cascading-failure **blast radius** across infrastructure, data pipelines, and AI systems | [PyBlastRadius](../PyBlastRadius) |
| Check the **quality of the data itself** at runtime (schema, drift, anomalies) | [StatGuardian](../StatGuardian) |
| Discover **devices, services, and vulnerabilities on a network** | [PyNetworkIntel](../PyNetworkIntel) |
| Discover and score **API security** risk (real traffic, agent/MCP, Cedar policy) | [PyAPICheck](../PyAPICheck) |
| Trace and root-cause **AI agent** failures | [PyAgentHound](../PyAgentHound) |
| Diagnose **RAG retrieval** failures | [PyVectorHound](../PyVectorHound) |
| Orchestrate **local, dependency-aware tasks** (DAG scheduler + content-addressed cache) | [PyTaskWireCheck](../PyTaskWireCheck) |

[Browse all projects →](../Mullassery-profile)

## What it is

PyDependencyCheck helps you understand not just *what* you depend on, but *why* it's there and whether your dependency set is healthy. It combines dependency parsing, graph analysis, OSV vulnerability scanning, Git provenance, and licensing checks into a single CLI. A Rust core powers parsing, graph algorithms, and vulnerability lookups, wrapped in Python.

## 30-second example

Example output from this repository's `test_project/` (commit metadata is real):

```bash
$ pydependencycheck why requests
requests
  Version: ==2.32.0
  Source: test_project/requirements.txt

Introduced by:
  Commit: 09fa4f3
  Author: Georgi Mammen Mullassery
  Date: 2026-08-03 01:55:27
  Message: Initial PyDependencyCheck scaffold: Rust core + Python CLI, 5-phase roadmap
```

`why` and `trace` reconstruct provenance from real Git history. See [Provenance](docs/provenance.md).

## Features / Highlights

- **CI gating**: `pydependencycheck gate --min-health` exits `1` with GitHub Actions annotations when a limit is missed.
- **Provenance**: `why` and `trace` show who added/changed a dependency and full git history.
- **Vulnerability scanning**: Checks against OSV (Open Source Vulnerabilities) in real time.
- **Unused dependency detection**: AST-based detection of unused packages in your codebase.
- **License compliance**: Check dependencies against your project's license for compatibility.
- **Signed SBOMs**: Export CycloneDX or SPDX with RSA-SHA256 signatures.
- **Health scoring**: Aggregates vulnerabilities, staleness, dead dependencies, and complexity into a single score.
- **Multi-format output**: Tables, JSON, HTML, or Markdown for integration with CI/reporting.

## Who it's for / Use cases

- **CI/CD enforcement**: Block merges when dependency health drops below acceptable thresholds.
- **Security auditing**: Identify vulnerable packages and understand their impact.
- **Dependency hygiene**: Find and remove unused dependencies to reduce attack surface.
- **Compliance reporting**: Generate signed SBOMs and license reports for audits.
- **Open-source maintenance**: Track when dependencies were added and why.

## What it is not

- **Not pip-audit**: Shares vulnerability scanning but also includes provenance, unused detection, licensing, SBOM signing, and gating. These are different tools with overlapping features.
- **Limited file discovery**: Focuses on `requirements.txt`, `pyproject.toml`, `setup.py`, `setup.cfg`. Projects that don't use these or have complex multi-project setups may need careful path handling.
- **Exact-pin remediation**: `remediate` only updates exact `==` pins to OSV fix versions; version ranges are not modified.
- **Transitive scope varies**: The `scan`/`health` view is based on parsed manifest files and detected dependencies; installed transitive resolution depends on context.

## Project status

PyDependencyCheck is in beta (v1.6.0). Core features (scanning, provenance, health scoring, vulnerability checks, licensing, SBOM export, CI gating) are implemented. See [Project status](docs/status.md) for current gaps and [CHANGELOG.md](CHANGELOG.md) for recent changes.

### setup.py / setup.cfg support

Static `install_requires` and `extras_require` declarations in `setup.py`
(AST, never executed) and `setup.cfg` are now included in the dependency
graph and can be patched by `pydependencycheck remediate`. Dynamic metadata
such as `install_requires=read_requirements()` cannot be resolved statically;
the scanner emits an explicit warning instead of silently treating the
project as dependency-free.

## What is tested

**Well**: automated tests run the real code, including failures, against the real database or service it needs. **Partly**: only some paths are tested, or a local stand-in replaces the outside service. **No**: no automated test runs it. Try anything not marked **Well** with your own setup before you rely on it.

| Area | Tested | How | Not tested |
|---|---|---|---|
| Unused packages, licenses, SBOMs, reports | **Well** | Python and Rust tests | No known gap |
| Who added a package (`why`, `trace`) | **Well** | Small real git repositories made by the tests | Long histories |
| Vulnerabilities from OSV | **Partly** | Saved replies | The live service |
| Health score | **Partly** | Saved replies | Whether the score predicts problems |
| CI exit codes | **Well** | Tests run the command on missing, broken and unreadable input | Windows |
| GitHub Actions, telemetry | **Partly** | Python tests | A real workflow |

Last checked: 2026-12-29.

## CycloneDX VEX export

> Deprecated: vulnerability matching and SBOMs belong to
> [PyDeepMesh](https://github.com/Mullassery/PyDeepMesh) (`pydeepmesh audit`,
> `pydeepmesh sbom`) for every ecosystem, Python included. `vex` and `export`
> keep working and print this notice on stderr.

Export OSV findings as a CycloneDX 1.6 VEX document:

```bash
pydependencycheck vex . --output vex.json --state under_investigation
```

Without runtime reachability the default state is `under_investigation`, not
`not_affected` — missing evidence is never presented as a clean result.

## Installation

```bash
pip install pydependencycheck
```

Optional extras:

```bash
pip install "pydependencycheck[sbom,otel,visualization]"
```

Requires Python 3.8+. Wheel availability depends on the release: check the
[PyPI files for your version](https://pypi.org/project/pydependencycheck/#files)
before installing, or build from source. See [Compatibility](docs/compatibility.md).

## Quick start

```bash
# Scan current project
pydependencycheck scan

# Check health score
pydependencycheck health

# Find out why a package is installed
pydependencycheck why requests

# Trace full history of a dependency
pydependencycheck trace requests

# Check license compliance
pydependencycheck licenses --project-license MIT

# Export signed CycloneDX SBOM
pydependencycheck export --format cyclonedx --output sbom.json

# Gate CI build
pydependencycheck gate --min-health 50
```

## Commands

| Command | Purpose |
|---|---|
| `scan` | Parse manifests and show dependency overview |
| `list` | List all detected dependencies |
| `why <pkg>` | Show Git blame provenance |
| `trace <pkg>` | Show current status and Git history |
| `health` | Compute aggregate health score |
| `licenses` | License classification and compatibility |
| `remediate` | Suggest/apply fixes for vulnerable exact pins |
| `check` | Hand findings to the rest of the pipeline as PAIF (see below) |
| `export` | Export SBOM in CycloneDX/SPDX (optionally signed); deprecated, use `pydeepmesh sbom` |
| `vex` | Export OSV findings as CycloneDX VEX; deprecated, use `pydeepmesh audit` |
| `gate` | CI gate with exit code and annotations |
| `snapshot` | Save a dependency baseline |
| `drift` | Detect drift since a baseline |
| `history` | Show dependency history and trends |

### Which files and DAGs use each package (`scan --format json`)

`pydependencycheck scan --format json` (format `pypi-dependencies` version 1.1) says,
for each dependency, which source files import it and which Airflow DAGs those files
define, and names the project:

```json
{
  "format": "pypi-dependencies",
  "version": "1.1",
  "project": {"name": "depproj", "path": "/work/depproj", "unparsed_files": ["dags/bad.py"]},
  "dependencies": [
    {"name": "pyyaml", "used_by": {"files": ["dags/orders.py"], "dags": ["orders_daily"]}}
  ]
}
```

Import names are mapped to distributions through installed metadata and a table of
known renames (`yaml` is PyYAML, `bs4` is beautifulsoup4). `unparsed_files` lists source
files that could not be parsed, so their imports are missing from `used_by`. PyBlastRadius
reads this file (`pyblastradius scan pydependencycheck://scan=deps.json`), so a broken or
vulnerable package reaches the DAGs that use it.

Full flags: [Command reference](docs/commands.md).

### Findings for the rest of the pipeline (PAIF)

`pydependencycheck check` writes a [PAIF 1.0](https://github.com/Mullassery/PyTaskWireCheck/blob/main/schemas/paif-1.0.schema.json)
document, the finding format the Data Pipeline Reliability & Quality family
shares, so PyTaskWireCheck can merge it with every other tool's findings.

```bash
pydependencycheck check --path . --output deps.paif.json --project-license MIT
```

* Findings: unused packages (`DEPCHECK.UNUSED`), licence risk
  (`DEPCHECK.LICENSE.*`), stale packages (`DEPCHECK.STALE`), low health
  (`DEPCHECK.HEALTH.LOW`), and anything the scan could not cover
  (`DEPCHECK.SOURCE.UNPARSED`, `DEPCHECK.SCAN.FAILED`,
  `DEPCHECK.COVERAGE.OFFLINE`). Vulnerabilities come from PyDeepMesh.
* Each package (`pypi.package:<name>`, the same id PyDeepMesh uses) is linked
  downstream to the files that import it and to the Airflow DAGs those files
  define, so PyBlastRadius can show which pipelines a library problem reaches.
  `--used-by airflow.dag:orders_daily` adds links it cannot find itself.
* Exit codes: see [CI Exit Codes & Failure Modes](#ci-exit-codes--failure-modes).

## Known issues and deferred work

**Blocked / failed:**
- Merge with/define boundary vs PyDeepMesh; SARIF + Action.

**Rejected / deferred:**
- Duplicate multi-ecosystem scanning.

Current verified gaps: [Project status](docs/status.md). Historical detail: [`docs/internal/QUEUE_STATUS.md`](docs/internal/QUEUE_STATUS.md).

## Documentation

- [Quickstart](docs/quickstart.md)
- [Provenance: why a dependency exists](docs/provenance.md)
- [Health score](docs/health-score.md)
- [CI gating with GitHub Actions](docs/ci-gating.md)
- [SBOM export and signing](docs/sbom.md)
- [VEX export](docs/vex.md)
- [Command reference](docs/commands.md)
- [Compatibility](docs/compatibility.md)
- [Limitations](docs/limitations.md)
- [Alternatives and comparisons](docs/alternatives.md)
- [FAQ](docs/faq.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture.md)
- [Project status](docs/status.md)
- [Installation notes](.github/INSTALL.md)
- [Contributing](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)
- [Honest status / roadmap](docs/internal/ROADMAP_HONEST.md)

## Which family tools are here: `pydependencycheck family`

PyDependencyCheck is one of the 16 tools of the Data Pipeline Reliability & Quality family, which hand
findings to each other as PAIF 1.0 files ([who owns what](https://github.com/Mullassery/PyTaskWireCheck/blob/main/docs/family/ownership.md)).
`pydependencycheck family` shows, from what is on this machine:

- which of the other tools are installed (in this Python environment, or on `PATH`), their
  versions and what each one covers; a tool found on `PATH` that cannot run is reported as
  broken, with the reason;
- which pipeline phases none of the installed tools covers, and which tool would;
- each tool's newest report in the findings inbox (`PAIF_OUTPUT_DIR`, or `--inbox DIR`):
  when it ran, which command, and how many findings of each severity.

```bash
pydependencycheck family              # readable report
pydependencycheck family --json       # family-report/1 JSON
pydependencycheck family --no-probe   # do not run '<tool> --version' on the tools found
```

It exits 0, or 2 when `--inbox` names a directory that does not exist. Every PAIF report PyDependencyCheck writes carries the
same view, without running anything, under `provenance.family`; `PAIF_FAMILY=0` leaves it
out.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for details.
