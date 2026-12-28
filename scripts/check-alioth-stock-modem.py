#!/usr/bin/env python3
"""Read only the pinned public Global modem reference. No extraction, mount or device."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
FW = runpy.run_path(str(ROOT / "scripts/prepare-alioth-cellular-firmware.py"))
IMAGE = ROOT / "build/alioth-reference/modem-stock-reference.img"
LENGTH = 287076352
SHA = "e3ccd370eaa14e5175f1b17dbbdc2b83414d243547b0005252767febddb6eafa"


FAT = runpy.run_path(str(ROOT / "scripts/alioth_fat16.py"))
require = FAT["require"]


def inspect(source, length):
    table = (ROOT / "cellular/kernel/alioth_sahara.c").read_text()
    ids = {name: int(n) for n, name in re.findall(r'\[(\d+)\]\s*=\s*"qcom/sdx55m/([^"]+)"', table)
           if name in FW["OEM"]}
    require(ids == FAT["X55"] and ids.keys() == FW["OEM"] and ids.get("xbl_config.elf") == 38 and
            len(set(ids.values())) == len(ids) and FW["CORE"] == {n for n in ids if ids[n] in (6, 8, 21)})
    require(FW["destination"]("image/sdx55m/xbl_cfg.elf").name == "xbl_config.elf")
    return FAT["inspect_layout"](source, length)


def check():
    require(IMAGE.resolve() == IMAGE)
    initial = IMAGE.lstat()
    require(stat.S_ISREG(initial.st_mode) and initial.st_nlink == 1 and initial.st_size == LENGTH)
    fd = os.open(IMAGE, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        require(os.path.samestat(initial, os.fstat(fd)) and hashlib.file_digest(source, "sha256").hexdigest() == SHA)
        report = inspect(source, LENGTH)
        require(os.fstat(fd).st_ctime_ns == initial.st_ctime_ns)
        return dict(report, reference="alioth_global OS1.0.2.0.TKHMIXM", reference_digest_match=True)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("No arguments accepted. Only the pinned offline reference is supported.")
    try:
        print(json.dumps(check(), sort_keys=True))
    except (OSError, ValueError, struct.error):
        sys.exit("Missing or unverified factory reference. No extraction.")
