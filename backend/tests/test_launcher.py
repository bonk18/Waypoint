from __future__ import annotations

import subprocess
import sys
import time

import pytest

import launcher


def test_launcher_reports_missing_frontend_dependencies(tmp_path, monkeypatch) -> None:
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(launcher, "FRONTEND_DIR", frontend)

    with pytest.raises(launcher.LauncherError) as exc:
        launcher.check_environment()

    assert "Frontend dependencies are not installed" in str(exc.value)
    assert "npm install" in str(exc.value)


def test_launcher_rejects_backend_port_already_in_use(monkeypatch) -> None:
    port = 48123
    monkeypatch.setattr(launcher, "BACKEND_PORT", port)
    monkeypatch.setattr(launcher, "port_is_available", lambda host, active_port: False)

    with pytest.raises(launcher.LauncherError) as exc:
        launcher.start_backend()

    assert f"Port {port} is already in use" in str(exc.value)


def test_supervise_stops_other_process_when_child_exits() -> None:
    exited = launcher.ManagedProcess(
        "backend",
        subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.exit(3)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ),
    )
    running = launcher.ManagedProcess(
        "frontend",
        subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ),
    )

    try:
        code = launcher.supervise(exited, running)
        assert code == 1
        deadline = time.monotonic() + 5
        while running.returncode is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert running.returncode is not None
    finally:
        exited.terminate()
        running.terminate()


def test_supervise_stops_backend_when_frontend_exits() -> None:
    running = launcher.ManagedProcess(
        "backend",
        subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ),
    )
    exited = launcher.ManagedProcess(
        "frontend",
        subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.exit(4)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ),
    )

    try:
        code = launcher.supervise(running, exited)
        assert code == 1
        deadline = time.monotonic() + 5
        while running.returncode is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert running.returncode is not None
    finally:
        running.terminate()
        exited.terminate()
