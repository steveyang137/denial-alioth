#!/usr/bin/env python3
"""Verify the single pinned offline reference without extracting or listing files."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import sys

HERE = Path(__file__).resolve().parent
STOCK = runpy.run_path(str(HERE.parent / "firmware/reference.py"))["STOCK"]
PR = runpy.run_path(str(HERE / "pr_files.py"))
require = PR["require"]


def reference():
    path, length = STOCK["IMAGE"], STOCK["LENGTH"]
    st = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISREG(st.st_mode) and
            st.st_size == length and st.st_nlink == 1)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        require(os.path.samestat(st, os.fstat(fd)) and
                hashlib.file_digest(source, "sha256").hexdigest() == STOCK["SHA"])
        # Only this verified short factory image can omit free tail clusters.
        reader = PR["Fat16"](source, length)
        require(reader.trimmed)
        files = PR["_pr_verify"](reader, PR["_pr_layout"](reader))
        require(os.fstat(fd).st_ctime_ns == st.st_ctime_ns)
        return {"file_count": len(files), "total_bytes": sum(v[0] for v in files.values()),
                "set_sha256": PR["PR_SET_SHA256"]}


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("Only the fixed offline reference is supported. No arguments accepted.")
    try:
        print(json.dumps(reference(), sort_keys=True))
    except (OSError, ValueError):
        sys.exit("The fixed FAT16 reference or its modem_pr tree did not match.")
