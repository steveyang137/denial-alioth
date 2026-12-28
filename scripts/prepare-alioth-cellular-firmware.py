#!/usr/bin/env python3
"""Stage allowlisted OEM files from a local, already extracted alioth modem image.

Input is a directory plus a trusted sha256sum manifest, never a partition,
device, archive or NV backup. No connectivity. No installation.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
OEM = {"apps.mbn", "qdsp6sw.mbn", "sbl1.mbn", "aop.mbn", "tz.mbn", "acdb.mbn",
       "hyp.mbn", "multi_image_qti.mbn", "multi_image.mbn", "xbl_config.elf",
       "apdp.mbn", "devcfg.mbn", "sec.elf"}
CORE = {"sbl1.mbn", "apps.mbn", "qdsp6sw.mbn"}
MAX_TOTAL = 1024 * 1024 * 1024
MAX_ENTRIES = 16384
MODEM_PR = Path("usr/lib/firmware/qcom/sm8250/xiaomi/alioth/modem_pr")
DIRECTORY = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW


def destination(name):
    parts = name.split("/")
    if len(parts) > 32 or any(not re.fullmatch(r"[a-zA-Z0-9_][-a-zA-Z0-9_ .+@()]{0,199}", p)
                              for p in parts):
        raise ValueError("unsafe component")
    # Alioth factory FAT uses xbl_cfg.elf for Sahara ID 38. Keep guard4's
    # request name and verify the manifest against the original source path.
    if name == "image/sdx55m/xbl_cfg.elf":
        parts[-1] = "xbl_config.elf"
    if parts[:2] == ["image", "sdx55m"] and len(parts) == 3 and parts[-1] in OEM:
        return Path("usr/lib/firmware/qcom/sdx55m", parts[-1])
    if parts[:2] == ["image", "modem_pr"] and len(parts) >= 3:
        if any(re.match(r"(?:efs[123]|mdmddr|mdm[0-9]*m9kefs|modemst|fsg|persist|nvram)", p, re.I)
               for p in parts[2:]):
            raise ValueError("private data")
        return MODEM_PR.joinpath(*parts[2:])
    raise ValueError("unlisted file")


def parse_manifest(text):
    entries, seen, images = [], set(), set()
    for line in text.splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  (.+)", line)
        if not match or len(entries) >= MAX_ENTRIES:
            raise ValueError("invalid manifest")
        digest, name = match.groups()
        dest = destination(name)
        if str(dest).casefold() in seen:
            raise ValueError("duplicate entry")
        seen.add(str(dest).casefold())
        if name.startswith("image/sdx55m/"):
            images.add(dest.name)
        entries.append((name, digest, dest))
    if not CORE <= images or len(entries) == len(images):
        raise ValueError("incomplete image")
    return entries, images


def open_regular(parent, name):
    fd = os.dup(parent)
    try:
        parts = name.split("/")
        for part in parts[:-1]:
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("not an independent regular file")
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        if not os.path.samestat(info, os.fstat(file_fd)):
            os.close(file_fd)
            raise ValueError("source changed")
        return os.fdopen(file_fd, "rb")
    finally:
        os.close(fd)


def prepare(source, manifest, output):
    if output.exists() or output.is_symlink():
        raise ValueError("output exists")
    parent = os.open(manifest.parent, DIRECTORY)
    try:
        with open_regular(parent, manifest.name) as file:
            if os.fstat(file.fileno()).st_size > 16 * 1024 * 1024:
                raise ValueError("oversize manifest")
            entries, images = parse_manifest(file.read().decode("ascii"))
    finally:
        os.close(parent)
    root = os.open(source, DIRECTORY)
    try:
        remaining = MAX_TOTAL
        with TemporaryDirectory(dir=output.parent) as temp:
            tree = Path(temp) / "candidate"
            tree.mkdir(mode=0o700)
            for name, expected, dest in entries:
                path = tree / dest
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                sha = hashlib.sha256()
                with open_regular(root, name) as src, path.open("xb") as dst:
                    size = os.fstat(src.fileno()).st_size
                    if not 0 < size <= remaining:
                        raise ValueError("invalid size")
                    count = 0
                    while data := src.read(65536):
                        count += len(data)
                        if count > size:
                            raise ValueError("source changed")
                        dst.write(data)
                        sha.update(data)
                    if count != size or sha.hexdigest() != expected:
                        raise ValueError("mismatch")
                    os.fchmod(dst.fileno(), 0o600)
                    remaining -= count
            tree.rename(output)
    finally:
        os.close(root)
    return {"oem_images": len(images), "missing_oem_images": sorted(OEM - images),
            "modem_pr_files": len(entries) - len(images), "private_data_included": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,40}", args.label):
        parser.error("invalid label")
    os.umask(0o077)
    base = ROOT / "build"
    base.mkdir(exist_ok=True)
    try:
        report = prepare(args.source, args.manifest, base / ("alioth-cellular-firmware-" + args.label))
    except (ValueError, OSError):
        parser.exit(1, "Rejected source, manifest, integrity check or output path.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
