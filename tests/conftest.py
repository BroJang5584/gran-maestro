"""Pytest harness compatibility for plugin-cache guarded hooks."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True, scope="session")
def _run_guarded_hooks_from_plugin_cache(request: pytest.FixtureRequest) -> None:
    """Rewrite test-only `bash <mst-hook>` calls to a plugin cache shaped path.

    T01 added a production guard that intentionally fail-opens when hooks are run
    outside Claude's plugin cache/marketplace directories. Many older regression
    tests still execute hook scripts from the source tree or from temporary
    project `hooks/` directories. This wrapper keeps those tests exercising the
    hook body without weakening the production guard.
    """
    # Keep the generated cache path short enough for Windows junctions. The
    # pytest basetemp path can already consume most of MAX_PATH before the
    # required `.claude/plugins/cache/...` suffix is appended.
    wrapper_dir = Path(tempfile.mkdtemp(prefix="mst-hook-wrapper-"))
    cache_root = Path(tempfile.mkdtemp(prefix="mst-hook-cache-"))
    if os.name == "nt":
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
            pytest.skip("Bash-based hook tests require Git Bash or MSYS2 on Windows", allow_module_level=True)

        runner = Path(__file__).resolve().parents[1] / "scripts" / "tests" / "portable_bash_runner.py"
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
    else:
        wrapper_path = wrapper_dir / "bash"
        wrapper_path.write_text(
        f"""#!/bin/bash
set -euo pipefail

real_bash="/bin/bash"
cache_root={str(cache_root)!r}

if [ "$#" -gt 0 ]; then
  script="$1"
  base="$(basename "$script" 2>/dev/null || true)"
  case "$base" in
    mst-session-init.sh|mst-pre-tool-use.sh|mst-stop-hook.sh|mst-auto-chain-context.sh)
      script_dir="$(cd "$(dirname "$script")" && pwd)"
      case "$script_dir" in
        */.claude/plugins/cache/*/hooks|*/.claude/plugins/marketplaces/*/hooks)
          ;;
        *)
          # T09 relaxed guard 호환: lib/sha256.bash + parent .git/.gran-maestro 마커가 있으면
          # 정상 hooks 디렉토리이므로 redirection 없이 그대로 실행 (relaxed guard가 통과시킴).
          parent_dir="$(dirname "$script_dir")"
          if [ -f "$script_dir/lib/sha256.bash" ] \
             && {{ [ -e "$parent_dir/.git" ] || [ -d "$parent_dir/.gran-maestro" ]; }}; then
            : # passthrough; T09 relaxed guard accepts this path
          else
            safe_id="$(printf '%s' "$script_dir" | shasum -a 256 | awk '{{print $1}}')"
            target_root="$cache_root/$safe_id/.claude/plugins/cache/gran-maestro/mst/TEST"
            target_hooks="$target_root/hooks"
            mkdir -p "$target_hooks"
            cp "$script" "$target_hooks/$base"
            chmod +x "$target_hooks/$base"

            # T09: hooks/lib 동시 복사 — fast path python script 로드 보장
            if [ -d "$script_dir/lib" ]; then
              rm -rf "$target_hooks/lib"
              cp -R "$script_dir/lib" "$target_hooks/lib"
            fi

            source_scripts="$(cd "$script_dir/.." && pwd)/scripts"
            rm -rf "$target_root/scripts"
            if [ -d "$source_scripts" ]; then
              ln -s "$source_scripts" "$target_root/scripts"
            else
              mkdir -p "$target_root/scripts"
            fi

            shift
            exec "$real_bash" "$target_hooks/$base" "$@"
          fi
          ;;
      esac
      ;;
  esac
fi

exec "$real_bash" "$@"
""",
            encoding="utf-8",
        )
        wrapper_path.chmod(0o755)
    os.environ["PATH"] = f"{wrapper_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    if os.name != "nt":
        return

    # CreateProcess does not resolve a bare `bash` to a `.cmd` file on
    # Windows. Rewrite subprocess calls at the pytest boundary so legacy
    # tests using `subprocess.run(["bash", ...])` use the same real Git Bash
    # bridge as tests that resolve the executable explicitly.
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
