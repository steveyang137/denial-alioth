#!/usr/bin/env python3
"""Build the X55M trial with guarded, one-shot power transitions."""
import json
from pathlib import Path
import runpy
import subprocess


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUT = ROOT / "out/alioth-x55-radio-power-v1"
FLOW = runpy.run_path(str(HERE / "build_flow.py"))
RAM, _pr = FLOW["RAM"], FLOW["_pr"]
STACK, require = _pr.STACK, _pr.require
PATCH_SHA = "bec7da33ea47be5d69b9d61c7d44bc0da3bd31450e97bbbdf259b7a0586a36f3"
PINS = {
    **FLOW["PINS"],
    "ipcr-wire.h": "0ce38d51624d248b30e18100b97322e3d26f13128307f0b730cfe5e64ab14558",
    "pr-gates.h": "aa0a17a87b05e188ec5b1b246e6747ce61c069194084b2a6af735f8d154cbe52",
}
CONTROL = {
    "max_transactions": 27, "max_pending_per_service": 10,
    "before_each_action": {
        "fresh_empty_samples": 2, "same_mode": True, "unrestricted": True,
        "immediately_preceding_nas_registration": [0, 2],
    },
    "temporary_low_power": {"from_mode": 5, "to_mode": 1, "max_attempts": 1},
    "online": {"from_mode": 1, "also_from_initial_mode": 3, "to_mode": 0, "max_attempts": 1},
    "scan": {"required_mode": 0, "max_attempts": 1},
}


def power_sources(work):
    """Apply the two header changes to the fully checked flow candidate."""
    FLOW["flow_sources"](work)
    path = HERE / "power-gates.patch"
    require(path.is_file() and not path.is_symlink(), "missing or indirect power patch")
    delta = path.read_bytes()
    require(_pr.digest(delta) == PATCH_SHA, "changed power patch")
    for marker, prefix in ((b"--- ", b"a/"), (b"+++ ", b"b/")):
        names = [line[4:].split(b"\t", 1)[0] for line in delta.splitlines() if line.startswith(marker)]
        require(sorted(names) == [prefix + b"ipcr-wire.h", prefix + b"pr-gates.h"],
                "unexpected power patch targets")
    before = set(work.iterdir())
    subprocess.run(["patch", "--batch", "--forward", "--silent", "--fuzz=0", "-p1"],
                   cwd=work, check=True, input=delta, timeout=10)
    require(set(work.iterdir()) == before, "unexpected power stage contents")
    for name, sha in PINS.items():
        _pr.pinned(work / name, sha)


# Keep the original boot, module ABI, file-service and diskless guest checks.
_pr.pr_sources = power_sources
plan = _pr.plan


def build(kernel):
    files = RAM["package"](_pr.build(kernel), PINS, OUTPUT, flow=FLOW["FLOW"])
    manifest = json.loads(files["manifest.json"])
    manifest["control"] = CONTROL
    files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    del files["SHA256SUMS"]
    files["SHA256SUMS"] = STACK["sums"](files)
    return files


if __name__ == "__main__":
    RAM["run_pair"](build, OUTPUT, __doc__)
