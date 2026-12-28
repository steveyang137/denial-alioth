#!/usr/bin/env python3
"""Build a temporary K40 X55M trial image without loading any device drivers."""
import argparse
import json
from pathlib import Path
import runpy
import struct
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from alioth_artifacts import publish, sums
from alioth_boot import BOOT_BYTES, DTS, PAGE, align, boot_id, properties, require, sha, split_kernel

PROBE = runpy.run_path(str(HERE.parent / "pcie/package.py"))
PCIE = PROBE["vm"]
pinned = PCIE.pinned
BUILD = ROOT / "build"
OUTPUT = ROOT / "out/alioth-x55-boot-v1"
IMAGE = "alioth-7.2.0-x55-boot-v1.img"
PROBE_SHA = "09f776f1636792b3cc5e672919882865bb2372e3160425c2e3c39a5a73360e77"
PROBE_LOCK = "86baed3f94b1bd18b2ab53dbd8c80ae27b3b87549486913936022ce7ca541f94"
DTS_SHA = "9dc847c333ed556980f71fa4ef12c810432524d20bd1780a6d8efc6adb083921"
DTC = {
    "a": "e5c6ced5365ceb832200c49a0ba90f4616b1084e71910b1f64eb5fd81793f7b6",
    "b": "2019951330276c6f60653ccd5a2241341f5933cd7b90fa6c31355a4cf2d33ede",
}
PORT, ENDPOINT = PROBE["PORT"], PROBE["ENDPOINT"]
MARKER = "denial,x55-boot"
MASKS = ("ModemManager.service", "dbus-org.freedesktop.ModemManager1.service")
ARGUMENTS = " ".join(("module_blacklist=mhi_pci_generic", "modprobe.blacklist=mhi_pci_generic",
                      *("systemd.mask=" + unit for unit in MASKS), "firmware_class.path=/run/alioth-x55"))


def validate_dt(blob):
    """Allow exactly two new properties relative to the original wired board."""
    expected = properties(pinned(PROBE["GUARD_DTB"], PROBE["GUARD_SHA"]).read_bytes())
    require(expected["/aliases"]["alioth-modem"] == ENDPOINT.encode() + b"\0"
            and expected[ENDPOINT]["qcom,flashless"] == b"" and "status" not in expected[ENDPOINT]
            and "aspm-no-l0s" not in expected[PORT] and MARKER not in expected["/chosen"],
            "unexpected X55M baseline")
    expected[PORT]["aspm-no-l0s"] = b""
    expected["/chosen"][MARKER] = b"v1\0"
    require(properties(blob) == expected, "unexpected change to X55M trial tree")


def device_tree(label, reference):
    """Prove each source and DTC reproduce the observed probe before appending the trial fragment."""
    kernel = BUILD / f"alioth-kernel-x55-v1-{label}"
    source = pinned(kernel / "src" / DTS, DTS_SHA)
    compiler = pinned(kernel / "obj/scripts/dtc/dtc", DTC[label])
    pinned(BUILD / "host-root/usr/bin/gcc",
           "8aac907d6fbf40394b424b5fa4a2ad1aa291dac7d3a0315c5b415c1f5ace1287")
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="alioth-x55-dt-") as tmp:
        work = Path(tmp)
        (work / "probe.dts").write_bytes(source.read_bytes())
        (work / "trial.dts").write_bytes(source.read_bytes() + b"\n" + (HERE / "trial.dtsi").read_bytes())
        PCIE.PANEL["sandbox"](work, "--ro-bind", kernel / "src", "/src",
                              "--ro-bind", compiler, "/dtc", "--chdir", "/stage",
                              "/usr/bin/bash", "-euc", """
qcom=/src/arch/arm64/boot/dts/qcom
headers=/src/scripts/dtc/include-prefixes
for name in probe trial; do
    gcc -E -nostdinc -I "$headers" -I "$qcom" -undef -D__DTS__ -x assembler-with-cpp \
        "$name.dts" -o "$name.tmp"
    /dtc -@ -b 0 -i "$qcom" -i "$headers" -o "$name.dtb" "$name.tmp" 2>"$name.log" || {
        cat "$name.log" >&2
        exit 1
    }
done
""")
        require((work / "probe.dtb").read_bytes() == reference, "original enumeration DTB did not reproduce")
        old = (work / "probe.log").read_bytes().replace(b"probe.dts", b"trial.dts")
        require(old == (work / "trial.log").read_bytes(), "new device tree diagnostics")
        blob = (work / "trial.dtb").read_bytes()
        validate_dt(blob)
        return blob, old.count(b"Warning (")


def command_line(base):
    original = base.header[64:576].rstrip(b"\0")
    line = original + b" " + ARGUMENTS.encode("ascii")
    require(len(line) < 512 and b"\0" not in original and not any(base.header[608:1632])
            and not any(key in original for key in (b"blacklist", b"systemd.", b"alioth_", b"firmware_class.")),
            "unexpected kernel command line")
    return line.ljust(512, b"\0")


def verify_image(data, base, kernel, dtb):
    require(PAGE < len(data) <= BOOT_BYTES and data[:8] == b"ANDROID!", "invalid image")
    end = PAGE + struct.unpack_from("<I", data, 8)[0]
    payload = data[PAGE:end]
    require(data[12:64] == base.header[12:64] and data[64:576] == command_line(base)
            and data[608:PAGE] == base.header[608:], "unexpected trial header")
    require(data[576:608] == boot_id(payload, base.ramdisk) and not any(data[end:align(end)])
            and data[align(end):] == base.ramdisk.ljust(align(len(base.ramdisk)), b"\0"),
            "initramfs, padding or boot ID changed")
    require(split_kernel(payload) == (kernel, dtb), "kernel or appended DTB changed")
    validate_dt(dtb)


def pack(base, kernel, dtb):
    header = bytearray(base.header)
    payload = kernel + dtb
    struct.pack_into("<I", header, 8, len(payload))
    header[64:576] = command_line(base)
    header[576:608] = boot_id(payload, base.ramdisk)
    data = (bytes(header) + payload.ljust(align(len(payload)), b"\0")
            + base.ramdisk.ljust(align(len(base.ramdisk)), b"\0"))
    verify_image(data, base, kernel, dtb)
    return data


def pair(base):
    kernel, original, inputs, outputs = PROBE["pair"]()
    require(sha(outputs) == PROBE_LOCK, "unexpected probe builds")
    observed = pinned(PROBE["OUTPUT"] / PROBE["IMAGE"], PROBE_SHA)
    PROBE["verify_image"](observed.read_bytes(), base, kernel, original)
    first, second = (device_tree(label, original) for label in DTC)
    require(first == second, "independently compiled trial DTBs differ")
    dtb, warnings = first
    extra = [observed, PROBE["PANEL"], HERE / "trial.dtsi"]
    inputs += sums({str(path.relative_to(ROOT)): path.read_bytes() for path in extra})
    # Only the compiled DTB differs from the probe's pair of kernel build inventories.
    probe_row = sums({PROBE["DT"]: original})
    require(outputs.count(probe_row) == 1, "missing probe DTB")
    outputs = outputs.replace(probe_row, sums({PROBE["DT"]: dtb}))
    return kernel, dtb, inputs, outputs, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="verify the published bundle by rebuilding it")
    args = parser.parse_args()
    checks = runpy.run_path(str(HERE / "checks.py"))
    base = PROBE["panel_base"]()
    kernel, dtb, inputs, outputs, warnings = pair(base)
    image = pack(base, kernel, dtb)
    line = image[64:576].rstrip(b"\0").decode("ascii")
    manifest = {
        "purpose": "X55M temporary manual driver trial", "phone_tested": False,
        "matching_builds": 2, "firmware_included": False, "modem_modules_included": False,
        "base_sha256": PROBE["PANEL_SHA"], "probe_sha256": PROBE_SHA,
        "kernel_sha256": sha(kernel), "dtb_sha256": sha(dtb), "initramfs_sha256": sha(base.ramdisk),
        "inherited_dtc_warnings": warnings, "new_dtc_warnings": 0,
        "board_marker": "/chosen/" + MARKER, "marker_value": "v1",
        "extra_arguments": ARGUMENTS, "image": IMAGE, "bytes": len(image), "sha256": sha(image),
        "arm64_userspace": checks["userspace"](base.header[64:576].rstrip(b"\0").decode(), line, MASKS),
        "virtual_xhci": checks["guests"](kernel, ARGUMENTS),
    }
    files = {IMAGE: image, "inputs.sha256": inputs, "output.sha256": outputs,
             "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}
    publish(OUTPUT, {**files, "SHA256SUMS": sums(files)}, check=args.check)
    verify_image((OUTPUT / IMAGE).read_bytes(), base, kernel, dtb)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
