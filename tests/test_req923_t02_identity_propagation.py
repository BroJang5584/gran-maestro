from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.mst_cmds import session


SID = "MST-REQ-923-20260903T130000000Z-propag8d"
ROOT_ID = "REQ-923"


def _identity_context() -> dict[str, object]:
    return {"schema_version": 1, "mst_session_id": SID, "root_mst_id": ROOT_ID, "scope": "request"}


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in ("MST_SESSION_ID", "MST_CONTEXT_JSON", "MST_HOOK_STDIN_RAW"):
        env.pop(key, None)
    env["MST_FLOW_DISABLE_ATEXIT"] = "1"
    return env


def test_full_identity_survives_two_python_subprocess_boundaries(tmp_path: Path) -> None:
    context = json.dumps(_identity_context(), separators=(",", ":"))
    first_child = """
import json
import os
import subprocess
import sys
from scripts.mst_cmds import session

child_env = session.child_env_with_required_session_context()
probe = r'''
import json
import os
print(json.dumps({
    "mst_session_id": os.environ.get("MST_SESSION_ID"),
    "context": json.loads(os.environ["MST_CONTEXT_JSON"]),
}))
'''
result = subprocess.run([sys.executable, "-c", probe], env=child_env, capture_output=True, text=True, check=True)
print(result.stdout, end="")
"""
    env = _clean_env()
    env.update({"MST_SESSION_ID": SID, "MST_CONTEXT_JSON": context})
    result = subprocess.run([sys.executable, "-c", first_child], cwd=tmp_path, env={**env, "PYTHONPATH": str(REPO_ROOT)}, capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed["mst_session_id"] == SID
    assert observed["context"]["mst_session_id"] == SID
    assert observed["context"]["root_mst_id"] == ROOT_ID
    assert len(observed["mst_session_id"]) == len(SID)
    assert observed["mst_session_id"] != SID.rsplit("-", 1)[0]


def test_hook_boundary_accepts_full_matching_identity_without_legacy_alias(tmp_path: Path) -> None:
    hook = REPO_ROOT / "hooks" / "mst-auto-chain-context.sh"
    payload = {"hook_event_name": "UserPromptSubmit", "mst_session_id": SID}
    env = _clean_env()
    env.update({"MST_SESSION_ID": SID, "MST_CONTEXT_JSON": json.dumps(_identity_context(), separators=(",", ":"))})
    result = subprocess.run(["bash", str(hook)], cwd=tmp_path, input=json.dumps(payload), env=env, capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode == 0
    assert "invalid MST_SESSION_ID" not in result.stderr
    assert "mismatch" not in result.stderr.lower()


def _tree(path: Path) -> list[tuple[str, str, bytes | None]]:
    if not path.exists() and not path.is_symlink():
        return []
    entries: list[tuple[str, str, bytes | None]] = []
    for entry in sorted(path.rglob("*")):
        relative = str(entry.relative_to(path))
        if entry.is_symlink():
            entries.append((relative, "link", os.readlink(entry).encode()))
        elif entry.is_dir():
            entries.append((relative, "dir", None))
        else:
            entries.append((relative, "file", entry.read_bytes()))
    return entries


def test_linux_symlink_state_root_is_rejected_without_following_writes(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("Linux symlink fixture is covered by the Windows junction test on Windows")
    victim = tmp_path / "victim"
    victim.mkdir()
    base = tmp_path / ".gran-maestro"
    base.symlink_to(victim, target_is_directory=True)
    before = _tree(victim)
    with pytest.raises(session.RootSessionCreateError):
        session.ensure_root_session_artifacts(base, ROOT_ID, mst_session_id=SID)
    assert _tree(victim) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows junction/reparse fixture requires Windows")
def test_windows_junction_state_root_is_rejected_without_following_writes(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.mkdir()
    base = tmp_path / ".gran-maestro"
    created = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(base), str(victim)], capture_output=True, text=True, check=False)
    if created.returncode != 0:
        pytest.skip(f"Windows junction fixture unavailable: {created.stderr.strip() or created.stdout.strip()}")
    before = _tree(victim)
    with pytest.raises(session.RootSessionCreateError):
        session.ensure_root_session_artifacts(base, ROOT_ID, mst_session_id=SID)
    assert _tree(victim) == before


def test_runtime_state_under_gran_maestro_is_git_ignored(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("/.gran-maestro/\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "MST test"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", ".gitignore"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=tmp_path, check=True)
    session.ensure_root_session_artifacts(tmp_path / ".gran-maestro", ROOT_ID, mst_session_id=SID)
    status = subprocess.run(["git", "status", "--short"], cwd=tmp_path, capture_output=True, text=True, check=True)
    ignored = subprocess.run(["git", "status", "--short", "--ignored"], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert status.stdout == ""
    assert "!! .gran-maestro/" in ignored.stdout
