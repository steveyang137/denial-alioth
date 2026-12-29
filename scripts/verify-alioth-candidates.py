#!/usr/bin/env python3
"""Verify previously built alioth artifacts without executing or installing them."""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "metadata/alioth-candidates.sha256"
# Keep mutually exclusive kernel / device-tree variants in separate groups.
GROUPS = {
    "x55-probe": ("alioth-x55-probe-v1",),
    "x55-stack": ("alioth-x55-stack-v1",),
    "x55-boot": ("alioth-x55-boot-v1",),
    "x55-start": ("alioth-x55-start-v1",),
    "x55-radio": ("alioth-x55-radio-v1",),
    "x55-radio-pr": ("alioth-x55-radio-pr-v1",),
    "x55-radio-iid3": ("alioth-x55-radio-iid3-v1",),
    "x55-radio-tray": ("alioth-x55-radio-tray-v1",),
    "x55-radio-ram": ("alioth-x55-radio-ram-v1",),
    "x55-radio-flow": ("alioth-x55-radio-flow-v1",),
    "x55-radio-power": ("alioth-x55-radio-power-v1",),
    "x55-live": ("alioth-x55-live-v1",),
    "x55-service": ("alioth-x55-service-v1",),
}


def parse(text, groups=GROUPS):
    owners = {f"out/{folder}/": group for group, folders in groups.items() for folder in folders}
    missing = set(owners)
    entries = {group: {} for group in groups}
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (out/[a-zA-Z0-9._+,/-]+)", line)
        if not match:
            raise ValueError("malformed checksum entry")
        digest, name = match.groups()
        roots = [key for key in owners if name.startswith(key)]
        if len(roots) != 1 or any(part in ("", ".", "..") for part in name.split("/")):
            raise ValueError(f"unexpected artifact path: {name}")
        folder, = roots
        batch = entries[owners[folder]]
        if name in batch:
            raise ValueError(f"duplicate entry: {name}")
        batch[name] = digest
        missing.discard(folder)
    if missing:
        raise ValueError(f"missing groups in lock: {sorted(missing)}")
    return entries


def verify(root, entries):
    for name, expected in entries.items():
        path = root / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError(f"expected a regular file without symlinks: {name}")
        digest = sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise ValueError(f"checksum mismatch: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="list pinned groups without reading artifacts")
    parser.add_argument("groups", nargs="*", help="only verify the named groups (default: all)")
    args = parser.parse_args()
    for group in args.groups:
        if group not in GROUPS:
            parser.error(f"unknown group {group}, use --list")
    batches = parse(LOCK.read_text(encoding="ascii"))
    failed = False
    for group in dict.fromkeys(args.groups or GROUPS):
        if args.list:
            print(group, *GROUPS[group])
            continue
        try:
            verify(ROOT, batches[group])
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"{group}: {exc}", file=sys.stderr)
            failed = True
        else:
            print(f"{group}: {len(batches[group])} SHA-256 checks passed (offline only)")
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(str(error))
