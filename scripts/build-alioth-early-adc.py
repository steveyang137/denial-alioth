"""Shared initramfs reader used in the module alias tests."""
import stat
from alioth_boot import align, require


def parse_member(data, start=0):
    """Read newc in memory, preserving member boundaries and never extracting a path."""
    entries = {}
    pos = start
    while True:
        require(pos % 4 == 0 and data[pos:pos + 6] == b"070701", "missing aligned newc")
        fields = data[pos + 6:pos + 110]
        require(len(fields) == 104 and all(x in b"0123456789abcdefABCDEF" for x in fields),
                "bad newc header")
        _, mode, uid, gid, nlink, _, length, _, _, _, _, n, check = (
            int(fields[i:i + 8], 16) for i in range(0, 104, 8))
        pos += 110
        raw = data[pos:pos + n]
        require(1 < n <= 4096 and len(raw) == n and raw.endswith(b"\0") and
                b"\0" not in raw[:-1] and not (uid or gid or check), "unexpected cpio metadata")
        name = raw[:-1].decode("ascii").removesuffix("/")
        require(name not in entries and not {"", ".", ".."}.intersection(name.split("/")),
                "duplicate or unsafe cpio path")
        body = align(pos + n, 4)
        end = align(body + length, 4)
        require(end <= len(data) and not any(data[pos + n:body]) and
                not any(data[body + length:end]), "truncated or misaligned member")
        if name == "TRAILER!!!":
            require(length == 0, "unexpected trailer data")
            return entries, end
        require(nlink <= 1 or not stat.S_ISREG(mode), "hardlink in initramfs")
        entries[name] = (mode, data[body:body + length])
        pos = end
