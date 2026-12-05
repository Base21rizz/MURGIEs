#!/usr/bin/env python3
"""Chaos kill drill for the CHA-BAGAN OPS AI platform (R17 evidence).

    python scripts/chaos_kill.py                 # run the drill, print transcript
    python scripts/chaos_kill.py --save PATH     # also write the transcript file
    python scripts/chaos_kill.py --health-timeout 60

What it proves, live, with REAL processes (no mocks):

1. Two uvicorn instances of ``api.main:app`` come up on free ports against
   one SHARED fresh SQLite-WAL database (``CHABAGAN_DB_PATH``), the same
   topology the load balancer in ``stack/lb/`` fronts (R17).
2. An incident created on instance A is immediately visible on instance B
   - the WAL store, not process memory, is the source of truth.
3. KILLING instance A mid-incident (the incident stays DETECTED, i.e.
   unresolved) leaves instance B fully serving: status lists, incident
   detail and the §9 event history all stay readable while a serving
   instance is dead. The platform must survive its own demo topology.
4. When ``backend/worker/runner.py`` exposes a ``__main__`` entry point
   (its self-test), it is spawned and killed too, and B keeps serving;
   without a ``__main__`` block the script records the honest note that
   the separate worker process is Person 3's lane (B4) and reports only
   the API-drill result.

Determinism: the three provider keys (GEMINI/GROQ/LLM) are blanked for
the spawned processes so no run can make a network LLM call, and the
database is a FRESH temp file (plus -wal/-shm sidecars) deleted on
teardown - the drill never touches a demo database. Only the standard
library is used. The full transcript (timestamps, PIDs, assertions) is
printed to stdout and optionally saved with ``--save`` for
``docs/EVIDENCE.md``.

Exit code: 0 only when every assertion passed; 1 otherwise (the transcript
always explains which step failed).
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
WORKER_SCRIPT = BACKEND / "worker" / "runner.py"
API_MODULE = "api.main:app"
HEALTH_PATH = "/api/health"
INCIDENT_NOTE = "chaos kill drill"
WORKER_GRACE_SECONDS = 20.0
USER_AGENT = "chabagan-chaos-kill/1.0 (local drill; stdlib urllib)"
LLM_KEYS = ("GEMINI_API_KEY", "GROQ_API_KEY", "LLM_API_KEY")


class Drill:
    """Transcript + assertion collector for one drill run."""

    def __init__(self, quiet: bool = False) -> None:
        self.lines: list[str] = []
        self.failures: list[str] = []
        self.quiet = quiet

    def note(self, message: str) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"
        line = f"[{stamp}] {message}"
        self.lines.append(line)
        if not self.quiet:
            print(line)

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        verdict = "PASS" if ok else "FAIL"
        self.note(f"{verdict}: {name}" + (f" ({detail})" if detail else ""))
        if not ok:
            self.failures.append(name)
        return ok

    def transcript(self) -> str:
        return "\n".join(self.lines) + "\n"


def free_port() -> int:
    """An OS-assigned free TCP port on 127.0.0.1 (bind probe, then release)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def child_env(db_path: Path) -> dict[str, str]:
    """Environment for spawned platform processes.

    ``PYTHONPATH`` carries the repo root AND ``backend/`` (``api.main``
    imports ``adapters``/``worker`` as top-level packages, which live
    under ``backend/``); the provider keys are blanked so nothing can make
    a network LLM call; ``CHABAGAN_DB_PATH`` points both instances at the
    same fresh WAL database.
    """
    env = os.environ.copy()
    parts = [str(ROOT), str(BACKEND)]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    for key in LLM_KEYS:
        env[key] = ""
    env["CHABAGAN_DB_PATH"] = str(db_path)
    return env


def spawn_api(port: int, env: dict[str, str]) -> subprocess.Popen[str]:
    """Start one uvicorn instance of the FastAPI app on *port*."""
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", API_MODULE, "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def spawn_worker(env: dict[str, str]) -> subprocess.Popen[str] | None:
    """Start the worker's ``__main__`` entry when it has one, else None."""
    if not WORKER_SCRIPT.is_file():
        return None
    try:
        source = WORKER_SCRIPT.read_text(encoding="utf-8")
    except OSError:
        return None
    if "__main__" not in source:
        return None
    return subprocess.Popen(
        [sys.executable, str(WORKER_SCRIPT)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def http_json(
    port: int, path: str, *, method: str = "GET", payload: dict | None = None
) -> tuple[int, object]:
    """One JSON request against 127.0.0.1:*port*; returns (status, parsed)."""
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        status = exc.code
    except (urllib.error.URLError, OSError) as exc:
        return 0, f"{type(exc).__name__}: {exc}"
    try:
        return status, json.loads(body)
    except ValueError:
        return status, body


def wait_health(port: int, timeout: float) -> bool:
    """Poll GET /api/health until it answers 200 or *timeout* elapses."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, _ = http_json(port, HEALTH_PATH)
        if status == 200:
            return True
        time.sleep(0.5)
    return False


def incident_ids(port: int) -> list[str]:
    """Ids from GET /incidents on *port* (empty on any failure)."""
    status, payload = http_json(port, "/incidents")
    if status != 200 or not isinstance(payload, list):
        return []
    return [
        item["id"]
        for item in payload
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]


def stop_process(proc: subprocess.Popen[str] | None, drill: Drill, label: str) -> None:
    """Terminate a child, reap it, and log the tail of its output."""
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    tail = ""
    try:
        output = proc.communicate(timeout=5)[0] or ""
        tail = " | ".join(output.strip().splitlines()[-3:])
    except (subprocess.TimeoutExpired, OSError, ValueError):
        tail = "<output unavailable>"
    drill.note(
        f"{label} terminated (pid {proc.pid}, exit code {proc.returncode}); "
        f"last output: {tail[:200]}"
    )


def run_drill(drill: Drill, health_timeout: float) -> None:
    """The chaos sequence itself; every step is recorded in *drill*."""
    with tempfile.TemporaryDirectory(prefix="chabagan-chaos-") as tmp:
        db_path = Path(tmp) / "chaos.db"
        env = child_env(db_path)
        drill.note(f"shared fresh WAL database: {db_path}")

        proc_a: subprocess.Popen[str] | None = None
        proc_b: subprocess.Popen[str] | None = None
        worker: subprocess.Popen[str] | None = None
        try:
            port_a, port_b = free_port(), free_port()
            proc_a = spawn_api(port_a, env)
            drill.note(f"instance A spawned on 127.0.0.1:{port_a} (pid {proc_a.pid})")
            proc_b = spawn_api(port_b, env)
            drill.note(f"instance B spawned on 127.0.0.1:{port_b} (pid {proc_b.pid})")

            healthy_a = wait_health(port_a, health_timeout)
            drill.check("instance A healthy", healthy_a, f"port {port_a}")
            healthy_b = wait_health(port_b, health_timeout)
            drill.check("instance B healthy", healthy_b, f"port {port_b}")

            incident_id = ""
            if healthy_a:
                status, payload = http_json(
                    port_a,
                    "/incidents",
                    method="POST",
                    payload={
                        "scenario_id": "A",
                        "status": "DETECTED",
                        "note": INCIDENT_NOTE,
                    },
                )
                incident_id = (
                    str(payload.get("id")) if isinstance(payload, dict) else ""
                )
                drill.check(
                    "incident created on instance A",
                    status == 201 and bool(incident_id),
                    f"POST /incidents -> {status}",
                )
            else:
                drill.note("incident creation skipped: instance A never healthy")

            if healthy_b and incident_id:
                drill.check(
                    "incident visible on instance B (shared WAL store)",
                    incident_id in incident_ids(port_b),
                    f"GET /incidents on port {port_b} lists {incident_id}",
                )

            # The kill: instance A dies while the incident is still open.
            if proc_a is not None and proc_a.poll() is None:
                drill.note(f"killing instance A (pid {proc_a.pid}) mid-incident")
                stop_process(proc_a, drill, "instance A")
            else:
                drill.note("instance A already dead before the kill step")

            if healthy_b:
                listed = incident_ids(port_b)
                drill.check(
                    "instance B still lists incidents after the kill",
                    bool(listed),
                    f"{len(listed)} incident(s) listed",
                )
                if incident_id:
                    drill.check(
                        "the drill incident survived the kill on B",
                        incident_id in listed,
                        incident_id,
                    )
                    history_status, history = http_json(
                        port_b, f"/incidents/{incident_id}/history"
                    )
                    drill.check(
                        "incident history readable on instance B",
                        history_status == 200,
                        f"GET /incidents/{incident_id}/history -> {history_status}",
                    )
                    if isinstance(history, list):
                        drill.note(f"incident history on B: {len(history)} event(s)")

            # Worker drill: spawn (and kill) the worker entry when one exists.
            worker = spawn_worker(env)
            if worker is None:
                drill.note(
                    "honest note: no __main__ worker entry found; the separate "
                    "worker process is Person 3's lane (B4) - recording the "
                    "API-drill result only"
                )
            else:
                drill.note(f"worker spawned (pid {worker.pid}); waiting for its exit")
                deadline = time.monotonic() + WORKER_GRACE_SECONDS
                while worker.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.5)
                if worker.poll() is None:
                    drill.note("worker still running; killing it now")
                    stop_process(worker, drill, "worker")
                else:
                    drill.note(
                        f"worker exited on its own with code {worker.returncode} "
                        "before the kill; its death was still observed live"
                    )
                if healthy_b:
                    status_b, _ = http_json(port_b, HEALTH_PATH)
                    drill.check(
                        "instance B healthy after the worker death",
                        status_b == 200,
                        f"GET {HEALTH_PATH} -> {status_b}",
                    )
        finally:
            stop_process(proc_a, drill, "instance A (teardown)")
            stop_process(proc_b, drill, "instance B (teardown)")
            stop_process(worker, drill, "worker (teardown)")
            for suffix in ("", "-wal", "-shm"):
                sidecar = Path(f"{db_path}{suffix}")
                if sidecar.exists():
                    sidecar.unlink()
            drill.note("temp database and WAL sidecars deleted")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    parser = argparse.ArgumentParser(
        description="Chaos kill drill: two live API instances on one shared "
        "WAL store; kill one mid-incident and prove the other keeps serving."
    )
    parser.add_argument(
        "--save",
        default=None,
        metavar="PATH",
        help="write the full drill transcript to this file (for docs/EVIDENCE.md)",
    )
    parser.add_argument(
        "--health-timeout",
        type=float,
        default=30.0,
        metavar="SECONDS",
        help="per-instance wait for GET /api/health (default: 30)",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="do not echo the transcript"
    )
    args = parser.parse_args(argv)

    drill = Drill(quiet=args.quiet)
    drill.note(
        f"chaos kill drill starting (python {sys.version.split()[0]}, pid {os.getpid()})"
    )
    drill.note(f"repo root: {ROOT}")
    try:
        run_drill(drill, args.health_timeout)
    except (OSError, ValueError) as exc:
        drill.check(
            "drill completed without an internal error",
            False,
            f"{type(exc).__name__}: {exc}",
        )

    # The verdict (and any transcript save) happens AFTER teardown so the
    # saved file always contains the complete run.
    if args.save:
        try:
            save_path = Path(args.save).expanduser()
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_text(drill.transcript(), encoding="utf-8")
            drill.note(f"transcript saved to {save_path}")
        except OSError as exc:
            drill.note(f"could not save transcript: {type(exc).__name__}: {exc}")
    if drill.failures:
        drill.note(
            f"DRILL FAILED: {len(drill.failures)} assertion(s): {drill.failures}"
        )
        return 1
    drill.note("DRILL PASSED: every assertion held")
    return 0


if __name__ == "__main__":
    sys.exit(main())
