#!/usr/bin/env python3
"""Build the K40 isolated IPCR client with the optional read-only AP service."""
import argparse
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = runpy.run_path(str(HERE / "build.py"))
STACK = BASE["STACK"]
require, digest, pinned = BASE["require"], BASE["digest"], BASE["pinned"]
OUTPUT = ROOT / "out/alioth-x55-radio-pr-v1"
SOURCES = {"alioth_ipcr.c": "66fa2eb51871aa37741088873e077ee0c3612ef7e380fbff67227e144e3e90c9",
           "ipcr-wire.h": "e0be848c4108169713697711f175c6115c261e9cbfa9bbef2b3f6d83b0050042"}


def pr_sources(work):
    for name, sha in SOURCES.items():
        shutil.copyfile(pinned(HERE / name, sha), work / name)
    for name in ("pr-gates.h", "pr-transport.h"):
        shutil.copyfile(HERE / name, work / name)
    for name in ("pr-wire.patch", "pr-client.patch"):
        subprocess.run(["patch", "--batch", "--forward", "--silent", "--fuzz=0", "-p1"],
                       cwd=work, check=True, input=(HERE / name).read_bytes(), timeout=10)


def plan(work, kernel):
    sources = BASE["plan"](work, kernel)
    ext = work / "ext"
    require(all(sources[k] == v for k, v in SOURCES.items()), "control source changed")
    pr_sources(ext)
    return {name: digest((ext / name).read_bytes()) for name in (*sources, "pr-gates.h", "pr-transport.h")}


def build(kernel):
    pinned(BASE["BOOT"], BASE["BOOT_SHA"])
    with tempfile.TemporaryDirectory(dir=STACK["BUILD"], prefix="alioth-pr-") as temp:
        work = Path(temp)
        sources = plan(work, kernel)
        STACK["compile_modules"](work, kernel)
        files = BASE["validate"](work)
        require(digest(files["alioth_x55_pci.ko"]) ==
                "92eb4e56a0f0ab71af0ddfeeb888ad55334a77d414fa2520d9c9ed1b70704ee7"
                and b"configuration\0" in files["alioth_ipcr.ko"], "control profile mismatch")
        # Verify the new attribute in the same four diskless guests.
        src = (HERE / "init.c").read_text()
        check = "    absent(\"/sys/module/qrtr\");"
        require(src.count(check) == 1, "guest insertion point")
        extra = """
    const char *cfg = "/sys/bus/mhi/drivers/alioth_ipcr/configuration";
    CHECK(!stat(cfg, &st) && S_ISREG(st.st_mode) && (st.st_mode & 0777) == 0600);
    int config = open(cfg, O_RDONLY | O_CLOEXEC);
    CHECK(config >= 0);
    CHECK(read(config, buf, sizeof(buf)) < 0 && errno == EAGAIN);
    CHECK(!close(config));
"""
        (work / "init.c").write_text(src.replace(check, extra + check))
        BASE["guest_init"](work / "ext", source=work / "init.c")
        guests = {mode: BASE["exercise"](work, kernel, files, stock)
                  for mode, stock in (("daily", True), ("rebuilt", False))}
        manifest = {
            "format": "alioth-x55-radio-pr-v1", "kernel": "7.2.0", "boot_sha256": BASE["BOOT_SHA"],
            "channels": {"SAHARA": [2, 3], "SAHARA_EFS": [10, 11], "X55_IPCR": [20, 21]},
            "firmware_included": False, "default_enabled": False, "network_channels": [],
            "system_qrtr": False, "file_service": {"service": 4096, "instance": 3, "read_only": True},
            "sources_sha256": sources, "modules_sha256": {k: digest(v) for k, v in files.items()},
            "guests_sha256": guests,
        }
        files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        files["SHA256SUMS"] = STACK["sums"](files)
        return files


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = cli.parse_args()
    a, b = (build(k) for k in STACK["KERNELS"])
    require(a == b, "independent builds differ")
    if not args.test:
        STACK["publish"](OUTPUT, a, args.check)
    print("PASS two matching builds, isolated IPCR and four diskless guests")
    print(a["SHA256SUMS"].decode(), end="")


if __name__ == "__main__":
    main()
