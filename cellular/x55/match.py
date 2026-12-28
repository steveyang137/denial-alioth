#!/usr/bin/env python3
"""Exercise the published controller's disabled callback in diskless ARM64 virt guests."""
from pathlib import Path
import runpy
import shutil
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STACK = runpy.run_path(str(HERE / "build.py"))


def main():
    locks = runpy.run_path(str(ROOT / "scripts/verify-alioth-candidates.py"))
    entries = locks["parse"](locks["LOCK"].read_text())
    locks["verify"](ROOT, entries["x55-stack"])
    modules = {name + ".ko": (STACK["OUTPUT"] / (name + ".ko")).read_bytes()
               for name in STACK["MODULES"]}
    records = []
    for kernel in STACK["KERNELS"]:
        with tempfile.TemporaryDirectory(prefix="alioth-x55-match-", dir=STACK["BUILD"]) as tmp:
            work = Path(tmp)
            ext = work / "ext"
            ext.mkdir()
            shutil.copyfile(HERE / "test-match.c", ext / "test_match.c")
            (ext / "Kbuild").write_text("obj-m := test_match.o\n")
            STACK["compile_modules"](work, kernel)
            init = STACK["guest_init"](work, match=True)
            records.append(STACK["replay"](work, modules, init, True, match=True))
    STACK["require"](len(records) == 2 and records[0] == records[1], "different test archives")
    print("PASS both kernels, identical guest archives, original controller with default parameters")


if __name__ == "__main__":
    main()
