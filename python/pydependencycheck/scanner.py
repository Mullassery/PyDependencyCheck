"""Dependency Scanner: Orchestrates parsing, analysis, and reporting"""

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Try to import Rust backend
try:
    from . import _pydependencycheck

    HAS_RUST_BACKEND = True
except ImportError:
    HAS_RUST_BACKEND = False
    logger.warning("Rust backend not available, using pure Python (slower)")


# One requirement line pip would accept by name: `name`, optional extras, then
# nothing, a marker, a URL or a version specifier with a version.
_REQUIREMENT_LINE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?\s*(?:\[[^\]]*\])?\s*(?:$|;|@\s*\S|\(|(?:[<>]=?|[=!~]==?|===)\s*[^\s=])"
)
# Legal in a requirements file, but names no package to look up.
_UNNAMED_REQUIREMENT = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://|\.{0,2}/|\.$|\$\{|\S+\.(?:whl|zip|tar\.gz)$)")


def exact_pin_version(version_spec: Optional[str]) -> Optional[str]:
    """Extract a concrete version from a dependency's stored `version`
    field, but only when it unambiguously names one version.

    `dep["version"]` stores the *full* PEP 508 specifier as parsed
    (`"==2.25.0"`, `">=2.0.0,<3.0.0"`, `"~=8.1"`) rather than a bare
    version -- fine for display/SBOM purposes, but wrong to feed directly
    into a version-sensitive API like OSV's, which needs a real semver
    string (`"==2.25.0"` fails to parse as semver and silently matches
    nothing). Only a bare `==` pin resolves to one concrete version; any
    other operator or a comma-separated range is left out rather than
    guessed at.
    """
    if not version_spec:
        return None
    spec = version_spec.strip()
    if spec.startswith("==") and "," not in spec:
        return spec[2:].strip() or None
    # Already a bare version (no leading operator) -- some callers pass this form.
    if re.match(r"^\d", spec):
        return spec
    return None


class ScanResult:
    """Result of a dependency scan"""

    def __init__(self):
        self.dependencies: List[Dict[str, Any]] = []
        self.direct_count: int = 0
        self.transitive_count: int = 0
        self.cycles: List[List[str]] = []
        self.graph_data: Dict[str, Any] = {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dependencies": self.dependencies,
            "direct_count": self.direct_count,
            "transitive_count": self.transitive_count,
            "total_count": self.direct_count + self.transitive_count,
            "cycles": self.cycles,
        }


class DependencyScanner:
    """Main scanner class that orchestrates dependency analysis"""

    # Files to search for dependencies, in priority order
    DEPENDENCY_FILES = [
        "requirements.txt",
        "requirements-dev.txt",
        "requirements-test.txt",
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "Pipfile",
        "Pipfile.lock",
        "poetry.lock",
        "uv.lock",
    ]

    # Directories that should never be walked into when auto-detecting
    # dependency files: virtual environments and VCS/build/cache dirs
    # commonly nested inside a real project. Without this, a recursive
    # `**/requirements.txt`-style glob on "." also matches every dependency
    # manifest bundled inside an in-project venv's installed packages
    # (pip/setuptools ship their own requirements.txt/pyproject.toml test
    # fixtures), producing bogus, unrelated results.
    IGNORED_DIRS = {
        ".git",
        ".hg",
        ".svn",
        "venv",
        ".venv",
        "env",
        ".env",
        "node_modules",
        "__pycache__",
        ".tox",
        ".nox",
        "build",
        "dist",
        ".eggs",
        "site-packages",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }

    def __init__(self, project_path: str):
        self.project_path = Path(project_path).resolve()
        self.found_files: List[Path] = []
        self.parsed_deps: List[Dict[str, Any]] = []
        # Analysis steps that failed or were skipped, in words, so callers can
        # report them instead of mistaking "no result" for "nothing found".
        # Anything in here makes the run incomplete, which is exit code 2.
        self.errors: List[str] = []
        # Inputs that were seen but not read (a lock file, a computed
        # install_requires). Shown to the user; not a failure on their own.
        self.notes: List[str] = []
        # Notes that hide dependencies: a failure when nothing else declared any.
        self._unresolved: List[str] = []

    def _fail(self, message: str) -> None:
        logger.debug(message)
        if message not in self.errors:
            self.errors.append(message)

    def _note(self, message: str, *, unresolved: bool = False) -> None:
        logger.debug(message)
        if message not in self.notes:
            self.notes.append(message)
        if unresolved and message not in self._unresolved:
            self._unresolved.append(message)

    def _rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.project_path))
        except ValueError:
            return str(path)

    # Files the scanner can read. The rest of DEPENDENCY_FILES are recognised
    # so they can be named in a message, but their contents are not parsed.
    READABLE_FILES = ("pyproject.toml", "setup.py", "setup.cfg", "constraints.txt")

    def readable_files(self) -> List[Path]:
        """The dependency files found that this scanner can parse."""
        return [f for f in self.found_files if self._is_readable(f)]

    def _is_readable(self, path: Path) -> bool:
        name = path.name.lower()
        return name in self.READABLE_FILES or "requirements" in name

    def _is_ignored(self, path: Path) -> bool:
        """Check whether a path falls inside an ignored directory."""
        try:
            relative_parts = path.relative_to(self.project_path).parts
        except ValueError:
            relative_parts = path.parts
        return any(part in self.IGNORED_DIRS or part.endswith(".egg-info") for part in relative_parts)

    # Files that mark a directory as the root of its own independent Python
    # project (e.g. a self-contained example app vendored inside a larger
    # repo, each with its own pyproject.toml + requirements.txt). Real-world
    # repos are full of these -- Flask's own `examples/celery/` is one. A
    # recursive `**/requirements.txt` glob on the parent repo happily merges
    # that nested project's dependencies (amqp, celery, billiard, ...) into
    # the parent's totals as if they were the parent's own, which corrupts
    # the dependency count, health score, and SBOM for the actual project
    # being scanned. Any subdirectory containing one of these markers is
    # treated as a separate project boundary and excluded from the parent
    # scan.
    _PROJECT_ROOT_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg")

    def _find_nested_project_dirs(self) -> set:
        nested = set()
        for marker in self._PROJECT_ROOT_MARKERS:
            for marker_path in self.project_path.glob(f"**/{marker}"):
                parent = marker_path.parent
                if parent != self.project_path and not self._is_ignored(marker_path):
                    nested.add(parent)
        return nested

    def find_dependency_files(self) -> List[Path]:
        """Auto-detect dependency declaration files"""
        nested_project_dirs = self._find_nested_project_dirs()

        def _in_nested_project(path: Path) -> bool:
            return any(nested_dir == path.parent or nested_dir in path.parents for nested_dir in nested_project_dirs)

        found = []
        for pattern in self.DEPENDENCY_FILES:
            matches = list(self.project_path.glob(f"**/{pattern}"))
            found.extend(m for m in matches if not self._is_ignored(m) and not _in_nested_project(m))

        self.found_files = found
        logger.info(f"Found {len(found)} dependency files: {[f.name for f in found]}")
        if nested_project_dirs:
            logger.info(
                f"Excluded {len(nested_project_dirs)} nested project(s) from scan: "
                f"{[str(d.relative_to(self.project_path)) for d in nested_project_dirs]}"
            )
        return found

    def parse_dependencies(self) -> List[Dict[str, Any]]:
        """Parse all found dependency files using Rust backend"""
        dependencies: Dict[str, Dict[str, Any]] = {}

        for file_path in self.found_files:
            logger.info(f"Parsing {file_path.relative_to(self.project_path)}")
            self._check_file(file_path)
            deps = self._parse_file(file_path)
            for dep in deps:
                name = dep["name"]
                if name not in dependencies:
                    # "sources" tracks every file that declares this
                    # package (a dep can legitimately appear in both
                    # requirements.txt and pyproject.toml); "source"
                    # (singular) is kept as the first-seen file for
                    # backwards compatibility with callers that only
                    # display one location.
                    dep["sources"] = [dep.get("source", str(file_path))]
                    dependencies[name] = dep
                else:
                    # Merge version constraints if seen in multiple files
                    existing = dependencies[name]
                    existing.setdefault("sources", [existing.get("source", str(file_path))])
                    existing["sources"].append(dep.get("source", str(file_path)))

        self.parsed_deps = list(dependencies.values())
        return self.parsed_deps

    # File types routed through the Rust PEP 508 parser (crates/pydep-parser):
    # requirements*.txt, constraints.txt and pyproject.toml. setup.py/setup.cfg
    # use the static AST/configparser implementation in `_parse_setup_file`,
    # which also covers extras_require (the Rust setup parser does not).
    _RUST_PARSEABLE = ("constraints.txt", "pyproject.toml")

    def _check_file(self, file_path: Path) -> None:
        """Record what the parsers would otherwise drop without a word.

        The parsers skip lines they cannot read, so without this a manifest
        with a merge-conflict marker or a wrong type scans as "no dependencies".
        """
        name = file_path.name.lower()
        rel = self._rel(file_path)
        if not self._is_readable(file_path):
            self._note(f"{rel} is not read; only requirements*.txt, pyproject.toml, setup.py and setup.cfg are")
        elif name == "pyproject.toml":
            self._check_pyproject(file_path, rel)
        elif "requirements" in name or name == "constraints.txt":
            self._check_requirements(file_path, rel)

    def _check_requirements(self, file_path: Path, rel: str) -> None:
        try:
            text = file_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            return  # the parser reports it
        scanned = {f.resolve() for f in self.found_files}
        pending, start = "", 0
        for number, raw in enumerate(text.splitlines(), 1):
            if not pending:
                start = number
            if raw.rstrip().endswith("\\"):
                pending += raw.rstrip()[:-1] + " "
                continue
            line = re.sub(r"(^|\s)#.*$", "", pending + raw).strip()
            pending = ""
            include = re.match(r"^(?:-r|-c|--requirement|--constraint)[\s=]*(\S+)", line)
            if include:
                target = include.group(1)
                if "://" in target:
                    self._note(f"{rel}:{start} includes {target}, which is not read", unresolved=True)
                elif not (file_path.parent / target).is_file():
                    self._fail(f"{rel}:{start} includes {target}, which does not exist")
                elif line.startswith(("-c", "--constraint")):
                    pass  # constrains versions, declares no dependency
                elif (file_path.parent / target).resolve() not in scanned:
                    self._note(f"{rel}:{start} includes {target}, which is not read", unresolved=True)
                continue
            if not line or line.startswith("-"):
                continue
            line = re.split(r"\s--", line, maxsplit=1)[0].strip()
            if _UNNAMED_REQUIREMENT.match(line):
                self._note(f"{rel}:{start} installs {line!r}, which names no package to check", unresolved=True)
            elif not _REQUIREMENT_LINE.match(line):
                self._fail(f"{rel}:{start} is not a valid requirement: {line[:80]!r}")

    def _check_pyproject(self, file_path: Path, rel: str) -> None:
        try:
            import tomllib
        except ImportError:
            try:
                import tomli as tomllib  # type: ignore
            except ImportError:
                return  # the Rust parser still reports broken TOML
        try:
            project = tomllib.loads(file_path.read_text(encoding="utf-8")).get("project", {})
        except (OSError, ValueError):
            return  # the parser reports it
        if not isinstance(project, dict):
            self._fail(f"{rel}: [project] must be a table")
            return
        groups = {"dependencies": project.get("dependencies", [])}
        optional = project.get("optional-dependencies", {})
        if isinstance(optional, dict):
            groups.update({f"optional-dependencies.{k}": v for k, v in optional.items()})
        else:
            self._fail(f"{rel}: project.optional-dependencies must be a table")
        for key, values in groups.items():
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                self._fail(f"{rel}: project.{key} must be a list of strings")
                continue
            for value in values:
                if not _REQUIREMENT_LINE.match(value.strip()):
                    self._fail(f"{rel}: project.{key} has an invalid requirement: {value[:80]!r}")
        if "dependencies" in (project.get("dynamic") or []):
            self._note(f"{rel} computes its dependencies at build time (project.dynamic)", unresolved=True)

    def _parse_file(self, file_path: Path) -> List[Dict[str, Any]]:
        """Parse a single dependency file"""
        file_name = file_path.name.lower()
        rust_supported = "requirements" in file_name or file_name in self._RUST_PARSEABLE

        if HAS_RUST_BACKEND and rust_supported:
            try:
                return self._parse_file_rust(file_path)
            except Exception as e:
                logger.warning(f"Rust parser failed for {file_path}, falling back to Python parser: {e}")

        if "requirements" in file_name or file_name == "constraints.txt":
            return self._parse_requirements_txt(file_path)
        elif file_name == "pyproject.toml":
            return self._parse_pyproject_toml(file_path)
        elif file_name in ("setup.py", "setup.cfg"):
            return self._parse_setup_file(file_path)
        else:
            return []  # _check_file noted it

    def _parse_file_rust(self, file_path: Path) -> List[Dict[str, Any]]:
        """Parse using the Rust PEP 508 parser.

        This is the real, fully-tested parser (7 unit tests across
        requirements.rs/pyproject.rs/constraint.rs) and correctly handles
        version operators the pure-Python fallback above does not (e.g.
        `flask>=2.0.0,<3.0.0` was previously mis-parsed as a single package
        named "flask>=2.0.0,<3.0.0" with no version, since the fallback only
        ever split on "==").
        """
        source = str(file_path.relative_to(self.project_path))
        file_name = file_path.name.lower()
        rust_deps = _pydependencycheck.parser.parse_file(str(file_path))

        result = []
        for dep in rust_deps:
            # requirements-dev.txt / requirements-test.txt should still be
            # flagged as dev dependencies by filename, same as the
            # pure-Python fallback -- the Rust requirements.txt parser
            # doesn't infer this from the filename itself.
            dev = dep.dev or ("dev" in file_name or "test" in file_name)
            result.append(
                {
                    "name": dep.name,
                    "version": dep.version,
                    "source": source,
                    "direct": dep.direct,
                    "dev": dev,
                }
            )
        return result

    def _parse_requirements_txt(self, file_path: Path) -> List[Dict[str, Any]]:
        """Parse requirements.txt format"""
        dependencies = []
        try:
            content = file_path.read_text(encoding="utf-8")
            for line in content.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or line.startswith("-"):
                    continue

                # Simple parsing (full PEP 508 handled by Rust backend)
                parts = line.split("==")
                name = parts[0].strip().lower()
                version = parts[1].strip() if len(parts) > 1 else None

                dependencies.append(
                    {
                        "name": name,
                        "version": version,
                        "source": str(file_path.relative_to(self.project_path)),
                        "direct": True,
                        "dev": "dev" in file_path.name.lower(),
                    }
                )
        except Exception as e:
            self._fail(f"{self._rel(file_path)} could not be read: {e}")

        return dependencies

    def _parse_pyproject_toml(self, file_path: Path) -> List[Dict[str, Any]]:
        """Parse pyproject.toml"""
        dependencies = []
        try:
            import tomllib
        except ImportError:
            try:
                import tomli as tomllib  # type: ignore
            except ImportError:
                self._fail(
                    f"{self._rel(file_path)} could not be parsed (install tomli for a detailed error on this Python)"
                )
                return []

        try:
            content = file_path.read_text(encoding="utf-8")
            data = tomllib.loads(content)

            # PEP 621 project dependencies
            if "project" in data:
                project = data["project"]
                if "dependencies" in project:
                    for dep in project.get("dependencies", []):
                        deps = self._parse_pep508(dep, file_path, dev=False)
                        dependencies.extend(deps)

                if "optional-dependencies" in project:
                    for group, deps_list in project["optional-dependencies"].items():
                        for dep in deps_list:
                            deps = self._parse_pep508(dep, file_path, dev=True)
                            dependencies.extend(deps)

            # Poetry dependencies
            if "tool" in data and "poetry" in data["tool"]:
                poetry = data["tool"]["poetry"]
                for name, version in poetry.get("dependencies", {}).items():
                    if name != "python":
                        dependencies.append(
                            {
                                "name": name.lower(),
                                "version": str(version) if version else None,
                                "source": str(file_path.relative_to(self.project_path)),
                                "direct": True,
                                "dev": False,
                            }
                        )

        except Exception as e:
            self._fail(f"{self._rel(file_path)} could not be parsed: {e}")

        return dependencies

    def _parse_pep508(self, req: str, file_path: Path, dev: bool = False) -> List[Dict[str, Any]]:
        """Parse PEP 508 requirement string"""
        try:
            # Split on semicolon to remove markers
            req = req.split(";")[0].strip()
            # Simple extraction of name
            for op in ["==", ">=", "<=", "!=", "~=", ">"]:
                if op in req:
                    name = req.split(op)[0].strip()
                    version = req.split(op)[1].strip().split(",")[0].strip()
                    return [
                        {
                            "name": name.lower().replace("_", "-"),
                            "version": version,
                            "source": str(file_path.relative_to(self.project_path)),
                            "direct": True,
                            "dev": dev,
                        }
                    ]

            return [
                {
                    "name": req.lower().replace("_", "-"),
                    "version": None,
                    "source": str(file_path.relative_to(self.project_path)),
                    "direct": True,
                    "dev": dev,
                }
            ]
        except Exception as e:
            logger.error(f"Failed to parse requirement '{req}': {e}")
            return []

    def _parse_setup_file(self, file_path: Path) -> List[Dict[str, Any]]:
        """Parse setup.py (static AST) or setup.cfg (configparser).

        Dynamic metadata (e.g. ``install_requires=read_requirements()``) cannot
        be resolved statically.  In that case the file is skipped with a
        warning; it is never reported as dependency-free silently.
        """
        if file_path.name.lower() == "setup.cfg":
            return self._parse_setup_cfg(file_path)
        return self._parse_setup_py(file_path)

    def _dep_from_requirement(self, requirement: str, file_path: Path, *, dev: bool = False) -> List[Dict[str, Any]]:
        """Normalize one PEP 508 requirement using the existing parser."""
        requirement = requirement.strip()
        if not requirement or requirement.startswith("#"):
            return []
        parsed = self._parse_pep508(requirement, file_path, dev=dev)
        if parsed:
            return parsed
        # _parse_pep508 may return [] for unusual markers; keep a minimal
        # fallback so a declared dependency is never dropped.
        name = re.split(r"[<>=!~;\[]", requirement, maxsplit=1)[0].strip()
        if not name:
            return []
        return [
            {
                "name": name.lower().replace("_", "-"),
                "version": None,
                "source": str(file_path.relative_to(self.project_path)),
                "direct": True,
                "dev": dev,
            }
        ]

    def _parse_setup_cfg(self, file_path: Path) -> List[Dict[str, Any]]:
        """Parse [options] install_requires and extras_require from setup.cfg."""
        import configparser

        parser = configparser.ConfigParser()
        try:
            with open(file_path, encoding="utf-8") as handle:
                parser.read_file(handle)
        except Exception as e:
            self._fail(f"{self._rel(file_path)} could not be parsed: {e}")
            return []

        dependencies: List[Dict[str, Any]] = []

        def add_multiline(value: str, *, dev: bool) -> None:
            for line in value.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                dependencies.extend(self._dep_from_requirement(line, file_path, dev=dev))

        if parser.has_option("options", "install_requires"):
            add_multiline(parser.get("options", "install_requires"), dev=False)

        if parser.has_section("options.extras_require"):
            for _group, value in parser.items("options.extras_require"):
                add_multiline(value, dev=True)

        if not dependencies:
            logger.warning(
                "No static dependencies found in %s. If install_requires is "
                "computed dynamically, add a requirements file or run the "
                "scanner after installation.",
                file_path,
            )
        return dependencies

    def _parse_setup_py(self, file_path: Path) -> List[Dict[str, Any]]:
        """Statically parse a setup.py call without executing it."""
        import ast

        try:
            source = file_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(file_path))
        except Exception as e:
            self._fail(f"{self._rel(file_path)} could not be parsed: {e}")
            return []

        dependencies: List[Dict[str, Any]] = []
        found_setup_call = False

        def literal_strings(node: ast.AST) -> List[str]:
            if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                values: List[str] = []
                for elt in node.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        values.append(elt.value)
                    elif isinstance(elt, ast.BinOp) and isinstance(elt.op, ast.Add):
                        values.extend(literal_strings(elt.left))
                        values.extend(literal_strings(elt.right))
                return values
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return [node.value]
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                return literal_strings(node.left) + literal_strings(node.right)
            return []

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
            if name != "setup":
                continue
            found_setup_call = True
            for kw in node.keywords:
                if kw.arg == "install_requires":
                    if not isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)) and not literal_strings(kw.value):
                        self._note(
                            f"{self._rel(file_path)} computes install_requires, so it cannot be read", unresolved=True
                        )
                    for req in literal_strings(kw.value):
                        dependencies.extend(self._dep_from_requirement(req, file_path, dev=False))
                elif kw.arg == "extras_require" and isinstance(kw.value, ast.Dict):
                    for value_node in kw.value.values:
                        for req in literal_strings(value_node):
                            dependencies.extend(self._dep_from_requirement(req, file_path, dev=True))

        if not found_setup_call:
            logger.warning("No setup() call found in %s", file_path)
        elif not dependencies:
            logger.warning(
                "No static dependencies found in %s. If install_requires is "
                "computed dynamically, add a requirements file or run the "
                "scanner after installation.",
                file_path,
            )
        return dependencies

    def scan(self) -> ScanResult:
        """Execute full dependency scan"""
        result = ScanResult()
        self.errors, self.notes, self._unresolved = [], [], []

        # Find all dependency files
        self.find_dependency_files()

        # Parse dependencies
        self.parse_dependencies()
        result.dependencies = self.parsed_deps

        # "No dependencies" is only a result when a file that could be read said so.
        if not self.readable_files():
            seen = ", ".join(self._rel(f) for f in self.found_files)
            self._fail(
                f"no requirements.txt, pyproject.toml, setup.py or setup.cfg found under {self.project_path}"
                + (f" (found {seen}, which cannot be read)" if seen else "")
                + "; pass --path with the project root"
            )
        elif not self.parsed_deps:
            for message in self._unresolved:
                self._fail(f"no dependencies could be read: {message}")

        # Count direct vs transitive
        result.direct_count = sum(1 for dep in self.parsed_deps if dep.get("direct", False))
        result.transitive_count = len(self.parsed_deps) - result.direct_count

        # Build graph for analysis
        if HAS_RUST_BACKEND:
            result.graph_data = self._build_graph()

        logger.info(
            f"Scan complete: {len(self.parsed_deps)} dependencies "
            f"({result.direct_count} direct, {result.transitive_count} transitive)"
        )

        return result

    def _build_graph(self) -> Dict[str, Any]:
        """Build dependency graph using Rust backend"""
        if not HAS_RUST_BACKEND:
            return {}

        try:
            graph = _pydependencycheck.graph.DependencyGraph()

            # Add nodes
            for dep in self.parsed_deps:
                graph.add_node(dep["name"], dep.get("version"), dep.get("direct", False))

            return {
                "nodes": len(self.parsed_deps),
                "cycles": graph.has_cycles(),
            }
        except Exception as e:
            logger.error(f"Failed to build graph: {e}")
            return {}

    def analyze_usage(self) -> Dict[str, int]:
        """Scan the project's source tree and count how many times each
        declared dependency is actually imported."""
        if not HAS_RUST_BACKEND:
            logger.warning("Rust backend not available, skipping usage analysis")
            return {}

        try:
            imported = _pydependencycheck.ast.scan_imports(str(self.project_path))
        except Exception as e:
            logger.error(f"Usage analysis failed: {e}")
            return {}

        counts: Dict[str, int] = {}
        for dep in self.parsed_deps:
            normalized = dep["name"].lower().replace("_", "-")
            counts[dep["name"]] = sum(1 for pkg in imported if pkg.lower().replace("_", "-") == normalized)
        return counts

    def find_dead_dependencies(self) -> List[Dict[str, str]]:
        """Find declared dependencies that are never imported anywhere in
        the project, with a confidence level (High/Medium/Low)."""
        if not HAS_RUST_BACKEND:
            self._fail("unused-package scan skipped: the native extension is not available")
            return []

        installed = [dep["name"] for dep in self.parsed_deps]
        if not installed:
            return []

        try:
            dead = _pydependencycheck.ast.find_dead_packages(str(self.project_path), installed)
        except Exception as e:
            self._fail(f"unused-package scan failed: {e}")
            return []

        # The native scan compares distribution names with import names, so a
        # distribution imported under another name (PyYAML as `yaml`,
        # beautifulsoup4 as `bs4`) looked unused. Drop those.
        from .imports import FileUsage, normalize

        usage = FileUsage(str(self.project_path))
        by_normalized = {normalize(dep["name"]): dep["name"] for dep in self.parsed_deps}
        return [
            {"name": name, "confidence": confidence}
            for name, confidence in dead
            if not (confidence == "High" and usage.is_imported(by_normalized.get(normalize(name), name)))
        ]

    def check_vulnerabilities(self) -> List[Dict[str, Any]]:
        """Check parsed dependencies against the OSV.dev vulnerability database.

        Only exactly-pinned dependencies (`==X.Y.Z`) can be checked
        meaningfully, since OSV's SEMVER range matching needs one concrete
        version to test against -- a range/compatible-release specifier
        (`>=2.0,<3.0`, `~=8.1`) doesn't resolve to a single version without
        actually resolving the dependency, so those are skipped rather than
        guessed at, and counted in `notes`. A lookup that fails is recorded in
        `errors`: "could not check" must not read as "nothing found".
        """
        if not HAS_RUST_BACKEND:
            self._fail("vulnerability scan skipped: the native extension is not available")
            return []

        pinned = [
            (dep["name"], version)
            for dep in self.parsed_deps
            if (version := exact_pin_version(dep.get("version"))) is not None
        ]
        unpinned = len(self.parsed_deps) - len(pinned)
        if unpinned:
            self._note(
                f"{unpinned} of {len(self.parsed_deps)} dependencies are not pinned with ==, "
                "so they were not checked for vulnerabilities"
            )

        vulns = []
        failed: List[str] = []
        reason = ""
        for name, version in pinned:
            try:
                vulns.extend(_pydependencycheck.security.scan_package(name, version))
            except Exception as e:
                failed.append(name)
                reason = reason or str(e)
        if failed:
            self._fail(
                f"vulnerability lookup (OSV) failed for {len(failed)} of {len(pinned)} pinned packages "
                f"({', '.join(failed[:5])}{', ...' if len(failed) > 5 else ''}): {reason}"
            )

        return [
            {
                "id": v.id,
                "package_name": v.package_name,
                "severity": v.severity,
                "cvss_score": v.cvss_score,
                "description": v.description,
                "affected_versions": v.affected_versions,
                "fix_available": v.fix_available,
                "fix_version": v.fix_version,
            }
            for v in vulns
        ]
