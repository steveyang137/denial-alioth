"""Reuse all X55v1 Flutter cases, and exercise the installed live Dart part."""
import argparse
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
SIGNAL = runpy.run_path(str(HERE.parents[1] / "desktop-signal-v0712/test/fixture.py"))


def augment(work, shade):
    for name in ("x55_status.dart", "x55_live.dart"):
        shutil.copyfile(shade / name, work / "lib" / name)
    for case in sorted(HERE.glob("*_test.dart")):
        shutil.copyfile(case, work / "test" / case.name)


def fixture(work, source):
    """Use an already patched private tree (signal/apply, then live/apply)."""
    SIGNAL["fixture"](work, source)
    augment(Path(work), Path(source) / SIGNAL["SHADE"])


def standalone(denial, dest):
    """Generate just a test package from the original pinned Denial source."""
    SIGNAL["standalone"](denial, dest)
    with tempfile.TemporaryDirectory() as tmp:
        shade = Path(tmp) / SIGNAL["SHADE"]
        shade.mkdir(parents=True)
        shutil.copyfile(dest / "lib/x55_status.dart", shade / "x55_status.dart")
        subprocess.run(["bash", HERE.parent / "apply.sh"], cwd=tmp, check=True,
                       stdin=subprocess.DEVNULL)
        augment(dest, shade)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("denial", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    standalone(args.denial, args.dest)
