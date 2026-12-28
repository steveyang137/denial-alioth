#!/usr/bin/env python3
"""Compare the public X55 file set from the recorded run with the fixed offline reference."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STOCK = runpy.run_path(str(ROOT / "scripts/check-alioth-stock-modem.py"))
OEM = runpy.run_path(str(HERE / "oem.py"))
require = OEM["require"]


def reference():
    # Only this fixed, digest-pinned regular file may use the trimmed FAT
    # geometry. The K40 reader requires the full active partition.
    path, size = STOCK["IMAGE"], STOCK["LENGTH"]
    st = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(st.st_mode) and
            st.st_size == size and st.st_nlink == 1)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        require(os.path.samestat(st, os.fstat(fd)))
        require(hashlib.file_digest(stream, "sha256").hexdigest() == STOCK["SHA"])
        reader = OEM["Fat16"](stream, size)
        image = reader.directory(reader.root, "image")
        modem = reader.directory(image, "sdx55m")
        plan = {}
        for name, directory, first, length in OEM["names"](modem):
            target = "xbl_config.elf" if name == "xbl_cfg.elf" else name
            if target not in OEM["X55"]:
                continue
            require(target not in plan and not directory and length > 0)
            positions = list(reader.chain(first))
            require(len(positions) == (length + reader.unit - 1) // reader.unit)
            plan[target] = (name, length, positions)
        require(plan.keys() == OEM["X55"].keys())
        result = OEM["_oem_inventory"](reader, plan)
        require(os.fstat(fd).st_ctime_ns == st.st_ctime_ns)
        return result


def compare(inventory, record):
    require(inventory["total_bytes"] == record["oem_bytes"])
    require(sorted(row["id"] for row in inventory["files"].values()) == record["oem_ids"])
    require(hashlib.sha256(OEM["_oem_json"](inventory["files"])).hexdigest() ==
            inventory["set_sha256"] == record["oem_set_sha256"])
    return {"matching_public_files": len(inventory["files"]), "total_bytes": inventory["total_bytes"],
            "offline_only": True, "signature_checked_by_this_tool": False}


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("This check takes no arguments. Only the pinned offline sample is supported.")
    evidence = json.loads((ROOT / "tests/fixtures/k40-x55-start.json").read_text())
    print(json.dumps(compare(reference(), evidence), sort_keys=True))
