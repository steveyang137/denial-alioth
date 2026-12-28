#!/usr/bin/env python3
"""Build the dual physical-slot trial, preserving the verified IID3 service."""
import argparse
import json
from pathlib import Path
import runpy
import subprocess


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUT = ROOT / "out/alioth-x55-radio-tray-v1"
IID3 = runpy.run_path(str(HERE / "build_iid3.py"))
_pr = IID3["_pr"]
STACK, require = _pr.STACK, _pr.require
PATCH_SHA = "e06c5bab60a387456a322e2788d4652b6db6ec6399c3b063a94247db3f799340"
WIRE_SHA = "0e4cc50e26e3af7954e40256f8865a3cad4a80223db12a92e2a3de31ab07d42f"


def tray_sources(work):
    IID3["iid3_sources"](work)
    patch = _pr.pinned(HERE / "empty-tray.patch", PATCH_SHA)
    subprocess.run(["patch", "--batch", "--forward", "--silent", "--fuzz=0", "-p1"],
                   cwd=work, check=True, input=patch.read_bytes(), timeout=10)
    for name, sha in {**IID3["PR_SOURCES"], "pr-transport.h": IID3["IID3_SHA"],
                      "ipcr-wire.h": WIRE_SHA}.items():
        _pr.pinned(work / name, sha)


# The module instance belongs to this run only. It retains the same kernel,
# read-only file service, message allowlist, budgets and guest checks.
_pr.pr_sources = tray_sources
plan = _pr.plan


def build(kernel):
    files = IID3["build"](kernel)
    manifest = json.loads(files["manifest.json"])
    require(manifest["format"] == IID3["OUTPUT"].name and
            manifest["sources_sha256"]["ipcr-wire.h"] == WIRE_SHA,
            "unexpected tray profile")
    manifest["format"] = OUTPUT.name
    manifest["presence_check"] = {
        "consecutive_samples": 2, "physical_absent": 2, "logical_slots": 2,
        "logical_states": ["absent", "error_no_atr"], "applications": 0,
    }
    files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    del files["SHA256SUMS"]
    files["SHA256SUMS"] = STACK["sums"](files)
    return files


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = cli.parse_args()
    a, b = (build(kernel) for kernel in STACK["KERNELS"])
    require(a == b, "independent tray builds differ")
    if not args.test:
        STACK["publish"](OUTPUT, a, args.check)
    print("PASS two matching dual-slot builds, isolated IPCR and four diskless guests")
    print(a["SHA256SUMS"].decode(), end="")


if __name__ == "__main__":
    main()
