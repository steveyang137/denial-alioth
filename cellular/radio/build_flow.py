#!/usr/bin/env python3
"""Check the two-object X55M trial with both standard resume formats."""
from pathlib import Path
import runpy
import subprocess


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUT = ROOT / "out/alioth-x55-radio-flow-v1"
RAM = runpy.run_path(str(HERE / "build_ram.py"))
_pr = RAM["_pr"]
STACK, require = _pr.STACK, _pr.require
PATCH_SHA = "18f4ca3ef5b8e120989a364b09ca4c1b5c983ffe7ae8aa91a6a9effe1d1f36a0"
TRANSPORT_SHA = "01ce29d4ff01fc48d7e6b89db02c195d652ee0a664cbe5762718c2f46c7c7a20"
PINS = {**RAM["source_pins"](), "pr-transport.h": TRANSPORT_SHA}
FLOW = {"confirm_at": 5, "stop_at": 10, "resume_min_bytes": 20,
        "resume_headers": ["transfer_ports", "control_ports_unique_waiter"]}


def flow_sources(work):
    RAM["ram_sources"](work)
    patch = _pr.pinned(HERE / "flow-transport.patch", PATCH_SHA)
    subprocess.run(["patch", "--batch", "--forward", "--silent", "--fuzz=0", "-p1",
                    "pr-transport.h"], input=patch.read_bytes(), cwd=work, check=True, timeout=10)
    for name, sha in PINS.items():
        _pr.pinned(work / name, sha)


_pr.pr_sources = flow_sources
plan = _pr.plan


def build(kernel):
    return RAM["package"](_pr.build(kernel), PINS, OUTPUT, flow=FLOW)


if __name__ == "__main__":
    RAM["run_pair"](build, OUTPUT, __doc__)
