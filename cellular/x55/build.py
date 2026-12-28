#!/usr/bin/env python3
"""Build isolated ARM64 X55M modules against both K40 PCIe probe kernels."""
import argparse
import gzip
import json
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from alioth_artifacts import digest, publish, require, sums

PANEL = runpy.run_path(str(ROOT / "scripts/build-alioth-panel120.py"))
LIFE = runpy.run_path(str(HERE.parent / "lifecycle/replay.py"))
pinned = PANEL["pinned"]
BUILD = ROOT / "build"
OUTPUT = ROOT / "out/alioth-x55-stack-v1"
KERNELS = tuple(BUILD / ("alioth-kernel-x55-v1-" + label) for label in ("a", "b"))
SOURCE = HERE / "source.sha256"
MHI = Path("drivers/bus/mhi/host")
PCI = MHI / "pci_generic.c"
RMNET = Path("drivers/net/ethernet/qualcomm/rmnet")
MODULES = ("alioth_x55_pci", "alioth_sahara", "mhi_net", "rmnet")
CORES = (MHI / "mhi.ko", Path("net/qrtr/qrtr.ko"), Path("net/qrtr/qrtr-mhi.ko"))
CORE_SHAS = {
    "mhi.ko": "92c2b364abeddc08dc042c8ec2d214c637f8e1cbc1dc28cdfc21853cda857545",
    "qrtr.ko": "9c53839e1669a1ff675f15b57cfee8765370a8d27f1bd54ec3273698b420103d",
    "qrtr-mhi.ko": "73abfa27e99a72ad7ce377ffcd59e5b1c57b9a55053d77ef4a3f9e1852bb2ed6",
}
STOCK = BUILD / "sysroot/usr/lib/modules/7.2.0/kernel"
IMAGE = "arch/arm64/boot/Image"
PROBE_LOCK = "86baed3f94b1bd18b2ab53dbd8c80ae27b3b87549486913936022ce7ca541f94"
PINS = {
    ".config": "98c3cb0e3eb55650af7f01d74ef77e5a3c37af88841b66532f6cd85035143845",
    "vmlinux.symvers": "9c14182242b867f099b47f97090620d3d228bd15e9a67f4c35e4025c98857951",
    "Module.symvers": "6a548732892f6d8cc2d2922ffd92603970dc8b6c3219bb7c10f53b94d461d10f",
    IMAGE: "1626c0e722419db5fc6c9b5d1aa2a206ddf24d30eb0af90139e23da1ad0e1c0d",
    "usr/gen_init_cpio": "a992bcb814df2b4c375e9629ba1d2393d51d53784b380a6ddc6da5b5a057c95c",
}
PCI_ALIAS = "pci:v000017CBd00000306sv000017CBsd0000010Cbc*sc*i*"
EXTRACTED = {
    "profile.inc": "3782644b082995c7c5ffcc7fb309a966eca194c574549ee188862fbbc5ca2864",
    "host.inc": "e42fd0ec91cb649efe4fba5a4279650104117dee641e03a58254b22452bf13fb",
}


def sources(work, kernel):
    """Rebuild guard4 from the pinned source, then keep only its K40 profile."""
    src = kernel / "src"
    ext = work / "ext"
    ext.mkdir()
    for line in SOURCE.read_text().splitlines():
        expected, name = line.split("  ")
        path = pinned(src / name, expected)
        if Path(name).parent == RMNET or name == "drivers/net/mhi_net.c":
            shutil.copyfile(path, ext / path.name)
    for name in ("controller.c", "selector.h", "Kbuild"):
        shutil.copyfile(HERE / name, ext / name)
    shutil.copyfile(pinned(HERE.parent / "kernel/alioth_sahara.c",
        "01ceca4eb446999e8ee9234073e07cefb42a7909366413eac3c86b5163d2d2d4"), ext / "alioth_sahara.c")
    (work / MHI).mkdir(parents=True)
    shutil.copyfile(src / PCI, work / PCI)
    guard = pinned(ROOT / "kernel/optional/alioth-cellular.patch",
        "190d52365f6c685a1377a58d2a406d9221bf2920b74b0e5a4f8894818e885dc5").read_bytes()
    change, = (part for part in guard.split(b"diff --git ") if part.startswith(b"a/" + bytes(PCI) + b" "))
    lifecycle = pinned(LIFE["PATCH"], "df39e9fc028a26d15c020ef161596fd7a530eb8a8c4e1b40e04a548ddbd605a6")
    for patch, expected in ((b"diff --git " + change, LIFE["ORIGINAL"]),
                            (lifecycle.read_bytes(), LIFE["FIXED"])):
        subprocess.run(["patch", "--silent", "--batch", "--forward", "--fuzz=0", "-p1"],
                       cwd=work, input=patch, check=True, timeout=10)
        pinned(work / PCI, expected)
    text = (work / PCI).read_text()

    def section(begin, end):
        start = text.index(begin)
        return text[start:text.index(end, start)]

    # Preserve the MHI channel/event map and all patched PM/recovery callbacks.
    # Omit generic PCI IDs, other modem profiles, programmer and debug paths.
    profile = (text[:text.index("/* PCI VID definitions")] +
               section("/**\n * struct mhi_pci_dev_info", "#define MHI_CHANNEL_CONFIG_UL_FP") +
               section("#define MHI_EVENT_CONFIG_SW_DATA", "static const struct mhi_channel_config mhi_qcom_qdu100") +
               section("static const struct mhi_channel_config mhi_qcom_sdx55m_channels",
                       "static const struct mhi_pci_dev_info mhi_qcom_sdx35_info"))
    host = (section("enum mhi_pci_device_status {", "static int mhi_pci_generic_edl_trigger") +
            section("static int mhi_pci_probe(", "\tmhi_cntrl->edl_image") +
            section("\tmhi_cntrl->read_reg =", "\tif (info->edl_trigger)") +
            section("\tif (info->sideband_wake)", "static struct pci_driver mhi_pci_driver"))
    (ext / "profile.inc").write_text(profile)
    (ext / "host.inc").write_text(host)
    for name, expected in EXTRACTED.items():
        pinned(ext / name, expected)


def compile_modules(work, kernel):
    pinned(kernel / "pcie/output.sha256", PROBE_LOCK)
    obj = kernel / "obj"
    for name, expected in PINS.items():
        pinned(obj / name, expected)
    pinned(BUILD / "host-root/usr/bin/aarch64-linux-gnu-gcc",
           "fcf6be0b21e6d6d9271c52d0a348954c006c5858b8e6e595a3c133c841a84edf")
    # Kbuild embeds absolute source paths. Recreate them inside the namespace only.
    target = "/work/build/" + kernel.name
    subprocess.run(["cp", "-a", "--reflink=auto", obj, work / "obj"], check=True)
    shutil.copyfile(HERE / "compile.sh", work / "compile.sh")
    PANEL["sandbox"](work, "--ro-bind", BUILD / "rustup/toolchains/1.98.0-x86_64-unknown-linux-gnu", "/rust",
                     "--ro-bind", kernel / "src", target + "/src",
                     "--bind", work / "obj", target + "/obj", "--chdir", target,
                     "/usr/bin/bash", "/stage/compile.sh")
    for name in (".config", "vmlinux.symvers", IMAGE):
        pinned(work / "obj" / name, PINS[name])


def modinfo(path, field):
    return subprocess.check_output(["modinfo", "-F", field, path], text=True).strip()


def validate_modules(work):
    exports = {line.split()[1] for line in (work / "obj/Module.symvers").read_text().splitlines()}
    files = {}
    for name in MODULES:
        path = work / "ext" / (name + ".ko")
        data = path.read_bytes()
        require(".text" in PANEL["elf_sections"](data) and modinfo(path, "name") == name
                and modinfo(path, "vermagic") == "7.2.0 SMP preempt mod_unload aarch64",
                "incorrect ARM64 module: " + name)
        imports = {row.split()[-1] for row in Path(str(path) + ".imports").read_text().splitlines()}
        require(imports and imports <= exports, f"{name} unresolved imports {imports - exports}")
        expected = "" if name == "rmnet" else "mhi"
        require(modinfo(path, "depends") == expected, "unexpected module dependencies: " + name)
        files[path.name] = data
    control = work / "ext/alioth_x55_pci.ko"
    require(modinfo(control, "alias") == PCI_ALIAS and
            modinfo(control, "parmtype") == "alioth_sdx55m:bool", "unexpected controller matching")
    controller = files[control.name]
    require(all(item + b"\0" in controller for item in (
        b"alioth-x55-pci", b"qcom-sdx55m-alioth", b"SAHARA", b"SAHARA_EFS", b"IPCR", b"IP_HW0",
        b"qcom/sdx55m/sbl1.mbn", b"aspm-no-l0s", b"qcom,flashless")),
        "missing X55M profile")
    require(not any(token in controller for token in (
        b"foxconn", b"firehose", b"mhi-pci-generic", b"mhi_pci_generic_edl_trigger", b"DIAG\0")),
        "generic PCI profile leaked into standalone module")
    return files


def dependencies(obj, stock):
    if not stock:
        return {p.name: pinned(obj / p, CORE_SHAS[p.name]).read_bytes() for p in CORES}
    lock = pinned(ROOT / "tests/fixtures/alioth-vm-modules.sha256",
                  "5ee82b05d6fea47d048d42a92c481ef88f8d66655e1b87f13483ea537849367f")
    hashes = {ROOT / path: value for value, path in
              (line.split("  ") for line in lock.read_text().splitlines())}
    paths = [(STOCK / p).with_suffix(".ko.zst") for p in CORES]
    return {p.name: pinned(p, hashes[p]).read_bytes() for p in paths}


def guest_init(work, *, match=False):
    trial = work / "trial"
    trial.mkdir()
    for name in ("init.c", "test-selector.c", "selector.h"):
        shutil.copyfile(HERE / name, trial / name)
    if match:
        # Keep the original empty-guest archives reproducible. Only the extra
        # callback trial carries this fixture, and only after checking gate N.
        source = (trial / "init.c").read_text()
        marker = '    int fd = socket(AF_QIPCRTR, SOCK_DGRAM | SOCK_CLOEXEC, 0);'
        require(source.count(marker) == 1 and source.index('expect(PARAM, "N\\n", 2);') < source.index(marker),
                "guest gate precondition changed")
        source = source.replace(marker, """    load("/test_match.ko");
    CHECK(!syscall(SYS_delete_module, "test_match", O_NONBLOCK));
    empty_bus();
    puts("PASS PCI match, neighboring subsystem rejected, probe returned -ENODEV");
""" + marker)
        (trial / "init.c").write_text(source)
    PANEL["sandbox"](trial, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                     "-static", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O2", "init.c",
                     "test-selector.c", "-o", "init")
    return (trial / "init").read_bytes()


def check_log(log, mode, *, match=False):
    require(mode in ("stock", "rebuilt"), "unexpected dependency set")
    expected = ["PASS selector 65536 combinations, 25 single changes",
                f"PASS {mode} dependencies",
                "PASS PCI and MHI drivers registered, gate N 0400, QRTR socket, no endpoints",
                "PASS seven modules unloaded"]
    if match:
        expected.insert(2, "PASS PCI match, neighboring subsystem rejected, probe returned -ENODEV")
    require([line for line in log.splitlines() if line.startswith("PASS ")] == expected
            and log.count("reboot: Power down") == 1 and log.index("reboot: Power down") > log.index(expected[-1])
            and not re.search(r"FAIL|BUG:|WARNING:|Oops:|Kernel panic|Unknown symbol|"
                              r"Call trace:|disagrees about version|KASAN:|unbalanced", log), log[-3000:])


def replay(work, files, init, stock, *, match=False):
    vm = LIFE["VM"]
    obj = work / "obj"
    mode = "stock" if stock else "rebuilt"
    stage = work / mode
    stage.mkdir()
    require(set(files) == {m + ".ko" for m in MODULES}, "unexpected guest payload")
    guest = {"init": init, **files, **dependencies(obj, stock)}
    if match:
        guest["test_match.ko"] = (work / "ext/test_match.ko").read_bytes()
    rows = ["dir /dev 0755 0 0", "dir /sys 0555 0 0", "dir /x55-guest-only 0555 0 0",
            "nod /dev/console 0600 0 0 c 5 1"]
    for name, data in sorted(guest.items()):
        (stage / name).write_bytes(data)
        rows.append(f"file /{name} {name} 0500 0 0")
    (stage / "init.list").write_text("\n".join(rows) + "\n")
    raw = subprocess.check_output([pinned(obj / "usr/gen_init_cpio", PINS["usr/gen_init_cpio"]),
                                   "-t", "1787961600", "init.list"], cwd=stage, timeout=10)
    cpio = gzip.compress(raw, compresslevel=1, mtime=0)
    image = stage / "guest.gz"
    image.write_bytes(cpio)
    pinned(vm["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    cmd = vm["qemu_command"](pinned(obj / IMAGE, PINS[IMAGE]), image)
    task = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=70, cwd=stage, text=True, errors="replace",
                          env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(vm["VM"] / "lib")})
    check_log(task.stdout, mode, match=match)
    task.check_returncode()
    print(f"PASS {mode} MHI and QRTR, selector, gate, register and unload", flush=True)
    if match:
        print("PASS PCI match, neighboring subsystem rejected, probe returned -ENODEV", flush=True)
    return digest(cpio)


def build(kernel):
    print("Building against " + kernel.name, flush=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="alioth-x55-stack-") as tmp:
        work = Path(tmp)
        sources(work, kernel)
        compile_modules(work, kernel)
        files = validate_modules(work)
        init = guest_init(work)
        guests = {mode: replay(work, files, init, stock)
                  for mode, stock in (("stock", True), ("rebuilt", False))}
        controller = {name: digest((work / "ext" / name).read_bytes())
                      for name in ("controller.c", "selector.h", *EXTRACTED)}
        manifest = {
            "format": "alioth-x55-stack-v1",
            "scope": "offline-only",
            "kernel": "7.2.0 aarch64",
            "probe_builds": [path.name for path in KERNELS],
            "probe_lock_sha256": PROBE_LOCK,
            "kernel_sha256": PINS[IMAGE],
            "config_sha256": PINS[".config"],
            "source_lock_sha256": digest(SOURCE.read_bytes()),
            "controller_source_sha256": controller,
            "pci": {"driver": "alioth-x55-pci", "alias": PCI_ALIAS, "address": "0002:01:00.0",
                    "board": "xiaomi,alioth", "dt_alias": "alioth-modem",
                    "alioth_sdx55m_default": "N", "permission": "0400"},
            "modules_sha256": {name: digest(data) for name, data in files.items()},
            "rebuilt_dependencies_sha256": CORE_SHAS,
            "stock_dependencies_sha256": {name: digest(data) for name, data in
                                          dependencies(work / "obj", True).items()},
            "empty_arm64_guest_sha256": guests,
            "firmware_included": False,
            "modules_tested_on_device": False,
        }
        files["manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
        files["SHA256SUMS"] = sums(files)
        return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="rebuild and compare to an existing bundle")
    action.add_argument("--test", action="store_true", help="rebuild and replay without publishing")
    args = parser.parse_args()
    first, second = (build(kernel) for kernel in KERNELS)
    require(first == second, "independent X55M builds differ")
    if not args.test:
        publish(OUTPUT, first, args.check)
    print("PASS two identical offline builds and four empty ARM64 guests")
    print(first["SHA256SUMS"].decode(), end="")


if __name__ == "__main__":
    main()
