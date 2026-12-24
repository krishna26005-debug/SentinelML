"""Developer entry point (works the same in PowerShell, cmd and bash).

    python scripts/dev.py up        # db (docker) + migrations + API + worker + web dev server
    python scripts/dev.py check     # ruff, mypy, pytest, eslint, tsc, vitest
    python scripts/dev.py migrate   # alembic upgrade head

Run it with the project virtualenv's Python (``.venv\\Scripts\\python`` on Windows,
``.venv/bin/python`` elsewhere) after ``uv sync``. Every server binds to 127.0.0.1.
Ctrl+C in ``up`` stops the API, worker and web processes; the database container keeps
running (stop it with ``docker compose -f infra/docker-compose.yml stop db``).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "apps" / "web"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "infra" / "docker-compose.yml")]
PY = sys.executable
ENV = {**os.environ, "PYTHONUTF8": "1"}


def node() -> str:
    found = shutil.which("node")
    if found:
        return found
    tools = sorted((Path.home() / ".local" / "tools").glob("node-v*"), reverse=True)
    for t in tools:
        for cand in (t / "node.exe", t / "bin" / "node"):
            if cand.exists():
                return str(cand)
    sys.exit("node not found: install Node.js 20.9+ or put it on PATH")


def scripts_bin(name: str) -> str:
    d = Path(PY).parent
    for cand in (d / f"{name}.exe", d / name):
        if cand.exists():
            return str(cand)
    return name


def step(title: str, cmd: list[str], cwd: Path = ROOT) -> bool:
    print(f"\n== {title}\n   {' '.join(cmd)}", flush=True)
    ok = subprocess.run(cmd, cwd=cwd, env=ENV).returncode == 0
    print(f"   -> {'ok' if ok else 'FAILED'}", flush=True)
    return ok


def wait_http(url: str, timeout_s: float = 60) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(1)
    return False


def migrate() -> bool:
    return step("migrations", [scripts_bin("alembic"), "-c", "services/api/alembic.ini", "upgrade", "head"])


def up(_: argparse.Namespace) -> int:
    if not step("database (docker compose, 127.0.0.1:55432)", [*COMPOSE, "up", "-d", "--wait", "db"]):
        return 1
    if not migrate():
        return 1
    (ROOT / "logs").mkdir(exist_ok=True)
    procs: list[tuple[str, subprocess.Popen[bytes]]] = []

    def start(name: str, cmd: list[str], cwd: Path = ROOT) -> None:
        log = (ROOT / "logs" / f"{name}-dev.log").open("wb")
        procs.append((name, subprocess.Popen(cmd, cwd=cwd, env=ENV, stdout=log, stderr=subprocess.STDOUT)))
        print(f"   started {name} (pid {procs[-1][1].pid}), log logs/{name}-dev.log", flush=True)

    start("api", [scripts_bin("uvicorn"), "sentinel_api.main:app", "--host", "127.0.0.1", "--port", "8000"])
    if not wait_http("http://127.0.0.1:8000/ready"):
        print("API did not become ready; see logs/api-dev.log")
    start("worker", [scripts_bin("sentinel-worker")])
    start("web", [node(), "node_modules/next/dist/bin/next", "dev", "-H", "127.0.0.1", "-p", "3000"], WEB)
    if wait_http("http://127.0.0.1:3000/", 120):
        print("\nSentinelML is running: http://127.0.0.1:3000  (API http://127.0.0.1:8000/docs)")
    print("Ctrl+C stops api, worker and web.")
    try:
        while all(p.poll() is None for _, p in procs):
            time.sleep(1)
        for name, p in procs:
            if p.poll() is not None:
                print(f"{name} exited with {p.returncode}; see logs/{name}-dev.log")
    except KeyboardInterrupt:
        pass
    finally:
        for _, p in procs:
            if p.poll() is None:
                p.terminate()
        for _, p in procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
    return 0


def check(a: argparse.Namespace) -> int:
    n = node()
    results = [
        step("ruff check", [scripts_bin("ruff"), "check", "."]),
        step("ruff format --check", [scripts_bin("ruff"), "format", "--check", "."]),
        step(
            "mypy",
            [
                scripts_bin("mypy"),
                "packages/core/src",
                "services/api/src",
                "services/worker/src",
                "packages/sdk/src",
            ],
        ),
    ]
    if not a.skip_pytest:
        results.append(step("pytest", [PY, "-m", "pytest", "-o", "addopts=--import-mode=importlib"]))
    results += [
        step("eslint", [n, "node_modules/eslint/bin/eslint.js", "."], WEB),
        step("tsc", [n, "node_modules/typescript/lib/tsc.js", "--noEmit"], WEB),
        step("vitest", [n, "node_modules/vitest/vitest.mjs", "run"], WEB),
    ]
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} checks passed")
    return 1 if failed else 0


def main() -> int:
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]  # readable when redirected to a file
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("up")
    c = sub.add_parser("check")
    c.add_argument("--skip-pytest", action="store_true", help="skip the slower Python test suite")
    sub.add_parser("migrate")
    a = ap.parse_args()
    if a.cmd == "up":
        return up(a)
    if a.cmd == "check":
        return check(a)
    return 0 if migrate() else 1


if __name__ == "__main__":
    sys.exit(main())
