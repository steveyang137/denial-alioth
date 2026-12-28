#!/usr/bin/env python3
"""Build the X55M tray trial with two bounded, nonpersistent RAM objects."""
import argparse
import json
from pathlib import Path
import runpy
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUTPUT = ROOT / "out/alioth-x55-radio-ram-v1"
TRAY = runpy.run_path(str(HERE / "build_tray.py"))
_pr = TRAY["_pr"]
STACK, require = _pr.STACK, _pr.require
_guest_init = _pr.BASE["guest_init"]
RAM_PATCH_SHA = "eac6d8a2207ca9cb8209df12bec92077eee8aff1f4c738b01368f3005e840aef"
RAM_CLIENT_SHA = "2d8d5895f2fcc41e156685404457e83f671d15d0e5af661b78fc70a3d7a011a5"
RAM_TRANSPORT_SHA = "1bbcbea1deb81e087c3d7921042a1643d21d446d747d26eae4ee6507e471b62d"


def source_pins():
    return {
        "alioth_ipcr.c": RAM_CLIENT_SHA,
        "pr-transport.h": RAM_TRANSPORT_SHA,
        "ipcr-wire.h": TRAY["WIRE_SHA"],
        "pr-gates.h": TRAY["IID3"]["PR_SOURCES"]["pr-gates.h"],
    }


def ram_sources(work):
    """Patch only the verified tray client and transport, outside the kernel tree."""
    pins = source_pins()
    for name in pins:
        target = work / name
        require(not target.is_symlink() and (name in _pr.SOURCES or not target.exists()),
                "fresh RAM staging directory required")
        if target.exists():
            _pr.pinned(target, _pr.SOURCES[name])
    path = HERE / "ram-transport.patch"
    require(not path.is_symlink() and path.is_file(), "missing or indirect RAM patch")
    delta = path.read_bytes()
    require(_pr.digest(delta) == RAM_PATCH_SHA, "changed RAM patch")
    names = [b"alioth_ipcr.c", b"pr-transport.h"]
    for header, prefix in ((b"--- ", b"a/"), (b"+++ ", b"b/")):
        paths = [line[4:].split(b"\t", 1)[0] for line in delta.splitlines() if line.startswith(header)]
        require(sorted(paths) == [prefix + name for name in names], "unexpected RAM patch targets")
    with tempfile.TemporaryDirectory(dir=work, prefix="ram-client-") as tmp:
        stage = Path(tmp)
        TRAY["tray_sources"](stage)
        subprocess.run(["patch", "--batch", "--forward", "--silent", "--fuzz=0", "-p1"],
                       cwd=stage, check=True, input=delta, timeout=10)
        require({f.name for f in stage.iterdir()} == set(pins), "unexpected RAM stage contents")
        for name, sha in pins.items():
            _pr.pinned(stage / name, sha)
        for name in pins:
            (stage / name).replace(work / name)


def ram_guest_init(ext, *, source):
    """Keep all PR guest checks and verify the summary attribute at each idle check."""
    text = source.read_text()
    anchor = "    CHECK(!close(config));"
    require(text.count(anchor) == 1, "unexpected PR guest source")
    extra = """
    CHECK(!stat(IPCR "file_stats", &st) && S_ISREG(st.st_mode) &&
          st.st_uid == 0 && (st.st_mode & 07777) == 0400);
"""
    init = ext.parent / "ram-init.c"
    with init.open("x") as f:
        f.write(text.replace(anchor, anchor + extra))
    _guest_init(ext, source=init)


# This private PR builder supplies the boot pin, module ABI validation and
# diskless guests. The old IID3 build wrapper pins the previous transport.
_pr.pr_sources = ram_sources
_pr.BASE["guest_init"] = ram_guest_init
plan = _pr.plan


def package(files, pins, output, *, flow=None):
    """Attach the checked transport profile to the original PR guest results."""
    manifest = json.loads(files["manifest.json"])
    require(manifest["format"] == "alioth-x55-radio-pr-v1" and
            manifest["file_service"] == {"service": 4096, "instance": 3, "read_only": True} and
            all(manifest["sources_sha256"].get(name) == sha for name, sha in pins.items()) and
            b"file_stats\0" in files["alioth_ipcr.ko"], "unexpected RAM service profile")
    manifest["format"] = output.name
    manifest["presence_check"] = {
        "consecutive_samples": 2, "physical_absent": 2, "logical_slots": 2,
        "logical_states": ["absent", "error_no_atr"], "applications": 0,
    }
    manifest["file_service"] = {
        "service": 4096, "wire_instance": 3, "modem_pr_read_only": True,
        "ram_read_write": ["/readwrite/mcfg.tmp", "/readwrite/server_check.txt"],
        "max_bytes_per_object": 131072, "locked_memory": True, "persistent": False,
    }
    if flow is not None:
        manifest["flow_control"] = flow
    files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    del files["SHA256SUMS"]
    files["SHA256SUMS"] = STACK["sums"](files)
    return files


def build(kernel):
    return package(_pr.build(kernel), source_pins(), OUTPUT)


def run_pair(builder, output, description):
    cli = argparse.ArgumentParser(description=description, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = cli.parse_args()
    a, b = (builder(kernel) for kernel in STACK["KERNELS"])
    require(a == b, "independent RAM builds differ")
    if not args.test:
        STACK["publish"](output, a, args.check)
    print("PASS two matching RAM builds, isolated IPCR and four diskless guests")
    print(a["SHA256SUMS"].decode(), end="")


def main():
    run_pair(build, OUTPUT, __doc__)


if __name__ == "__main__":
    main()
