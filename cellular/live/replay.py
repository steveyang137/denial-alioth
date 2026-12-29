#!/usr/bin/env python3
"""Exercise service lifecycle in the ARM64 rootfs Python without a handset."""
import runpy
from pathlib import Path
import shutil
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / "build"
PANEL = runpy.run_path(str(ROOT / "scripts/build-alioth-panel120.py"))


def replay():
    pinned = PANEL["pinned"]
    pinned(BUILD / "host-root/usr/bin/qemu-aarch64",
           "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
    sysroot = BUILD / "sysroot/usr"
    pinned(sysroot / "bin/python3.14", "c6bc1ef497b896b7575c546b13f9bafe52e2066f184fdd3fec6af4b5b6349947")
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="alioth-live-arm-userspace-") as temp:
        work = Path(temp)
        src = [ROOT / "scripts/alioth_fat16.py", ROOT / "tests/fixtures/k40-x55-live.json", *HERE.glob("*.py"),
               *(HERE.parent / "firmware").glob("*.py"), *(HERE.parent / "radio").glob("*.py"),
               *(ROOT / "tests").glob("test_alioth_cellular_radio*probe.py"),
               *(ROOT / "tests").glob("test_alioth_cellular_live_*.py")]
        for p in src:
            dest = work / p.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dest)
        PANEL["sandbox"](work, "--ro-bind", sysroot, "/arm/usr", "--symlink", "usr/lib", "/arm/lib",
                         "--chdir", "/stage", "/usr/bin/qemu-aarch64", "-L", "/arm",
                         "/arm/usr/bin/python3.14", "-IB", "-Werror",
                         "tests/test_alioth_cellular_live_runtime.py", "-v")


if __name__ == "__main__":
    replay()
