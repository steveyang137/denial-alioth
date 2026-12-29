#!/usr/bin/env python3
"""Create a reproducible, firmware-free service and verify the matching module set."""
import argparse
import hashlib
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
BUNDLE = runpy.run_path(str(HERE / "bundle.py"))
ROOT = BUNDLE["ROOT"]
ART = runpy.run_path(str(ROOT / "scripts/alioth_artifacts.py"))
OUTPUT = ROOT / "out/alioth-x55-service-v1"
UNIT = "alioth-x55-live.service"


def sources():
    service = BUNDLE["library"]()
    namespace = {}
    exec(compile(service, "daily-service", "exec"), namespace)
    ART["require"](namespace["LIVE_MODULES"] == {name: hashlib.sha256(data).hexdigest()
                   for name, data in BUNDLE["pinned_modules"]().items()}, "inconsistent module digests")
    body = (service + '\nif __name__ == "__main__":\n    sys.exit(live_entry())\n').encode()
    compile(body, "service.py", "exec")
    files = {"service.py": body, UNIT: (HERE / UNIT).read_bytes()}
    files["SHA256SUMS"] = ART["sums"](files)
    return files


def deployment():
    files = sources()
    ART["publish"](OUTPUT, files, True)
    return {**BUNDLE["pinned_modules"](), "service.py": files["service.py"], UNIT: files[UNIT]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    first, second = sources(), sources()
    ART["require"](first == second, "daily packs differ")
    ART["publish"](OUTPUT, first, args.check)
    print(first["SHA256SUMS"].decode(), end="")
