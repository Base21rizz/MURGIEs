"""Person 3 backend package: API, worker and adapters.

Layout
------
* :mod:`backend.api` -- FastAPI application and its smoke test.
* :mod:`backend.worker` -- end-to-end scenario runner.
* :mod:`backend.adapters` -- SQLite history store and safe LLM summariser.

Run the API from the repository root with
``uvicorn backend.api.main:app --reload --port 8000``.
"""
