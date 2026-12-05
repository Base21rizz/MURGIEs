"""Architecture guard for the pure decision layers (Person 1 lane).

Two parallel branches, each activating on its own lane's merge:

* ``domain/`` - the hexagonal layer named in AGENTS.md; and
* ``core/`` - the shipped pure-Python decision engine that actually powers
  the runner today (``worker/runner.py`` overlays ``core.analyze_incident``
  and ``tests/run_all.py`` discovers it).

For every ``*.py`` file in either layer this module enforces the same
three invariants:

1. It parses as valid Python 3 (``ast.parse``).
2. It never imports frameworks/infra/LLM/OTel/OS modules (fastapi, sqlite3,
   httpx, google, opentelemetry, os, subprocess, ...). Adapters live in
   ``adapters/``/``api/`` behind the ports in ``domain/ports.py``; the
   engine must stay importable from any harness with no environment.
3. It never hard-codes scenario identifiers ("scenario-A" ... "scenario-R"):
   the anti-cheat rule requires locating causes by MECHANISM, because judges
   may re-seed fixtures and rename identifiers. On the ``core/`` branch the
   ban applies to every string literal used as a VALUE (assignments,
   arguments, comparisons, ...); statement-level documentation strings
   (``ast.Expr`` constants - module/class/function docstrings and the
   codebase's attribute-doc idiom) may NAME a scenario label in prose, just
   like ``tests/SCENARIO_GUIDE.md`` does, because an inert string statement
   cannot key any logic off an identifier.

Additionally ``core/__init__.py`` must export the decision entry point
``analyze_incident`` - the contract ``worker/runner.py`` and
``tests/run_all.py`` rely on, asserted by importing the real package.

A branch whose layer is absent simply has no tests DEFINED (the guard
activates automatically, with zero skips, the moment that lane merges -
the file lists are computed at import time); the whole module skips only
when neither layer contains Python files, because then there is nothing
pure left to guard.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest
from conftest import REPO_ROOT

DOMAIN_DIR = REPO_ROOT / "domain"
CORE_DIR = REPO_ROOT / "core"

# Forbidden first components of any dotted import inside the pure layers.
# Frameworks, storage, HTTP, LLM SDKs, telemetry, VCS/K8s clients and
# OS/process access all belong to the adapters, never the pure domain.
FORBIDDEN_IMPORT_ROOTS = frozenset(
    {
        "fastapi",
        "starlette",
        "uvicorn",
        "pydantic",
        "sqlite3",
        "sqlalchemy",
        "aiosqlite",
        "httpx",
        "requests",
        "aiohttp",
        "urllib3",
        "google",
        "groq",
        "openai",
        "anthropic",
        "langchain",
        "opentelemetry",
        "git",
        "kubernetes",
        "subprocess",
        "os",
        "yaml",
    }
)

# Anti-cheat ban: the 18 scenario letter suffixes, built programmatically.
SCENARIO_LITERALS = tuple(f"scenario-{chr(ord('A') + i)}" for i in range(18))


def _python_files(directory: Path) -> list[Path]:
    """Every ``*.py`` under ``directory`` (empty when the lane is absent)."""
    if not directory.is_dir():
        return []
    return sorted(
        path for path in directory.rglob("*.py") if "__pycache__" not in path.parts
    )


DOMAIN_FILES = _python_files(DOMAIN_DIR)
CORE_FILES = _python_files(CORE_DIR)

if not DOMAIN_FILES and not CORE_FILES:
    pytest.skip(
        "neither domain/ nor core/ contains Python files yet; "
        "architecture guards activate on merge",
        allow_module_level=True,
    )


def _file_id(path: Path) -> str:
    """Parametrize id: the path relative to the repo root."""
    return str(path.relative_to(REPO_ROOT)).replace("\\", "/")


def _import_roots(tree: ast.AST) -> set[str]:
    """First components of every absolute import in the module.

    Relative imports (``from . import x``, ``from .ports import ...``) keep
    the dependency inside the pure package and are always allowed;
    ``ImportFrom.module`` is ``None`` for the ``from . import x`` form.
    """
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):  # noqa: SIM102 - readable as-is
            if node.module is not None and node.level == 0:
                roots.add(node.module.split(".")[0])
    return roots


def _doc_statement_ids(tree: ast.AST) -> set[int]:
    """``id()`` of statement-level string constants (documentation, not values).

    A bare quoted expression statement (the docstring form, including the
    codebase's attribute-doc idiom) is inert: it can never key logic off an
    identifier, so it is documentation prose like the scenario guide. Every
    literal in a VALUE position (assignment, call, comparison, f-string,
    ...) stays subject to the scenario-ID ban.
    """
    ids: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            ids.add(id(node.value))
    return ids


# ------------------------------------------------------------------ domain/ branch
# Activates automatically (zero skips) the moment domain/ lands; while the
# lane is absent no tests are defined at all.
if DOMAIN_FILES:

    @pytest.mark.parametrize("py_file", DOMAIN_FILES, ids=_file_id)
    def test_domain_file_is_valid_pure_python(py_file: Path) -> None:
        """Every domain file parses and imports no framework/infra module."""
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))  # SyntaxError -> failure
        offenders = sorted(_import_roots(tree) & FORBIDDEN_IMPORT_ROOTS)
        assert not offenders, (
            f"{py_file} imports forbidden modules {offenders}; "
            "domain/ must stay pure Python (adapters belong in adapters/)"
        )

    @pytest.mark.parametrize("py_file", DOMAIN_FILES, ids=_file_id)
    def test_domain_file_never_hardcodes_scenario_ids(py_file: Path) -> None:
        """No string literal in domain/ names a scenario A-R identifier."""
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        hits: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for literal in SCENARIO_LITERALS:
                    if literal in node.value:
                        hits.append(literal)
        assert not hits, (
            f"{py_file} hard-codes scenario identifiers {sorted(set(hits))}; "
            "locate causes by mechanism, never by scenario ID (anti-cheat)"
        )


# ------------------------------------------------------------------ core/ branch
# Same guard, defined while core/ exists (and re-activated automatically
# by the domain/ branch above if the D1 rename lands later).
if CORE_FILES:

    @pytest.mark.parametrize("py_file", CORE_FILES, ids=_file_id)
    def test_core_file_is_valid_pure_python(py_file: Path) -> None:
        """Every engine file parses and imports no framework/infra module."""
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))  # SyntaxError -> failure
        offenders = sorted(_import_roots(tree) & FORBIDDEN_IMPORT_ROOTS)
        assert not offenders, (
            f"{py_file} imports forbidden modules {offenders}; "
            "core/ must stay pure Python (adapters belong in adapters/)"
        )

    @pytest.mark.parametrize("py_file", CORE_FILES, ids=_file_id)
    def test_core_file_never_hardcodes_scenario_ids(py_file: Path) -> None:
        """No code literal in core/ names a scenario A-R identifier.

        Statement-level doc strings may reference a scenario label in prose
        (inert documentation); any literal in a VALUE position - the only
        place that could key a verdict off an ID - is banned.
        """
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        docs = _doc_statement_ids(tree)
        hits: list[str] = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docs
            ):
                for literal in SCENARIO_LITERALS:
                    if literal in node.value:
                        hits.append(literal)
        assert not hits, (
            f"{py_file} hard-codes scenario identifiers {sorted(set(hits))} in "
            "code literals; locate causes by mechanism, never by scenario ID "
            "(anti-cheat)"
        )

    def test_core_package_exports_analyze_incident() -> None:
        """``core/__init__.py`` must export the decision entry point.

        This is the contract ``worker/runner.py`` overlays and
        ``tests/run_all.py`` discovers; importing the real package keeps the
        guard non-vacuous (a broken or missing export fails here, not
        silently at demo time).
        """
        module = importlib.import_module("core")
        entry = getattr(module, "analyze_incident", None)
        assert callable(entry), (
            "core/__init__.py must export callable analyze_incident "
            "(the entry point worker/runner.py and tests/run_all.py discover)"
        )
