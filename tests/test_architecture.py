"""Architecture guard for the hexagonal ``domain/`` layer (Person 1 lane).

``domain/`` must stay pure Python 3.11+: dataclasses, Protocol, enum only.
This module enforces three invariants on every ``domain/**/*.py`` file:

1. It parses as valid Python 3 (``ast.parse``).
2. It never imports frameworks/infra/LLM/OTel/OS modules at the top level
   (fastapi, sqlite3, httpx, google, opentelemetry, os, subprocess, ...).
   Adapters live in ``adapters/``/``api/`` behind the ports in
   ``domain/ports.py``.
3. It never hard-codes scenario identifiers ("scenario-A" ... "scenario-R"):
   the anti-cheat rule requires locating causes by MECHANISM, because judges
   may re-seed fixtures and rename identifiers.

The whole module SKIPS while ``domain/`` does not exist yet (Person 1 has
not merged); it activates automatically on merge. If ``domain/`` is absent
but ``core/`` already contains Python files, this file still skips - it
guards the ``domain/`` lane only, and ``tests/run_all.py`` covers ``core/``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from conftest import REPO_ROOT

DOMAIN_DIR = REPO_ROOT / "domain"

# Forbidden first components of any dotted import inside domain/.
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

if not DOMAIN_DIR.is_dir() or not any(DOMAIN_DIR.rglob("*.py")):
    pytest.skip(
        "domain/ not yet implemented (Person 1 lane); "
        "architecture guard activates on merge",
        allow_module_level=True,
    )

DOMAIN_FILES = sorted(
    path for path in DOMAIN_DIR.rglob("*.py") if "__pycache__" not in path.parts
)


def _file_id(path: Path) -> str:
    """Parametrize id: the path relative to the repo root."""
    return str(path.relative_to(REPO_ROOT)).replace("\\", "/")


def _import_roots(tree: ast.AST) -> set[str]:
    """First components of every absolute import in the module.

    Relative imports (``from . import x``, ``from .ports import ...``) keep
    the dependency inside the domain package and are always allowed;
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
