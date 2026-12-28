#!/usr/bin/env python3
"""Verify the pinned tree and replay its read-only service entirely in memory."""
from contextlib import closing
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
SERVICE = runpy.run_path(str(HERE / "pr_service.py"), init_globals={"pr_read": PR["pr_read"]})


def replay_service(reader, files):
    """A synthetic peer sees only the verified index, never a host pathname."""
    def exchange(request):
        return service.handle(1, request, 0)

    def number(value):
        return str(value).encode("ascii")

    with closing(SERVICE["PrService"](reader, files)) as service:
        completed = packets = total = 0
        for key, (size, _, expected) in files.items():
            rrq = b"\0\1/readonly/firmware/image/modem_pr/" + key.encode("ascii") + b"\0octet\0"
            require(exchange(rrq + b"tsize\0" + b"0\0") == [b"\0\6tsize\0" + number(size) + b"\0"])
            require(exchange(b"\x00\x05\x00\x09\x00") == [b""])
            digest = hashlib.sha256()
            # Include both nonzero seeks and reads ending exactly at a block
            # boundary. A zero-byte file still needs one terminating DATA.
            split = min(7680, size // 2)
            ranges = ((0, split), (split, size - split)) if split else ((0, size),)
            for offset, length in ranges:
                options = b"\0".join((b"blksize", b"7680", b"wsize", b"4", b"seek", number(offset), b""))
                if length:
                    options += b"rsize\0" + number(length) + b"\0"
                require(exchange(rrq + options) == [b"\0\6" + options])
                last = length // 7680 + 1
                ack = 0
                while ack < last:
                    batch = exchange(b"\0\4" + ack.to_bytes(2, "big"))
                    require(len(batch) == min(4, last - ack))
                    for block in batch:
                        n = min(7680, length - ack * 7680)
                        ack += 1
                        require(block[:4] == b"\0\3" + ack.to_bytes(2, "big") and len(block) == n + 4)
                        digest.update(block[4:])
                        total += n
                        packets += 1
                require(exchange(b"\0\4" + last.to_bytes(2, "big")) == [b""])
                completed += 1
            require(digest.hexdigest() == expected)
        counts = service.summary()
        require(counts["rrq"] == counts["pr_opened"] == len(files) + completed and
                counts["stat_done"] == len(files) and counts["completed"] == completed and
                counts["data_packets"] == packets and counts["data_bytes"] == total and
                not any(counts[k] for k in ("active", "missing", "invalid", "denied", "expired",
                                            "cancelled", "replayed")))
        return counts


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
        require(replay_service(reader, files)["data_bytes"] == PR["PR_BYTES"])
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
