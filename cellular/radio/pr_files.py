"""Read-only, digest-locked modem_pr for a separately supervised K40 trial.

Append to firmware/bundle.py's trial_library(). Importing this file does not
open a partition. There is no path-based filesystem or transport interface.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import struct
from types import MappingProxyType


if "Fat16" not in globals():
    # Offline tests and the fixed reference checker share the handset parser.
    import runpy
    _pr_oem = runpy.run_path(str(Path(__file__).resolve().parent.parent / "firmware/oem.py"))
    Fat16, names, require, _oem_json = (_pr_oem[k] for k in ("Fat16", "names", "require", "_oem_json"))

PR_COUNT = 338
PR_BYTES = 38698738
PR_SET_SHA256 = "9c4a3dc9a201eb4e0337e660dc10dc52d7653bc0df1d95ea94f9e75f8084b521"
_PR_LAYOUT = "15ebc305346d8782654955f7b4ba44d30d9d21fd6321af5bd5760aee703d92cd"
_PR_VOLUME_BYTES = 469762048
_PR_LIMIT = 4 << 20


def _pr_entries(raw):
    """Reuse the LFN order and checksum checks, also reject 8.3 collisions."""
    parsed = iter(names(raw))
    seen = set()
    long_slots = 0
    for pos in range(0, len(raw), 32):
        item = raw[pos:pos + 32]
        if not item[0]:
            break
        require(item[0] != 0xe5)
        if item[11] == 0x0f:
            long_slots += 1
            # Reject non-ASCII before case normalization, including Unicode
            # letters which lower() could otherwise map to a trusted key.
            units = struct.unpack("<13H", item[1:11] + item[14:26] + item[28:32])
            require(long_slots <= 2 and all(c in (0, 0xffff) or 32 <= c < 127 for c in units))
            continue
        require(item[11] in (0x10, 0x20) and not any(item[20:22]))
        if item[:11] in (b".          ", b"..         "):
            # Never follow dot entries. Some factory subtrees use a root
            # marker for '..' even below image/.
            require(not long_slots and item[11] == 0x10 and not any(item[28:32])
                    and pos == (0 if item[1] == 32 else 32))
            continue
        long_slots = 0
        row = next(parsed, None)
        require(row is not None)
        name, directory, first, size = row
        require((first, size) == struct.unpack_from("<HI", item, 26) and
                directory == (item[11] == 0x10) and (not directory or not size))
        stem, ext = item[:8].rstrip(b" "), item[8:11].rstrip(b" ")
        require(re.fullmatch(rb"[A-Za-z0-9_~-]+", stem) and re.fullmatch(rb"[A-Za-z0-9_~-]*", ext))
        short = (stem + (b"." + ext if ext else b"")).decode("ascii").lower()
        require(name not in seen and short not in seen)
        seen.update((name, short))
        yield row
    require(not long_slots and next(parsed, None) is None)


def _pr_layout(reader):
    """Validate the directory tree and FAT links before reading file bytes."""
    require(reader.unit <= 16384)
    ignored = set()
    raw = reader.root
    for target in ("image", "modem_pr"):
        ignored.update(first for n, _, first, _ in _pr_entries(raw) if n != target)
        raw = reader.directory(raw, target)
        require(reader.used.isdisjoint(ignored))
    waiting = [("", raw)]
    dirs = 1
    total = 0
    plan = {}
    while waiting:
        parent, raw = waiting.pop()
        require(len(raw) == reader.unit)
        entries = list(_pr_entries(raw))
        require(entries)
        for name, directory, first, size in entries:
            key = parent + name
            require(len(key) <= 81 and key.count("/") < 10 and len(name) <= 23 and first not in ignored)
            if directory:
                require(re.fullmatch("[a-z0-9_-]+", name) and dirs < 566)
                dirs += 1
                waiting.append((key + "/", reader.directory(raw, name)))
                continue
            require(key.startswith(("mcfg/configs/", "so/")) and
                    re.fullmatch(r"[a-z0-9_-]+\.(?:mbn|txt|dig)", name))
            total += size
            require(key not in plan and len(plan) < PR_COUNT and size <= _PR_LIMIT and total <= PR_BYTES)
            # A zero-length file may reserve one cluster. Validate ownership
            # but never return its slack bytes, even for a nonzero read count.
            offsets = tuple(reader.chain(first)) if size or first else ()
            needed = (size + reader.unit - 1) // reader.unit
            require(len(offsets) == (needed or int(bool(first))))
            plan[key] = (size, offsets)
    require(reader.used.isdisjoint(ignored) and
            all(link not in reader.used or index in reader.used for index, link in enumerate(reader.fat)))
    sizes = {key: row[0] for key, row in plan.items()}
    require(len(plan) == PR_COUNT and total == PR_BYTES and
            hashlib.sha256(_oem_json(sizes)).hexdigest() == _PR_LAYOUT)
    return MappingProxyType(dict(sorted(plan.items())))


def pr_plan(source, length):
    """Return the reader and sorted metadata. Only full-size read-only media."""
    fd = source.fileno()
    st = os.fstat(fd)
    require(type(length) is int and length == _PR_VOLUME_BYTES and
            source.seekable() and source.readable() and not source.writable() and
            fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY)
    if stat.S_ISBLK(st.st_mode):
        require("partition" in globals())
        _, actual, capacity = partition("modem_b")
        require(os.path.samestat(st, actual) and st.st_rdev == actual.st_rdev and length == capacity and
                struct.unpack("=Q", fcntl.ioctl(fd, 0x80081272, bytes(8)))[0] == length)
    else:
        require(stat.S_ISREG(st.st_mode) and st.st_size == length)
    reader = Fat16(source, length)
    require(not reader.trimmed)
    return reader, _pr_layout(reader)


def _pr_stream(reader, size, offsets, start=0, count=0):
    # Hash and retain the requested slice in one pass. A second read after
    # verification could observe different bytes or a different file offset.
    digest = hashlib.sha256()
    fd = reader.source.fileno()
    done = 0
    parts = []
    for pos in offsets:
        if not size:
            break
        length = min(size - done, reader.unit)
        chunk = os.pread(fd, length, pos)
        require(len(chunk) == length)
        digest.update(chunk)
        begin, end = max(done, start), min(done + length, start + count)
        if end > begin:
            parts.append(chunk[begin - done:end - done])
        done += length
    require(done == size)
    return digest.hexdigest(), parts


def _pr_verify(reader, plan):
    files = {}
    record = {}
    for key, (size, offsets) in plan.items():
        sha, _ = _pr_stream(reader, size, offsets)
        files[key] = (size, offsets, sha)
        record[key] = {"size": size, "sha256": sha}
    require(hashlib.sha256(_oem_json(record)).hexdigest() == PR_SET_SHA256)
    reader._pr_files = MappingProxyType(files)
    return reader._pr_files


@contextmanager
def pr_prepare():
    """Hold exactly the trial handset's verified modem_b descriptor."""
    require("handset" in globals() and MODEM_BYTES == _PR_VOLUME_BYTES)
    handset(trial=True)
    supply()
    with open_source(partition("modem_b")) as source:
        reader, plan = pr_plan(source, MODEM_BYTES)
        files = _pr_verify(reader, plan)
        try:
            supply()
            yield reader, files
        finally:
            del reader._pr_files


def pr_read(reader, files, path, offset, count):
    """Read a bounded slice by verified lowercase relative key, never a host path."""
    require(isinstance(files, MappingProxyType) and files is getattr(reader, "_pr_files", None) and
            not reader.source.closed and type(path) is str and path in files and
            type(offset) is int and type(count) is int and 0 <= count <= _PR_LIMIT)
    size, offsets, expected = files[path]
    require(0 <= offset <= size)
    actual, parts = _pr_stream(reader, size, offsets, offset, count)
    require(actual == expected)
    return b"".join(parts)
