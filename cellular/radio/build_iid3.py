#!/usr/bin/env python3
"""Build an isolated X55M read-only service with a raw QRTR instance word of 3."""
import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUT = ROOT / "out/alioth-x55-radio-iid3-v1"

# A private module instance keeps the original builder and its output separate.
# Reuse its validation, guest init and both MHI core variants unchanged.
_spec = spec_from_file_location("alioth_iid3_base", HERE / "build_pr.py")
_pr = module_from_spec(_spec)
_spec.loader.exec_module(_pr)
STACK, require, digest = _pr.STACK, _pr.require, _pr.digest
_stage_pr = _pr.pr_sources

# Effective sources from the 0x301 trial, after applying both PR patches.
PR_SOURCES = {
    "alioth_ipcr.c": "cf6d29c907e1a6c6768ee00d5cb41e1fd707ad06c2c1e00e306d0f7cf3058d78",
    "ipcr-wire.h": "a2bcc9113cf3df0aa4359664aff60b726a50fb8940833112eac71ea07e7d3868",
    "pr-gates.h": "56c796d8154cd46aa62e395d44b5ccebe58d81819f75c40b1ebad22128c7a513",
    "pr-transport.h": "15560a383e1351de8d41f3baa7113199ee48e97db30de18f381961088e1628b1",
}
IID3_SHA = "f5fe88e3a1312f12fc3064f776ff2ca7c570e1d80258bba64a549f76f13e2d6b"


def iid3_sources(work):
    """Stage the PR client in fresh scratch space and change only NEW_SERVER."""
    target = work / "pr-transport.h"
    require(not target.exists() and not target.is_symlink(), "fresh PR staging directory required")
    _stage_pr(work)
    for name, sha in PR_SOURCES.items():
        _pr.pinned(work / name, sha)
    # Apollo SDX55 reference for the complete 32-bit instance field:
    # https://github.com/royka1/Xiaomi-Apollo-pmOS-packages/blob/4c52c8bc8f8bd23a0e31dcd944a15f838777c3e2/tqftpserv-sdx55/tqftpserv.c#L977-L983
    old = b"put_unaligned_le32(0x301, out + 40); /* version 1, instance 3 */"
    new = b"put_unaligned_le32(0x00000003, out + 40); /* complete instance word */"
    raw = target.read_bytes()
    require(raw.count(old) == 1, "unexpected PR advertisement")
    target.write_bytes(raw.replace(old, new))
    _pr.pinned(target, IID3_SHA)


_pr.pr_sources = iid3_sources
plan = _pr.plan


def build(kernel):
    files = _pr.build(kernel)
    manifest = json.loads(files["manifest.json"])
    require(manifest["format"] == "alioth-x55-radio-pr-v1" and
            manifest["file_service"] == {"service": 4096, "instance": 3, "read_only": True} and
            manifest["sources_sha256"]["pr-transport.h"] == IID3_SHA,
            "unexpected IID3 service profile")
    manifest["format"] = OUTPUT.name
    service = manifest["file_service"]
    service["wire_instance"] = service.pop("instance")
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
    require(a == b, "independent IID3 builds differ")
    if not args.test:
        STACK["publish"](OUTPUT, a, args.check)
    print("PASS two matching IID3 builds, isolated IPCR and four diskless guests")
    print(a["SHA256SUMS"].decode(), end="")


if __name__ == "__main__":
    main()
