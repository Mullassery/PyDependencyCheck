# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

This file was started 2026-09-20. No changelog was kept before that date, so
entries for `v0.1.0`, `v1.0.0`, and `v1.4.0` are not reconstructed here to
avoid fabricating history — see `git log` and the
[GitHub tags](../PyDependencyCheck/tags) for the
real commit-level history of those releases, and
[docs/internal/ROADMAP_HONEST.md](docs/internal/ROADMAP_HONEST.md) for what's actually verified working
in the current release.

## [Unreleased]

### Changed
- **Breaking:** exit codes now match the other gate tools: `0` pass, `1` policy violation, `2` no
  verdict, `130` interrupted. A run that could not check everything exits `2`: a missing or
  unparseable dependency file, a failed OSV or PyPI lookup, `drift` without a baseline, `why` for
  an unknown package, a failed signature, or no command.

### Fixed
- `gate`, `health` and `check` no longer pass when a vulnerability lookup failed or a dependency
  file could not be read. `check` still writes its report, with `DEPCHECK.SCAN.FAILED`.
- The generated GitHub Actions workflow called `scan . --save-snapshot`, which is not a valid
  command line; it now calls `scan --save-snapshot`.

## [1.6.0] - 2026-12-14

### Added
- `pydependencycheck family [--json] [--inbox DIR] [--no-probe]`: which tools of the Data Pipeline
  Reliability & Quality family are installed (versions, what each covers, and any found on
  `PATH` that cannot run), which pipeline phases none of them covers, and each tool's newest
  report in the findings inbox. Every PAIF report carries the same view under
  `provenance.family` (`PAIF_FAMILY=0` leaves it out).
- `pydependencycheck check` writes unused packages, licence risk, stale packages and low health
  as PAIF on `pypi.package:<name>`, linked to the files and Airflow DAGs that import each one.
  Steps that could not run are findings (`DEPCHECK.SCAN.FAILED`, `SOURCE.UNPARSED`,
  `COVERAGE.OFFLINE`). Part of the Data Pipeline Reliability & Quality family: findings are written as PAIF 1.0, the family's shared format, and with `PAIF_OUTPUT_DIR` set a copy goes to the family's inbox, where PyTaskWireCheck merges them.
- `scan --format json` (format 1.1) adds the project and, per dependency, `used_by`: the files
  that import it and the Airflow DAGs defined in them.
- Added health-score and PyPI-staleness tests (`tests/test_health.py`).

- Added Rich dashboard rendering tests (`tests/test_dashboard.py`).

- Expanded git provenance tests for `GitIntegration` (blame, history,
  commit dependency parsing).

- `tests/test_vulnerabilities.py` covers the pure-Python OSV fallback
  client (parsing, cache, scoring, offline degradation).

### Deprecated
- `export` and `vex` print a notice naming PyDeepMesh, which owns vulnerability matching and
  SBOMs in the family. They keep working.

### Fixed
- A release with no PyPI publishing method configured (no `PYPI_API_TOKEN` secret, no trusted
  publisher) now fails, saying what is missing. Before, it passed green with nothing on PyPI.
- Unused-package detection compared PyPI names with import names, so PyYAML, beautifulsoup4,
  scikit-learn and others were reported unused. Names now go through installed metadata and a
  table of known renames.

## [1.5.1] - 2026-10-23

### Fixed
- Exported the native `ast` module and routed `setup.py`/`setup.cfg` files through the Python dependency parser.
- Fixed the source distribution to include the PyO3 binding crate so `pip install` can build from sdist.
- Correctly parse `setup.py` list literals (including constraints with commas)
  and `extras_require`, and parse multiline `setup.cfg` `install_requires` /
  `extras_require` entries while marking extras as development dependencies.

## [1.5.0] - 2026-10-19

### Added
- Static `setup.py` (AST) and `setup.cfg` dependency discovery, including
  `install_requires` and `extras_require`, with explicit warnings for dynamic
  metadata instead of silently reporting no dependencies.
- Exact-pin remediation for `setup.py` and `setup.cfg`.
- `pydependencycheck vex` export of OSV findings as CycloneDX 1.6 VEX, defaulting
  to `under_investigation` unless a stronger state is explicitly requested.

## [1.4.3] - 2026-10-17

### Fixed
- Audit remediation: security hardening, correctness fixes, and lint/CI gates.

## [1.4.2] - 2026-10-12

### Fixed
- `OsvClient::version_affected` (`crates/pydep-security/src/osv.rs`) parsed
  the version being checked with strict semver only, so a 2-component
  exact pin (`Django==4.2`, `numpy==1.24` — a fully valid, common PEP 440
  version) failed to parse and silently skipped all SEMVER/ECOSYSTEM
  range-based vulnerability matching for that dependency, falling back to
  an exact-version-list match that real-world range advisories rarely
  populate. Fixed by reusing the same `parse_lenient` 2-part-padding helper
  already applied to OSV range bounds. See `docs/internal/ROADMAP_HONEST.md` for the
  verification detail and a residual (larger, undone) PEP 440 gap this
  doesn't cover.
- `parse_constraints` (`crates/pydep-parser/src/constraint.rs`) was a
  hand-rolled, broken parser: it hardcoded every dependency's
  `version_constraint` to `None` regardless of what the file actually
  said, and extracted the package name via `line.split('=').next()`,
  which corrupts the name for any operator other than a bare `=` (e.g.
  `"requests>=2.28.0,<3.0"` produced the name `"requests>"`). Fixed by
  deleting the hand-rolled logic and delegating to the same
  `parse_pep508_requirement` `requirements.txt` parsing already uses.
- `GitIntegration.get_package_info` (`python/pydependencycheck/git_integration.py`)
  reported the wrong line number for any package that appears in a file
  with more than one `git blame` hunk: `GitPython` yields `(commit, lines)`
  per *contiguous hunk*, but the code set `info.line_no = len(lines)`
  (the hunk's own length) instead of the line's absolute position. Now
  tracks a cumulative offset across hunks.
- `LicenseAnalyzer._normalize_license` (`python/pydependencycheck/licenses.py`)
  returned the raw license string in its final fallback, so a bare SPDX
  identifier in non-canonical casing (e.g. `"mit"`, `"apache-2.0"`,
  `"bsd-3-clause"` — exactly what PyPI's `license` metadata commonly
  contains, since PEP 639 permits lowercase SPDX expressions) was never
  mapped to a canonical id and was classified `unknown` instead of
  `permissive`, since `_classify_risk`/`check_compatibility` compare with
  exact-case string equality. Now maps case-insensitively to the canonical
  SPDX id. Adds a regression test (`tests/test_licenses.py`).

## [1.4.1] - 2026-10-05

### Security
- Bumped `reqwest` 0.11→0.12 (pulls `rustls` 0.23, `rustls-webpki` 0.103,
  `hyper-rustls` 0.27, `h2` 0.4), resolving RUSTSEC-2026-0258 (h2 unbounded
  empty DATA frames), RUSTSEC-2026-0104/0098/0099 (rustls-webpki name
  constraint bugs), and RUSTSEC-2025-0134 (rustls-pemfile unmaintained).
- Bumped `pyo3` 0.21→0.29, resolving RUSTSEC-2025-0020 (buffer overflow risk
  in `PyString::from_object`). Required fixing `PyModule::new_bound` call
  sites in `crates/pydep-py/src/lib.rs` (renamed to `PyModule::new` — the
  `_bound` suffix APIs were removed once `Bound<>` became the pyo3 default)
  and opting `PySeverity`/`Vulnerability` out of the now-deprecated
  auto-derived `FromPyObject` via `#[pyclass(skip_from_py_object)]` (neither
  type is ever extracted from a Python argument, only returned to Python).
  This also unblocks the previously-failing Dependabot PR proposing the same
  pyo3 bump.
- One residual advisory, RUSTSEC-2025-0009 (`ring` 0.17.9, AES overflow-check
  panic, debug-build-only impact), could not be resolved via `cargo update`
  due to a resolver lock conflict with `cc`; left open and documented rather
  than risk destabilizing the lockfile — see docs/internal/TECHNICAL_DEBT.md TD-0005.

### Fixed
- Lint drift: 5 ruff import-sort errors and 2 `F841` unused-variable findings
  (`cryptography = pytest.importorskip(...)` pattern) in
  `tests/test_cli.py`/`tests/test_sbom.py`; 2 files reformatted by `black`
  (`scanner.py`, `tests/test_scanner.py`). Same recurring formatting-drift
  pattern already noted in the 2026-09 OSS maturity pass.
- `pyproject.toml` classifier mismatch: metadata declared `License :: Other/
  Proprietary License` while `license = "Apache-2.0"` and `LICENSE` are Apache
  2.0 (the classifier predates the 2026-09 relicense and was never updated).
  Corrected to `License :: OSI Approved :: Apache Software License`.
- `CONTRIBUTING.md` still told contributors their code would be licensed
  under a "Proprietary License" after the project relicensed to Apache-2.0.
  Corrected to reference Apache-2.0.
- CI (`ci.yml`) ran `pytest tests/ -v --cov=pydependencycheck` and then tried
  to upload `./coverage.xml` to Codecov, but no step ever generated that
  file (no `--cov-report=xml`), so the upload silently had nothing to send.
  Added `--cov-report=xml` to the test step.
- Removed a stray `[build-system]` TOML table from `Cargo.toml` (a
  copy-paste artifact from `pyproject.toml`; Cargo doesn't recognize this
  key and warned `unused manifest key: build-system` on every build).
- `Cargo.lock` was gitignored despite this crate building a `cdylib`
  (Python extension module), not a pure library — per Rust's own guidance,
  binary/application crates should commit their lockfile for reproducible
  builds. Un-ignored and committed it (verified via `cargo update --dry-run`
  that it was already up to date with `Cargo.toml`).
- `.github/INSTALL.md` said "Python 3.10+" while `pyproject.toml` and
  `README.md` both say Python 3.8+, and linked to a nonexistent `examples/`
  directory. Corrected the version and removed the dead link.
- Reformatted `python/pydependencycheck/reporters.py` and
  `python/pydependencycheck/storage.py` with `black` (whitespace only, no
  logic changes) — both had drifted out of formatting and were failing
  `black --check python/`, which the `lint` CI job runs. See
  `docs/internal/ROADMAP_HONEST.md` for why this keeps recurring and the suggested fix
  (pin `black`'s version / add a pre-commit hook).
- Bumped deprecated GitHub Actions in `.github/workflows/ci.yml` and
  `wheels.yml`: `actions/cache@v3` → `v4`, `actions/setup-python@v4` → `v5`,
  `codecov/codecov-action@v3` → `v4` (flagged by `actionlint`, which now
  passes clean on both workflow files).
- Pinned `black==25.11.0` (exact) in `pyproject.toml`'s `dev` extra and in
  `.github/workflows/ci.yml`'s `lint` job, replacing the unbounded
  `black>=23.0` / unpinned `pip install black ruff mypy`. This is the
  concrete fix for the `black --check` drift that had already recurred
  three times (see `docs/internal/ROADMAP_HONEST.md`); reproduced it again with an
  unpinned `black 26.5.1` and confirmed `25.11.0` is the version this
  repo's committed formatting actually matches, and the newest one still
  installable under the project's stated `requires-python = ">=3.8"`.
- Moved `pyproject.toml`'s `[tool.ruff]` `select`/`ignore` keys into a new
  `[tool.ruff.lint]` table — `ruff check` was printing a deprecation
  warning on every run for the old top-level location.

### Added
- `SECURITY.md`, `CODE_OF_CONDUCT.md`, `.github/dependabot.yml`,
  `.github/ISSUE_TEMPLATE/` (bug report + feature request), and
  `.github/pull_request_template.md` — none of these existed before.

### Known issue introduced by this pass (disclosed, not silently hidden)
- `codecov/codecov-action@v4` requires a `CODECOV_TOKEN` secret even for
  public repos (v3 did not strictly require one). **Confirmed 2026-09-21**
  via `gh api repos/Mullassery/PyDependencyCheck/actions/secrets`
  (`{"total_count":0,"secrets":[]}`): this repo has no secrets configured
  at all, so the "Upload coverage" step will fail on every CI run.
  `continue-on-error: true` and `fail_ci_if_error: false` are already in
  place so this degrades to a soft failure instead of turning the whole
  `python-tests` job red, but actually fixing coverage upload requires a
  maintainer to add the secret. See `docs/internal/ROADMAP_HONEST.md`.
