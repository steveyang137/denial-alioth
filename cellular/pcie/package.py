#!/usr/bin/env python3
"""Package two independently built PCIe2 discovery kernels. No device access."""
import argparse
import json
from pathlib import Path
import struct
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(HERE)]
from alioth_artifacts import publish, sums
from alioth_boot import BOOT_BYTES, PAGE, Boot, align, boot_id, properties, require, sha, split_kernel
import vm

POWER = ROOT / "out/alioth-kernel-power4"
PANEL = ROOT / "out/alioth-panel120-power4/alioth-7.2.0-power4-panel120-test.img"
PANEL_SHA = "2a4562e5d2f757392973bdedcfde4bdc640340eac61555d2d88edd0c613812c6"
RAMDISK_SHA = "f86193ad0e48c792b30349a9ce8c588193eff050362cf1ae37934e60b56728a0"
GUARD_DTB = ROOT / "out/alioth-cellular-guard4-a/kernel/sm8250-xiaomi-alioth.dtb"
GUARD_SHA = "2a6e28e77bd8a5c0389455311c1df414a91eca0417349ff1ca8e0387f7347664"
BOOT = "arch/arm64/boot/"
DT = BOOT + "dts/qcom/sm8250-xiaomi-alioth.dtb"
PORT = "/soc@0/pcie@1c10000/pcie@0"
ENDPOINT = PORT + "/wwan@0"
BLOCK = "mhi_pci_generic,alioth_sahara"
ARGUMENTS = f"module_blacklist={BLOCK} modprobe.blacklist={BLOCK}"
OUTPUT = ROOT / "out/alioth-x55-probe-v1"
IMAGE = "alioth-7.2.0-x55-probe-v1.img"


def validate_dt(candidate):
    """Compare every property, including phandles, against the pinned wired board."""
    reference = properties(vm.pinned(GUARD_DTB, GUARD_SHA).read_bytes())
    require(reference["/aliases"]["alioth-modem"] == ENDPOINT.encode() + b"\0"
            and reference[ENDPOINT].pop("qcom,flashless") == b""
            and "status" not in reference[ENDPOINT] and "aspm-no-l0s" not in reference[PORT],
            "unexpected baseline X55M device tree")
    reference[PORT]["aspm-no-l0s"] = b""
    reference[ENDPOINT]["status"] = b"disabled\0"
    require(properties(candidate) == reference, "unexpected PCIe probe DT change")


def panel_base():
    original = Boot.parse(vm.pinned(POWER / "alioth-7.2.0-power4-test.img",
        "d5b756971f1689e978c990218ce7c0f705436a0855e17f5af9ca9ea752d096c6").read_bytes())
    panel = vm.pinned(PANEL, PANEL_SHA).read_bytes()
    start = PAGE + align(len(original.kernel) + len(original.dtb))
    ramdisk = panel[start:start + len(original.ramdisk)]
    require(sha(ramdisk) == RAMDISK_SHA and panel[:576] == original.header[:576]
            and panel[576:608] == boot_id(original.kernel + original.dtb, ramdisk)
            and panel[608:PAGE] == original.header[608:]
            and panel[PAGE:start] == (original.kernel + original.dtb).ljust(start - PAGE, b"\0"),
            "panel120 does not match power4")
    return Boot(panel[:PAGE], original.kernel, original.dtb, ramdisk)


def command_line(base):
    old = base.header[64:576].rstrip(b"\0")
    cmd = old + b" " + ARGUMENTS.encode("ascii")
    require(len(cmd) < 512 and b"\0" not in old and b"blacklist" not in old
            and not any(base.header[608:1632]), "unexpected boot arguments")
    return cmd.ljust(512, b"\0")


def verify_image(data, base, kernel, dtb):
    require(PAGE < len(data) <= BOOT_BYTES and data[:8] == b"ANDROID!", "unsupported image")
    size, = struct.unpack_from("<I", data, 8)
    end = PAGE + size
    start = align(end)
    payload = data[PAGE:end]
    require(data[12:64] == base.header[12:64] and data[64:576] == command_line(base)
            and data[608:PAGE] == base.header[608:], "unexpected boot header")
    require(data[576:608] == boot_id(payload, base.ramdisk) and not any(data[end:start])
            and data[start:] == base.ramdisk.ljust(align(len(base.ramdisk)), b"\0"),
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


def verify_list(root, raw, paths):
    expected = bytearray()
    for name in paths:
        path = root / name
        require(path.resolve(strict=True) == path and path.is_file(), "invalid build output")
        expected.extend(sums({name: path.read_bytes()}))
    require(raw == expected, "build outputs differ from the inventory")


def pair():
    outputs = [".config", BOOT + "Image.gz", DT, "drivers/pci/pcie/aspm.o", "vmlinux",
               "vmlinux.symvers", "Module.symvers", "drivers/input/touchscreen/ft8756.ko",
               "drivers/power/supply/qcom_fg.ko"]
    inputs = ["kernel/optional/alioth-cellular.patch", "cellular/pcie/build.sh",
              "cellular/pcie/link.patch", "cellular/pcie/enumerate.patch"]
    pinned_inputs = vm.pinned(POWER / "inputs.sha256",
        "5d002fdacfc9875f66818f8adaf608f643ce5c031be6313a31c70fda7e39d306").read_bytes()
    expected = pinned_inputs + b"".join(sums({name: (ROOT / name).read_bytes()}) for name in inputs)
    manifest = None
    for label in ("a", "b"):
        build = ROOT / ("build/alioth-kernel-x55-v1-" + label)
        obj = build / "obj"
        require((build / "pcie/inputs.sha256").read_bytes() == expected, "input inventory differs")
        listing = (build / "pcie/output.sha256").read_bytes()
        verify_list(obj, listing, outputs)
        require(manifest in (None, listing), "separate builds disagree")
        manifest = listing
        vm.pinned(obj / ".config", "98c3cb0e3eb55650af7f01d74ef77e5a3c37af88841b66532f6cd85035143845")
        vm.pinned(obj / "vmlinux.symvers", "9c14182242b867f099b47f97090620d3d228bd15e9a67f4c35e4025c98857951")
        for name in outputs[-2:]:
            require((obj / name).read_bytes() == (POWER / "modules" / Path(name).name).read_bytes(),
                    "power4 module differs")
    return (obj / (BOOT + "Image.gz")).read_bytes(), (obj / DT).read_bytes(), expected, manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="replay the tests and verify existing files")
    args = parser.parse_args()
    kernel, dtb, inputs, outputs = pair()
    base = panel_base()
    data = pack(base, kernel, dtb)
    manifest = {
        "purpose": "PCIe2 enumeration only", "phone_tested": False,
        "firmware_included": False, "matching_builds": 2,
        "base_sha256": PANEL_SHA, "initramfs_sha256": sha(base.ramdisk),
        "kernel_sha256": sha(kernel), "dtb_sha256": sha(dtb), "extra_arguments": ARGUMENTS,
        "image": IMAGE, "sha256": sha(data), "bytes": len(data),
        "virtual_xhci": vm.check(kernel, ARGUMENTS),
    }
    files = {IMAGE: data, "inputs.sha256": inputs, "output.sha256": outputs,
             "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}
    publish(OUTPUT, {**files, "SHA256SUMS": sums(files)}, check=args.check)
    verify_image((OUTPUT / IMAGE).read_bytes(), base, kernel, dtb)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
