#!/usr/bin/env python3
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import TextIO
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser


BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000
FRONTEND_PORT = 5173
BACKEND_HEALTH_URL = f"http://{BACKEND_HOST}:{BACKEND_PORT}/api/health"
FRONTEND_URL = f"http://localhost:{FRONTEND_PORT}"
STARTUP_TIMEOUT = 30.0
HEALTH_POLL_INTERVAL = 0.5
AUTO_OPEN_BROWSER = True
VERBOSE = False


ROOT = Path(__file__).resolve().parent
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"


class LauncherError(RuntimeError):
    pass


class ManagedProcess:
    def __init__(self, name: str, process: subprocess.Popen[str]) -> None:
        self.name = name
        self.process = process
        self._buffer: list[str] = []
        self._threads: list[threading.Thread] = []
        self._start_reader(process.stdout, "stdout")
        self._start_reader(process.stderr, "stderr")

    def _start_reader(self, stream: TextIO | None, label: str) -> None:
        if stream is None:
            return

        def read_stream() -> None:
            for line in iter(stream.readline, ""):
                text = line.rstrip()
                if text:
                    self._buffer.append(f"{self.name} {label}: {text}")
                    if VERBOSE:
                        print(f"[{self.name}] {text}", flush=True)

        thread = threading.Thread(target=read_stream, daemon=True)
        thread.start()
        self._threads.append(thread)

    @property
    def returncode(self) -> int | None:
        return self.process.poll()

    def recent_output(self, limit: int = 20) -> str:
        return "\n".join(self._buffer[-limit:])

    def terminate(self, timeout: float = 8.0) -> None:
        if self.returncode is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)


def ok(message: str) -> None:
    print(f"✓ {message}", flush=True)


def warn(message: str) -> None:
    print(f"! {message}", flush=True)


def fail(message: str) -> None:
    print(f"✗ {message}", flush=True)


def command_exists(command: str) -> bool:
    return shutil.which(command) is not None


def port_is_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((host, port)) != 0


def http_json(url: str, timeout: float = 1.0) -> dict[str, object] | None:
    try:
        with urlopen(url, timeout=timeout) as response:
            if response.status >= 400:
                return None
            payload = response.read(64 * 1024)
    except (OSError, URLError, TimeoutError):
        return None
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def wait_for_url(url: str, process: ManagedProcess, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.returncode is not None:
            output = process.recent_output()
            detail = f"\n\nRecent output:\n{output}" if output else ""
            raise LauncherError(f"{process.name} exited during startup with code {process.returncode}.{detail}")
        if http_json(url) is not None:
            return
        time.sleep(HEALTH_POLL_INTERVAL)
    output = process.recent_output()
    detail = f"\n\nRecent output:\n{output}" if output else ""
    raise LauncherError(f"Timed out waiting for {process.name} at {url}.{detail}")


def wait_for_frontend(url: str, process: ManagedProcess, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.returncode is not None:
            output = process.recent_output()
            detail = f"\n\nRecent output:\n{output}" if output else ""
            raise LauncherError(f"{process.name} exited during startup with code {process.returncode}.{detail}")
        try:
            with urlopen(url, timeout=1.0) as response:
                if response.status < 500:
                    return
        except (OSError, URLError, TimeoutError):
            pass
        time.sleep(HEALTH_POLL_INTERVAL)
    output = process.recent_output()
    detail = f"\n\nRecent output:\n{output}" if output else ""
    raise LauncherError(f"Timed out waiting for {process.name} at {url}.{detail}")


def check_environment() -> None:
    print("Checking environment...\n", flush=True)
    if not sys.executable:
        raise LauncherError("Python executable could not be detected.")
    ok("Python environment detected")

    if not BACKEND_DIR.is_dir():
        raise LauncherError("Backend directory is missing.")
    if not (BACKEND_DIR / "app").is_dir():
        raise LauncherError("Backend package directory is missing.")
    sys.path.insert(0, str(BACKEND_DIR))
    try:
        importlib.import_module("app.main")
    except Exception as exc:
        if VERBOSE:
            raise
        raise LauncherError(f"Backend dependencies are not available: {type(exc).__name__}. Run python -m pip install -e \".[dev]\".") from exc
    ok("Backend dependencies available")

    if not FRONTEND_DIR.is_dir():
        raise LauncherError("Frontend directory is missing.")
    if not (FRONTEND_DIR / "package.json").is_file():
        raise LauncherError("frontend/package.json is missing.")
    if not (FRONTEND_DIR / "node_modules").is_dir():
        raise LauncherError(
            "Frontend dependencies are not installed.\n\nRun:\n\ncd frontend\nnpm install"
        )
    ok("Frontend dependencies available")

    try:
        import sqlite3

        sqlite3.connect(":memory:").close()
    except Exception as exc:
        if VERBOSE:
            raise
        raise LauncherError(f"SQLite is not available: {type(exc).__name__}.") from exc
    ok("SQLite available")

    if not command_exists("npm"):
        raise LauncherError("npm was not found on PATH.")


def check_ollama() -> None:
    print("\nChecking Ollama...\n", flush=True)
    if not command_exists("ollama"):
        warn("Ollama not detected.\n\nThe application will still run.\n\nAI planning/refinement/summarization will use deterministic mode where supported.")
        return
    ok("Ollama executable detected")
    payload = http_json("http://127.0.0.1:11434/api/tags", timeout=1.5)
    if payload is None:
        warn("Ollama server is not running.\n\nThe application will still run.\n\nAI planning/refinement/summarization will use deterministic mode where supported.")
        return
    models = payload.get("models")
    names: list[str] = []
    if isinstance(models, list):
        for item in models:
            if isinstance(item, dict):
                name = item.get("name") or item.get("model")
                if isinstance(name, str):
                    names.append(name)
    ok("Ollama detected")
    if names:
        ok(f"Planner model: {sorted(names, key=str.casefold)[0]}")
    else:
        warn("Ollama is running but no installed models were found.")


def start_backend() -> ManagedProcess:
    if not port_is_available(BACKEND_HOST, BACKEND_PORT):
        raise LauncherError(f"Port {BACKEND_PORT} is already in use. Stop the existing backend or change BACKEND_PORT in launcher.py.")
    print("\nStarting backend...\n", flush=True)
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(BACKEND_DIR) if not existing else f"{BACKEND_DIR}{os.pathsep}{existing}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            BACKEND_HOST,
            "--port",
            str(BACKEND_PORT),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    managed = ManagedProcess("backend", process)
    wait_for_url(BACKEND_HEALTH_URL, managed, STARTUP_TIMEOUT)
    ok(f"Backend listening on http://{BACKEND_HOST}:{BACKEND_PORT}")
    return managed


def start_frontend() -> ManagedProcess:
    if not port_is_available("127.0.0.1", FRONTEND_PORT):
        raise LauncherError(f"Port {FRONTEND_PORT} is already in use. Stop the existing frontend or change FRONTEND_PORT in launcher.py.")
    print("\nStarting frontend...\n", flush=True)
    process = subprocess.Popen(
        ["npm", "run", "dev", "--", "--port", str(FRONTEND_PORT)],
        cwd=FRONTEND_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    managed = ManagedProcess("frontend", process)
    wait_for_frontend(FRONTEND_URL, managed, STARTUP_TIMEOUT)
    ok(f"Frontend listening on http://127.0.0.1:{FRONTEND_PORT}")
    return managed


def stop_processes(processes: list[ManagedProcess]) -> None:
    for process in processes:
        process.terminate()


def supervise(backend: ManagedProcess, frontend: ManagedProcess) -> int:
    while True:
        if backend.returncode is not None:
            print(f"Backend exited unexpectedly with code {backend.returncode}.", flush=True)
            frontend.terminate()
            return 1
        if frontend.returncode is not None:
            print(f"Frontend exited unexpectedly with code {frontend.returncode}.", flush=True)
            backend.terminate()
            return 1
        time.sleep(HEALTH_POLL_INTERVAL)


def main() -> int:
    print("Desktop Workflow Agent Launcher\n", flush=True)
    processes: list[ManagedProcess] = []
    try:
        check_environment()
        check_ollama()
        backend = start_backend()
        processes.append(backend)
        frontend = start_frontend()
        processes.append(frontend)
        if AUTO_OPEN_BROWSER:
            print("\nOpening browser...\n", flush=True)
            webbrowser.open(FRONTEND_URL, new=2)
        print("Desktop Workflow Agent is ready.\n\nPress Ctrl+C to stop.", flush=True)
        return supervise(backend, frontend)
    except KeyboardInterrupt:
        print("\nStopping Desktop Workflow Agent...", flush=True)
        stop_processes(list(reversed(processes)))
        print("Shutdown complete.", flush=True)
        return 0
    except LauncherError as exc:
        fail(str(exc))
        stop_processes(list(reversed(processes)))
        return 1
    except Exception as exc:
        if VERBOSE:
            raise
        fail(f"Unexpected launcher error: {type(exc).__name__}. Enable VERBOSE in launcher.py for details.")
        stop_processes(list(reversed(processes)))
        return 1


if __name__ == "__main__":
    if os.name == "nt":
        signal.signal(signal.SIGINT, signal.default_int_handler)
    raise SystemExit(main())
