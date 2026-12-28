"""Inspect or stage the thirteen X55M OEM images on an already checked Alioth.

The caller owns the read-only modem_b descriptor and an unpublished, private
RAM directory. A matching digest identifies the same bytes across boots.
Manufacturer signature checks belong to the normal device boot chain.
"""
from contextlib import contextmanager, suppress
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat


# The single-file on-device build embeds this exact FAT reader above us.
if "Fat16" not in globals():
    import runpy
    _fat = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/alioth_fat16.py"))
    Fat16, names, X55, require = (_fat[key] for key in ("Fat16", "names", "X55", "require"))

_OEM_LIMIT = 256 * 1024 * 1024


def _oem_layout(source, length):
    fd = source.fileno()
    info = os.fstat(fd)
    require(source.readable() and not source.writable() and source.seekable() and
            fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY)
    require(stat.S_ISBLK(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_size == length))
    reader = Fat16(source, length)
    require(not reader.trimmed)
    image = reader.directory(reader.root, "image")
    modem = reader.directory(image, "sdx55m")
    ignored = {first for raw, key in ((reader.root, "image"), (image, "sdx55m"))
               for name, _, first, _ in names(raw) if name != key}
    plan = {}
    remaining = _OEM_LIMIT
    for name, directory, first, size in names(modem):
        target = "xbl_config.elf" if name == "xbl_cfg.elf" else name
        if target not in X55:
            ignored.add(first)
            continue
        require(not directory and target not in plan and 0 < size <= remaining)
        offsets = list(reader.chain(first))
        require(len(offsets) == (size + reader.unit - 1) // reader.unit)
        remaining -= size
        plan[target] = (name, size, offsets)
    # Validate the whole set before reading payload. Check incoming links in
    # the cached FAT without entering any other directory or opening its files.
    require(plan.keys() == X55.keys() and reader.used.isdisjoint(ignored))
    require(all(link not in reader.used or index in reader.used
                for index, link in enumerate(reader.fat)))
    return reader, plan


def _oem_stream(reader, size, offsets, out=None):
    digest = hashlib.sha256()
    for offset in offsets:
        chunk = reader.read(offset, min(reader.unit, size))
        digest.update(chunk)
        if out is not None:
            require(out.write(chunk) == len(chunk))
        size -= len(chunk)
    require(size == 0)
    return digest.hexdigest()


def _oem_json(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _oem_inventory(reader, plan):
    files = {target: {"source": source, "id": X55[target], "size": size,
                      "sha256": _oem_stream(reader, size, offsets)}
             for target, (source, size, offsets) in plan.items()}
    return {"files": files, "total_bytes": sum(item["size"] for item in files.values()),
            "set_sha256": hashlib.sha256(_oem_json(files)).hexdigest()}


def inspect_oem(source, length):
    """Return JSON-safe file metadata and a digest of the canonical file map."""
    return _oem_inventory(*_oem_layout(source, length))


@contextmanager
def _oem_directory(destination):
    path = Path(destination)
    require(path.is_absolute() and ".." not in path.parts)
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700 and not os.listdir(fd))
        yield fd
    finally:
        os.close(fd)


def stage_oem(source, length, expected, destination):
    """Recheck a prior inspect_oem result, copy, then verify the full directory."""
    with _oem_directory(destination) as parent:
        reader, plan = _oem_layout(source, length)
        current = _oem_inventory(reader, plan)
        require(_oem_json(current) == _oem_json(expected))
        created = {}
        try:
            for name, (_, size, offsets) in plan.items():
                fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY,
                             0o400, dir_fd=parent)
                with os.fdopen(fd, "wb") as out:
                    created[name] = os.fstat(fd)
                    require(_oem_stream(reader, size, offsets, out) == current["files"][name]["sha256"])
            require(set(os.listdir(parent)) == plan.keys())
            for name, item in current["files"].items():
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                with os.fdopen(fd, "rb") as staged:
                    info = os.fstat(fd)
                    require(os.path.samestat(info, created[name]) and stat.S_ISREG(info.st_mode) and
                            stat.S_IMODE(info.st_mode) == 0o400 and info.st_nlink == 1 and
                            info.st_uid == os.geteuid() and info.st_size == item["size"])
                    require(hashlib.file_digest(staged, "sha256").hexdigest() == item["sha256"])
        except BaseException:
            for name, original in created.items():
                with suppress(FileNotFoundError):
                    if os.path.samestat(original, os.stat(name, dir_fd=parent, follow_symlinks=False)):
                        os.unlink(name, dir_fd=parent)
            raise
        return current
