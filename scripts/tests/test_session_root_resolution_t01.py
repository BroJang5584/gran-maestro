from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.mst_cmds import _common


REPO_ROOT = Path(__file__).resolve().parents[2]
MST = REPO_ROOT / "scripts" / "mst.py"


def _git_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


def _run(root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged.update(env or {})
    return subprocess.run(
        [sys.executable, str(MST), *args], cwd=root, capture_output=True,
        text=True, env=merged, check=False, timeout=30,
    )


def test_nested_git_root_bootstrap_and_resolve_keep_full_identity(tmp_path: Path) -> None:
    root = _git_project(tmp_path)
    nested = root / "src" / "deep"
    nested.mkdir(parents=True)
    bootstrap = _run(root, "session", "bootstrap", "--root-mst-id", "DBG-101", "--json")
    assert bootstrap.returncode == 0, bootstrap.stderr
    boot_payload = json.loads(bootstrap.stdout)
    session_id = boot_payload["mst_session_id"]
    context = json.dumps({"schema_version": 1, "mst_session_id": session_id, "root_mst_id": "DBG-101"})
    resolved = _run(nested, "session", "resolve", "--json", env={"MST_SESSION_ID": session_id, "MST_CONTEXT_JSON": context})
    assert resolved.returncode == 0, resolved.stderr
    payload = json.loads(resolved.stdout)
    assert payload["mst_session_id"] == session_id
    assert payload["root_mst_id"] == "DBG-101"


def test_debug_root_selection_from_nested_cwd_uses_project_state(tmp_path: Path) -> None:
    root = _git_project(tmp_path)
    nested = root / "packages" / "service" / "debug"
    nested.mkdir(parents=True)
    state_root = root / ".gran-maestro"
    state_root.mkdir()
    assert _common.project_root_from_cwd(nested) == root
    assert _common.find_base_dir(nested) == state_root
    assert _common.base_dir_from_project(_common.project_root_from_cwd(nested)) == state_root


def test_find_base_dir_rejects_canonical_state_symlink(tmp_path: Path) -> None:
    root = _git_project(tmp_path)
    target = tmp_path / "target-state"
    target.mkdir()
    (root / ".gran-maestro").symlink_to(target, target_is_directory=True)
    with pytest.raises(_common.CanonicalStateRootError) as raised:
        _common.find_base_dir(root)
    assert raised.value.reason == "canonical_state_root_is_symlink"


def test_symlink_bootstrap_emits_reason_and_does_not_mutate_target(tmp_path: Path) -> None:
    root = _git_project(tmp_path)
    target = tmp_path / "target-state"
    target.mkdir()
    marker = target / "marker"
    marker.write_text("unchanged", encoding="utf-8")
    (root / ".gran-maestro").symlink_to(target, target_is_directory=True)
    result = _run(root, "session", "bootstrap", "--root-mst-id", "DBG-102", "--json")
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == "canonical_state_root_is_symlink"
    assert payload["mutation_performed"] is False
    assert marker.read_text(encoding="utf-8") == "unchanged"
    assert list(target.iterdir()) == [marker]


@pytest.mark.parametrize(("env", "expected"), [({}, "missing_canonical_mst_session_id"), ({"MST_CONTEXT_JSON": "{"}, "invalid_canonical_mst_session_id")])
def test_session_identity_failures_have_distinct_reason_codes(tmp_path: Path, env: dict[str, str], expected: str) -> None:
    root = _git_project(tmp_path)
    result = _run(root, "session", "resolve", "--json", env=env)
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["code"] == expected
    assert payload["mutation_performed"] is False
