"""Build a Flutter test package from a local, unmodified Denial 0.7.12 tree."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
SHADE = Path("plugins/denial_desktop/lib/src/widgets/shade")
SDK = Path("packages/denial_flutter_sdk/lib/src")
INPUTS = {
    SHADE / "status_glyphs.dart": "931e0a6819f1b529e13352a4b957fe3dc710b4d3c75dbde6f0d3cf9e8dd6e1e8",
    SHADE / "shade_live_scope.dart": "f4ad2946b6f61b5d5d05c302f39468dba4f026080c1df7f302936cadaf559a45",
    SDK / "services/mobile_network_snapshot.dart": "5f4edc6c158b2546e1c9ffdf9568131c404b1b54d012c26c544c612d90fc43e3",
    SDK / "widgets/fade_snapshot.dart": "b459e36b97ee130d952bea98843d4800aa0dc4e716f2fdca0338251c39ef95d6",
}


def fixture(work, source):
    work, source = Path(work), Path(source)
    shade = source / SHADE
    sdk = source / SDK
    lib, test = work / "lib", work / "test"
    lib.mkdir(exist_ok=True)
    test.mkdir(exist_ok=True)
    shutil.copyfile(HERE / "pubspec.yaml", work / "pubspec.yaml")
    for dart in (shade / "x55_status.dart", shade / "shade_live_scope.dart",
                 sdk / "services/mobile_network_snapshot.dart", sdk / "widgets/fade_snapshot.dart"):
        shutil.copyfile(dart, lib / dart.name)

    # Keep both real rows, the signal and Wi-Fi painters, the label and the
    # provider wiring. Stub only unrelated shell dependencies and batteries.
    glyphs = (shade / "status_glyphs.dart").read_text()
    start = glyphs.index("/// The status row's one set of sizes")
    end = glyphs.index("// Battery ---", start)
    rows = glyphs.index("// Rows ---", end)
    if "x55StatusProvider" not in glyphs[rows:] or "sample.painted();" not in glyphs[start:end]:
        raise ValueError("expected the patched Denial cellular marks")
    # Skip the battery outline and bolt, unused by either signal painter.
    outline = glyphs.index("/// The battery's outline", start)
    label = glyphs.index("/// Capital height", outline)
    bolt = glyphs.index("/// Expands a simple counter-clockwise polygon", label)
    signal = glyphs.index("// Cellular signal ---", bolt)
    template = (HERE / "shell.template").read_text()
    (lib / "glyphs.dart").write_text(template + "\n" + glyphs[start:outline] +
                                     glyphs[label:bolt] + glyphs[signal:end] + glyphs[rows:])
    for case in sorted(HERE.glob("*_test.dart")):
        shutil.copyfile(case, test / case.name)


def standalone(denial, dest):
    # Apply only the cellular patch to private copies. The checkout stays clean.
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)
        for name, digest in INPUTS.items():
            data = (denial / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"expected unmodified Denial 0.7.12 input {name}")
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_bytes(data)
        subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i",
                        HERE.parent / "0010-x55-status.patch"], cwd=source, check=True,
                       stdin=subprocess.DEVNULL)
        shutil.copyfile(HERE.parent / "x55_status.dart", source / SHADE / "x55_status.dart")
        dest.mkdir(parents=True, exist_ok=False)
        fixture(dest, source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("denial", type=Path, help="Denial source at 3ad35d8718a6000a3343ff802e4b6fbf1976f07c")
    parser.add_argument("dest", type=Path, help="new test project directory")
    args = parser.parse_args()
    standalone(args.denial, args.dest)
