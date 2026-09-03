"""Low-latency entrypoint for the Stop hook judge.

The normal mst.py facade imports every command module before dispatching. The
Stop hook has a strict startup budget, so this entrypoint loads only the
shared/session facades and stop_judge implementation needed for this command.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
import types
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
MST_CMDS_ROOT = REPO_ROOT / "scripts" / "mst_cmds"


def _load_module(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"unable to load {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_runtime() -> types.ModuleType:
    # Bypass scripts.mst_cmds.__init__, whose eager imports cover the entire
    # command surface. The loaded modules still receive their canonical names.
    package = types.ModuleType("scripts.mst_cmds")
    package.__path__ = [str(MST_CMDS_ROOT)]
    package.__package__ = "scripts.mst_cmds"
    sys.modules["scripts.mst_cmds"] = package

    common = _load_module("scripts.mst_cmds._common", MST_CMDS_ROOT / "_common.py")
    setattr(package, "_common", common)
    env_alias = _load_module(
        "scripts.mst_cmds.env_alias_compat",
        MST_CMDS_ROOT / "env_alias_compat.py",
    )
    setattr(package, "env_alias_compat", env_alias)
    session = _load_module("scripts.mst_cmds.session", MST_CMDS_ROOT / "session.py")
    setattr(package, "session", session)
    return _load_module("scripts.mst_cmds.stop_judge", MST_CMDS_ROOT / "stop_judge.py")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mst.py hook stop judge")
    parser.add_argument("--stdin-file", required=True)
    parser.add_argument("--hook-timeout-ms", required=True, type=int)
    args = parser.parse_args(argv)
    stop_judge = _load_runtime()
    return int(stop_judge.cmd_hook_stop_judge(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
