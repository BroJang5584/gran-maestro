"""Windows compatibility harness for Bash-based script tests."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True, scope="session")
def _configure_windows_bash(request: pytest.FixtureRequest) -> None:
    if os.name != "nt":
        return

    real_bash = shutil.which("bash.exe")
    if not real_bash:
        for candidate in (
            Path(os.environ.get("ProgramFiles", r"C:\\Program Files")) / "Git" / "bin" / "bash.exe",
            Path(os.environ.get("ProgramFiles", r"C:\\Program Files")) / "Git" / "usr" / "bin" / "bash.exe",
        ):
            if candidate.is_file():
                real_bash = str(candidate)
                break
    if not real_bash:
        pytest.skip("Bash-based script tests require Git Bash or MSYS2 on Windows", allow_module_level=True)

    wrapper_dir = Path(tempfile.mkdtemp(prefix="mst-script-bash-wrapper-"))
    cache_root = Path(tempfile.mkdtemp(prefix="mst-script-cache-"))
    runner = Path(__file__).resolve().parents[2] / "scripts" / "tests" / "portable_bash_runner.py"
    wrapper_path = wrapper_dir / "bash.cmd"
    wrapper_path.write_text(
        "@echo off\r\n"
        f'"{sys.executable}" "{runner}" --real-bash "{real_bash}" --cache-root "{cache_root}" %*\r\n'
        "exit /b %errorlevel%\r\n",
        encoding="utf-8",
    )
    python3_shim = wrapper_dir / "python3"
    python3_shim.write_text("#!/usr/bin/env bash\nexec python \"$@\"\n", encoding="utf-8")
    python3_shim.chmod(0o755)
    os.environ["MST_TEST_BASH_WRAPPER"] = str(wrapper_path)
    os.environ["PATH"] = f"{wrapper_dir}{os.pathsep}{os.environ.get('PATH', '')}"

    # A bare `bash` cannot resolve to `bash.cmd` through CreateProcess. Keep
    # all Bash-based tests on the portable runner, including subprocess calls
    # that do not resolve the executable themselves.
    patcher = pytest.MonkeyPatch()
    original_popen = subprocess.Popen

    def portable_popen(*popen_args, **popen_kwargs):
        def rewrite(command):
            if isinstance(command, (list, tuple)) and command:
                if str(command[0]).lower() in {"bash", "bash.exe"}:
                    return [
                        str(sys.executable),
                        str(runner),
                        "--real-bash",
                        str(real_bash),
                        "--cache-root",
                        str(cache_root),
                        *command[1:],
                    ]
            return command

        if popen_args:
            original_command = popen_args[0]
            rewritten_command = rewrite(original_command)
            if rewritten_command is not original_command:
                env = dict(popen_kwargs.get("env") or os.environ)
                env["MST_TEST_ORIGINAL_PARENT_PPID"] = str(os.getpid())
                popen_kwargs["env"] = env
            popen_args = (rewritten_command, *popen_args[1:])
        elif "args" in popen_kwargs:
            original_command = popen_kwargs["args"]
            rewritten_command = rewrite(original_command)
            if rewritten_command is not original_command:
                env = dict(popen_kwargs.get("env") or os.environ)
                env["MST_TEST_ORIGINAL_PARENT_PPID"] = str(os.getpid())
                popen_kwargs["env"] = env
            popen_kwargs["args"] = rewritten_command
        return original_popen(*popen_args, **popen_kwargs)

    patcher.setattr(subprocess, "Popen", portable_popen)
    request.addfinalizer(patcher.undo)
