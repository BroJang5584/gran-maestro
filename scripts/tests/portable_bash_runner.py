"""Windows bridge for pytest's Bash-based hook tests.

The production hook implementation remains the canonical POSIX shell script.
This helper only supplies the same test harness behavior on Windows: resolve
Git Bash and preserve the plugin-cache path rewrite used by tests/conftest.py.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


HOOK_NAMES = {
    "mst-session-init.sh",
    "mst-pre-tool-use.sh",
    "mst-stop-hook.sh",
    "mst-auto-chain-context.sh",
}
_COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")
_WINDOWS_PATH_RE = re.compile(r"(?P<drive>[A-Za-z]):(?P<rest>[\\/][^\"\r\n]*)")


def _rewrite_windows_paths_for_git_bash(text: str) -> str:
    """Make Windows paths embedded in ``bash -c`` source addressable by MSYS.

    Python tests interpolate ``Path`` objects into shell source. On Windows
    that produces values such as ``C:\\Users\\...``; Git Bash treats the
    backslashes as shell escapes and cannot source the intended file. Convert
    drive-qualified paths before handing the source to the real Bash process.
    """

    def replace(match: re.Match[str]) -> str:
        rest = match.group("rest").replace("\\", "/")
        return f"/{match.group('drive').lower()}{rest}"

    return _WINDOWS_PATH_RE.sub(replace, text)


def _is_cache_path(path: Path) -> bool:
    normalized = path.as_posix()
    return "/.claude/plugins/cache/" in normalized or "/.claude/plugins/marketplaces/" in normalized


def _is_relaxed_source_path(path: Path) -> bool:
    parent = path.parent.parent
    return (path.parent / "lib" / "sha256.bash").is_file() and (
        (parent / ".git").exists() or (parent / ".gran-maestro").exists()
    )


def _to_git_bash_path(path: Path) -> str:
    """Convert a Windows path to the MSYS path Git Bash exposes to scripts."""
    normalized = path.resolve().as_posix()
    if len(normalized) >= 2 and normalized[1] == ":":
        return f"/{normalized[0].lower()}{normalized[2:]}"
    return normalized


def _git_bash_test_path_prefix() -> str:
    """Return the test-controlled PATH prefix in Git Bash notation.

    Git Bash prepends `/mingw64/bin` and `/usr/bin` to PATH at startup. That
    is correct for a real shell session, but it hides a test fixture's fake
    `git` executable. Keep the entries before our wrapper directory and
    re-apply them inside the shell after startup.
    """
    wrapper = os.environ.get("MST_TEST_BASH_WRAPPER")
    if not wrapper:
        return ""
    wrapper_dir = Path(wrapper).resolve().parent
    entries: list[str] = []
    for raw_entry in os.environ.get("PATH", "").split(os.pathsep):
        if not raw_entry:
            continue
        entry = Path(raw_entry)
        entries.append(_to_git_bash_path(entry))
        try:
            if entry.resolve() == wrapper_dir:
                return ":".join(entries)
        except OSError:
            continue
    return ""


def _prepare_bash_invocation(command: list[str]) -> tuple[list[str], dict[str, str] | None]:
    """Preserve Windows test PATH ordering inside the Git Bash process."""
    prefix = _git_bash_test_path_prefix()
    if not prefix:
        return command, None

    env = os.environ.copy()
    env["MST_PORTABLE_BASH_PATH_PREFIX"] = prefix
    prepared = list(command)
    if prepared and prepared[0] in {"-c", "-lc"} and len(prepared) >= 2:
        prepared[1] = _rewrite_windows_paths_for_git_bash(prepared[1])
        prepared[1] = (
            'export PATH="$MST_PORTABLE_BASH_PATH_PREFIX:$PATH"; '
            + prepared[1]
        )
    elif prepared and not prepared[0].startswith("-"):
        # Source the script in the same shell so PATH is corrected before the
        # hook's first `git`/`python3` lookup and BASH_SOURCE stays meaningful.
        script_arg = prepared[0]
        prepared = [
            "-c",
            'export PATH="$MST_PORTABLE_BASH_PATH_PREFIX:$PATH"; '
            'source "$1" "${@:2}"',
            # Bash sets $0 from this argument. Matching it to BASH_SOURCE[0]
            # preserves direct-execution guards such as the Stop hook's.
            script_arg,
            *prepared,
        ]
    return prepared, env


def _cache_hook_path(script: Path, cache_root: Path) -> Path:
    script = script.resolve()
    # On Windows Git Bash normalizes drive-letter paths to /c/... before the
    # shell hook evaluates its path guard, so source-tree paths are not safely
    # equivalent to the relaxed POSIX source path. Always use a cache-shaped
    # copy unless the caller already supplied one.
    if _is_cache_path(script):
        return script

    safe_id = hashlib.sha256(str(script.parent).encode("utf-8")).hexdigest()
    target_root = cache_root / safe_id / ".claude" / "plugins" / "cache" / "gran-maestro" / "mst" / "TEST"
    target_hooks = target_root / "hooks"
    target_hooks.mkdir(parents=True, exist_ok=True)
    shutil.copy2(script, target_hooks / script.name)

    source_lib = script.parent / "lib"
    target_lib = target_hooks / "lib"
    if source_lib.is_dir():
        shutil.copytree(source_lib, target_lib, dirs_exist_ok=True, ignore=_COPY_IGNORE)

    source_scripts = script.parent.parent / "scripts"
    target_scripts = target_root / "scripts"
    if source_scripts.is_dir() and not target_scripts.exists():
        if os.name == "nt":
            # The POSIX harness symlinks this directory. A Windows junction
            # provides the same behavior without copying the whole repository
            # (and without hitting MAX_PATH in the large scripts tree).
            junction_command = f'mklink /J "{target_scripts}" "{source_scripts}"'
            linked = subprocess.run(
                ["cmd.exe", "/d", "/c", junction_command],
                check=False,
                capture_output=True,
                text=True,
            ).returncode == 0
            if not linked:
                shutil.copytree(source_scripts, target_scripts, ignore=_COPY_IGNORE)
        else:
            shutil.copytree(source_scripts, target_scripts, ignore=_COPY_IGNORE)
    return target_hooks / script.name


def main(argv: list[str]) -> int:
    if len(argv) < 5 or argv[0] != "--real-bash" or argv[2] != "--cache-root":
        print(
            "usage: portable_bash_runner.py --real-bash <path> --cache-root <path> [bash args...]",
            file=sys.stderr,
        )
        return 2

    real_bash = Path(argv[1])
    cache_root = Path(argv[3])
    command = argv[4:]
    if not real_bash.is_file():
        print(f"bash executable not found: {real_bash}", file=sys.stderr)
        return 127

    if command and not command[0].startswith("-"):
        script = Path(command[0])
        if script.name in HOOK_NAMES and script.is_file():
            command[0] = _to_git_bash_path(_cache_hook_path(script, cache_root))

    command, env = _prepare_bash_invocation(command)
    result = subprocess.run([str(real_bash), *command], check=False, env=env)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
