"""Compatibility shim: the FastAPI application lives in :mod:`backend.api.main`.

Kept so existing commands (``uvicorn api.main:app``) and IDE run configurations
keep working after the backend package move.  New code should import
``backend.api.main`` directly.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.api.main import app, create_app

__all__ = ["app", "create_app"]


if __name__ == "__main__":  # pragma: no cover - manual dev server
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
