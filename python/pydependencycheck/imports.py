"""Which files import which declared distribution, and which DAGs those files define.

A distribution's PyPI name is often not the name it is imported by
(``PyYAML`` -> ``yaml``, ``beautifulsoup4`` -> ``bs4``). Comparing the two
directly reports used packages as unused, so every lookup here goes through
:func:`import_names`: the installed distribution's own metadata when it is
installed in this environment, a table of well-known renames, and the
normalized distribution name itself.
"""

from __future__ import annotations

import ast
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

# Distributions whose import name differs from their name on PyPI.
_KNOWN = {
    "pyyaml": {"yaml"},
    "beautifulsoup4": {"bs4"},
    "scikit-learn": {"sklearn"},
    "scikit-image": {"skimage"},
    "pillow": {"PIL"},
    "python-dateutil": {"dateutil"},
    "python-dotenv": {"dotenv"},
    "opencv-python": {"cv2"},
    "opencv-python-headless": {"cv2"},
    "protobuf": {"google"},
    "google-cloud-bigquery": {"google"},
    "google-cloud-storage": {"google"},
    "google-cloud-pubsub": {"google"},
    "apache-beam": {"apache_beam"},
    "apache-airflow": {"airflow"},
    "psycopg2-binary": {"psycopg2"},
    "pyjwt": {"jwt"},
    "pymysql": {"pymysql"},
    "attrs": {"attr", "attrs"},
    "pycryptodome": {"Crypto"},
    "msgpack-python": {"msgpack"},
    "typing-extensions": {"typing_extensions"},
    "dbt-core": {"dbt"},
    "great-expectations": {"great_expectations"},
    "pyspark": {"pyspark"},
    "apache-flink": {"pyflink"},
    "confluent-kafka": {"confluent_kafka"},
    "kafka-python": {"kafka"},
    "python-jose": {"jose"},
    "pyopenssl": {"OpenSSL"},
    "setuptools": {"setuptools", "pkg_resources"},
}
_SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", "build", "dist", ".tox", "site-packages"}


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@lru_cache(maxsize=1)
def _installed() -> Dict[str, Set[str]]:
    try:
        from importlib.metadata import packages_distributions
    except ImportError:  # pragma: no cover - Python < 3.10
        return {}
    by_dist: Dict[str, Set[str]] = {}
    for module, dists in packages_distributions().items():
        for dist in dists:
            by_dist.setdefault(normalize(dist), set()).add(module)
    return by_dist


def import_names(distribution: str) -> Set[str]:
    """Top-level module names a distribution can be imported as."""
    key = normalize(distribution)
    names = {key.replace("-", "_")}
    names |= _KNOWN.get(key, set())
    names |= _installed().get(key, set())
    return names


def python_files(root: str) -> List[Path]:
    files: List[Path] = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        files.extend(Path(directory) / n for n in sorted(names) if n.endswith(".py"))
    return files


def _dag_ids(tree: ast.AST) -> List[str]:
    """``DAG("id")`` / ``DAG(dag_id="id")`` calls and ``@dag`` functions."""
    found: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "DAG":
                continue
            value: Optional[ast.AST] = next((k.value for k in node.keywords if k.arg == "dag_id"), None)
            if value is None and node.args:
                value = node.args[0]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                found.append(value.value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for deco in node.decorator_list:
                target = deco.func if isinstance(deco, ast.Call) else deco
                name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
                if name != "dag":
                    continue
                explicit: Optional[str] = None
                if isinstance(deco, ast.Call):
                    for k in deco.keywords:
                        if k.arg == "dag_id" and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str):
                            explicit = k.value.value
                found.append(explicit or node.name)
    return found


class FileUsage:
    """Top-level imports and DAG ids of every Python file under a root."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.imports: Dict[str, Set[str]] = {}
        self.dags: Dict[str, List[str]] = {}
        self.unparsed: Dict[str, str] = {}
        for path in python_files(root):
            rel = os.path.relpath(path, root)
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except (SyntaxError, UnicodeDecodeError, OSError) as exc:
                self.unparsed[rel] = f"{type(exc).__name__}: {exc}"
                continue
            modules: Set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    modules.add(node.module.split(".")[0])
            self.imports[rel] = modules
            ids = _dag_ids(tree)
            if ids:
                self.dags[rel] = ids

    def files_using(self, distribution: str) -> List[str]:
        names = import_names(distribution)
        return sorted(f for f, modules in self.imports.items() if modules & names)

    def is_imported(self, distribution: str) -> bool:
        return bool(self.files_using(distribution))

    def dags_using(self, distribution: str) -> List[str]:
        return sorted({d for f in self.files_using(distribution) for d in self.dags.get(f, [])})


def used_anywhere(distributions: Iterable[str], usage: FileUsage) -> Set[str]:
    return {normalize(d) for d in distributions if usage.is_imported(d)}
