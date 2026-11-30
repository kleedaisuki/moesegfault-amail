"""Exercise the two-file installation without using a real user's state."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any


def invocation(binary: Path, environment: dict[str, str], *arguments: str,
               code: int = 0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run([str(binary), *arguments], env=environment,
                            capture_output=True, text=True, encoding="utf-8",
                            timeout=20, check=False)
    assert result.returncode == code, (arguments, result.returncode, result.stderr)
    return result


def object_result(binary: Path, environment: dict[str, str], *arguments: str) -> dict[str, Any]:
    value = json.loads(invocation(binary, environment, *arguments).stdout)
    assert isinstance(value, dict)
    return value


def process_executable(pid: int) -> Path:
    if sys.platform == "linux":
        return (Path("/proc") / str(pid) / "exe").resolve(strict=True)
    if sys.platform == "darwin":
        library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        library.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        library.proc_pidpath.restype = ctypes.c_int
        buffer = ctypes.create_string_buffer(4096)
        assert library.proc_pidpath(pid, buffer, len(buffer)) > 0
        return Path(os.fsdecode(buffer.value)).resolve(strict=True)
    if sys.platform == "win32":
        from ctypes import wintypes
        library = ctypes.WinDLL("kernel32", use_last_error=True)
        library.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        library.OpenProcess.restype = wintypes.HANDLE
        library.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                     wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        library.QueryFullProcessImageNameW.restype = wintypes.BOOL
        library.CloseHandle.argtypes = [wintypes.HANDLE]
        library.CloseHandle.restype = wintypes.BOOL
        process = library.OpenProcess(0x1000, False, pid)
        assert process
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            assert library.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size))
            return Path(buffer.value).resolve(strict=True)
        finally:
            assert library.CloseHandle(process)
    raise AssertionError(f"unsupported split process fixture platform: {sys.platform}")


def environment(home: Path) -> dict[str, str]:
    return os.environ | {
        "AMAIL_HOME": str(home), "AMAIL_TELEMETRY": "off", "NO_COLOR": "1",
        "AMAIL_TERMINAL_ID": "split-product-contract",
        "AMAIL_API_BASE": "https://mail.example.test",
        "AMAIL_ISSUER": "https://identity.example.test", "AMAIL_CLIENT_ID": "synthetic",
    }


def lifecycle(client: Path, daemon: Path, home: Path, version: str) -> None:
    home.mkdir()
    (home / "config.toml").write_text("yolo=true\n", encoding="utf-8")
    env = environment(home)
    assert invocation(client, env, "--version").stdout == f"amail {version}\n"
    assert invocation(daemon, env, "--version").stdout == f"amaild {version}\n"
    mismatch = invocation(daemon, env, "_client", version + "-mismatch", "_migrate", code=1)
    assert not mismatch.stdout and "versions differ" in mismatch.stderr
    assert object_result(client, env, "daemon", "status") == {"running": False}
    try:
        assert object_result(client, env, "config")["api_base"] == env["AMAIL_API_BASE"]
        status = object_result(client, env, "daemon", "status")
        assert status["running"] and status["protocol"] == 1 and status["version"] == version
        assert process_executable(status["pid"]) == daemon.resolve(strict=True)
    finally:
        if object_result(client, env, "daemon", "status")["running"]:
            assert object_result(client, env, "daemon", "stop") == {"stopped": True}
    assert object_result(client, env, "daemon", "status") == {"running": False}
    flush = invocation(client, env, "_telemetry-flush")
    assert not flush.stdout and not flush.stderr
    assert object_result(client, env, "daemon", "status") == {"running": False}
    print("PASS same-directory amaild process, authenticated stop and paths containing spaces")


def missing_companion(client: Path, home: Path, version: str, other_installation: Path) -> None:
    home.mkdir()
    (home / "config.toml").write_text("yolo=true\n", encoding="utf-8")
    env = environment(home)
    env["PATH"] = str(other_installation) + os.pathsep + env.get("PATH", "")
    assert invocation(client, env, "--version").stdout == f"amail {version}\n"
    assert object_result(client, env, "discover")["schema"] == "amail.discover.v1"
    assert object_result(client, env, "daemon", "status") == {"running": False}
    started = time.monotonic()
    failure = invocation(client, env, "config", code=1)
    assert not failure.stdout and "amaild" in failure.stderr and "missing" in failure.stderr
    assert time.monotonic() - started < 5, "missing companion waited for daemon startup timeout"
    assert not (home / "daemon.json").exists()
    print("PASS absent helper rejects execution promptly instead of using an unrelated PATH installation")


def incompatible_companion(client: Path, daemon: Path, home: Path) -> None:
    shutil.copy2(client, daemon)
    home.mkdir()
    (home / "config.toml").write_text("yolo=true\n", encoding="utf-8")
    env = environment(home)
    started = time.monotonic()
    failure = invocation(client, env, "config", code=1)
    assert not failure.stdout and "amaild exited before becoming ready" in failure.stderr
    assert time.monotonic() - started < 5, "incompatible companion waited for daemon startup timeout"
    assert object_result(client, env, "daemon", "status") == {"running": False}
    print("PASS incompatible installed helper is reported before the readiness timeout")


def migration(client: Path, base: Path) -> None:
    if sys.platform not in ("linux", "darwin"):
        return
    import fcntl
    user = base / "user home with spaces"
    xdg_root = user / os.fsdecode(b"xdg data-\xff?#%")
    legacy = (user / "Library/Application Support/dev.moesegfault.amail" if sys.platform == "darwin"
              else xdg_root / "amail")
    legacy.mkdir(parents=True)
    expected: dict[str, str] = {}
    for name in ("auth.sqlite3", "telemetry.sqlite3"):
        marker = f"preserve {name}"
        expected[name] = marker
        with closing(sqlite3.connect(legacy / name)) as db, db:
            db.execute("CREATE TABLE fixture_state(value TEXT NOT NULL)")
            db.execute("INSERT INTO fixture_state(value) VALUES (?)", (marker,))
    config = "yolo=true\n[daemon]\nstart_timeout_seconds=2\n"
    (legacy / "config.toml").write_text(config, encoding="utf-8")
    env = environment(user / ".amail")
    env.pop("AMAIL_HOME")
    env.update({"HOME": str(user), "XDG_DATA_HOME": str(xdg_root)})
    target = user / ".amail"
    with (legacy / "refresh.lock").open("wb") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        blocked = invocation(client, env, "daemon", "status", code=1)
        assert not blocked.stdout and blocked.stderr
        assert not (target / ".legacy-migration-complete").exists()
        assert not (target / ".legacy-migration-pending").exists()
    assert object_result(client, env, "daemon", "status") == {"running": False}
    assert (target / ".legacy-migration-complete").is_file()
    assert not (target / ".legacy-migration-pending").exists()
    assert (target / "config.toml").read_text(encoding="utf-8") == config
    for directory in (legacy, target):
        for name, marker in expected.items():
            with closing(sqlite3.connect(directory / name)) as db:
                assert db.execute("SELECT value FROM fixture_state").fetchall() == [(marker,)]
    assert object_result(client, env, "daemon", "status") == {"running": False}
    print("PASS isolated locked legacy SQLite/config migration resumes before CLI status without starting daemon")


def verify(candidate: Path, version: str, scratch: Path) -> None:
    helper = candidate.with_name("amaild.exe" if sys.platform == "win32" else "amaild")
    assert helper.is_file() and not helper.is_symlink(), "split package has no real amaild companion"
    with tempfile.TemporaryDirectory(prefix="split installation ", dir=scratch) as directory:
        root = Path(directory)
        installed = root / "bin path with spaces"
        installed.mkdir()
        client = installed / candidate.name
        daemon = installed / helper.name
        shutil.copy2(candidate, client)
        shutil.copy2(helper, daemon)
        lifecycle(client, daemon, root / "state path with spaces", version)
        migration(client, root)
        daemon.unlink()
        missing_companion(client, root / "without helper state", version, candidate.parent)
        incompatible_companion(client, daemon, root / "incompatible helper state")
