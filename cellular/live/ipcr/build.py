#!/usr/bin/env python3
"""Build and verify the isolated K40 IPCR client with read-only signal monitoring."""
import json
from pathlib import Path
import runpy
import subprocess
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUTPUT = ROOT / "out/alioth-x55-live-ipcr-v1"
# The existing X55 builder adds the scripts directory to sys.path. Keep
# that import local so another builder can load this profile repeatedly.
_path = sys.path[:]
try:
    POWER = runpy.run_path(str(ROOT / "cellular/radio/build_power.py"))
finally:
    sys.path[:] = _path
_pr, STACK, require = (POWER[key] for key in ("_pr", "STACK", "require"))
PATCH_SHA = "9d35469b0cc6e04cb2266627dbec846159cb33fffa27dc551e6f4eabdd81675c"
PINS = {
    "alioth_ipcr.c": "72ff27aa75f284f12887e4ff8d14db0911fcd11745a43c228b1bcbf2d35f5e31",
    "ipcr-wire.h": "c33626755323edbfdb2670bee9607fc919c2719909850102baa7539f195b0503",
    "pr-gates.h": "1658d495b397f2a63c936332010111687c7e39735e8998c0ce14e73668d15904",
    "pr-transport.h": "84c07f1705385fe4e91654e9a472da19c46e0a6ed30fd7380d517f52748ef17a",
}
CONTROL = {
    **{key: POWER["CONTROL"][key] for key in ("before_each_action", "max_pending_per_service",
                                             "temporary_low_power", "online")},
    "scan": {"max_attempts": 0},
    "max_requests_to_first_signal": 24,
    "transactions": {"first": 1, "last": 65535, "wrap_to": 1, "max_requests": 2**32 - 1},
    "monitoring": {
        "read_only": True, "sequence": ["card", "physical", "mode", "serving", "signal"],
        "mode": 0, "registration": [0, 2], "signal_to_next_card_min_ms": 2000,
        "stop_on_query_failure": True,
    },
}


def live_sources(work):
    """Stage just the four verified sources in a standalone or external module build."""
    work = Path(work)
    require(work.is_dir() and not work.is_symlink(), "invalid IPCR staging directory")
    if not all((work / name).exists() for name in PINS):
        POWER["power_sources"](work)
        patch = _pr.pinned(HERE / "live-ipcr.patch", PATCH_SHA)
        before = set(work.iterdir())
        subprocess.run(["patch", "--batch", "--forward", "--silent", "--fuzz=0", "-p1"],
                       cwd=work, check=True, input=patch.read_bytes(), timeout=10)
        require(set(work.iterdir()) == before, "unexpected live IPCR patch outputs")
    for name, sha in PINS.items():
        _pr.pinned(work / name, sha)


# The power profile owns a private copy of the historical PR builder.
# Preserve its source checks, module ABI checks and diskless VM checks.
_pr.pr_sources = live_sources
plan = _pr.plan


def build(kernel):
    files = POWER["RAM"]["package"](_pr.build(kernel), PINS, OUTPUT, flow=POWER["FLOW"]["FLOW"])
    manifest = json.loads(files["manifest.json"])
    manifest["control"] = CONTROL
    files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    del files["SHA256SUMS"]
    files["SHA256SUMS"] = STACK["sums"](files)
    return files


if __name__ == "__main__":
    POWER["RAM"]["run_pair"](build, OUTPUT, __doc__)
