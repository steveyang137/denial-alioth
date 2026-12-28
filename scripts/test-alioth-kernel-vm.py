#!/usr/bin/env python3
"""Boot packaged Image.gz payloads on QEMU virt. No phone DT, storage or networking."""
import argparse
import gzip
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from alioth_boot import BASE, BASE_SHA, ROOT, Boot, require, sha

BUILD = ROOT / "build"
OUT = ROOT / "out"
VM = BUILD / "alioth-camera-vm/root/usr"
QEMU = VM / "bin/qemu-system-aarch64"
LOCK = ROOT / "tests/fixtures/alioth-vm-modules.sha256"
MARKER = "PASS VM boot 7.2.0 aarch64"
BAD = re.compile(r"FAIL VM|Kernel panic|WARNING: CPU:|BUG:|Oops:|KASAN:|Unknown symbol| disagrees about version|failed to load regulatory.db|regulatory.db is malformed")


def inputs(profile):
    modules = {}
    if profile == "cellular":
        folder = OUT / "alioth-cellular-guard4-a/kernel"
        hashes = {line.split()[1]: line.split()[0] for line in (folder / "SHA256SUMS").read_text().splitlines()}
        kernel = (folder / "Image.gz").read_bytes()
        require(sha(kernel) == hashes["Image.gz"], "wrong cellular kernel")
        for name in ("alioth_sahara", "mhi", "mhi_net", "mhi_pci_generic", "qrtr", "qrtr-mhi", "rmnet"):
            key = "modules/" + name + ".ko"
            data = (folder / key).read_bytes()
            require(sha(data) == hashes[key], "wrong cellular module")
            modules[name + ".ko"] = data
        return gzip.decompress(kernel), modules
    if profile == "installed":
        image = BASE.read_bytes()
        require(sha(image) == BASE_SHA, "wrong installed image")
    else:
        name = {"review": "alioth-kernel-power4", "daily": "alioth-daily-r7"}[profile]
        bundle = OUT / name
        manifest = json.loads((bundle / "manifest.json").read_text())
        require(manifest["matching_builds"] == 2 and manifest["base_sha256"] == BASE_SHA,
                "expected a verified pair of builds")
        image = (bundle / manifest["image"]).read_bytes()
        require(sha(image) == manifest["sha256"], "image hash mismatch")
        for mod in ("ft8756.ko", "qcom_fg.ko"):
            key = "modules/" + mod
            modules[mod] = (bundle / key).read_bytes()
            require(sha(modules[mod]) == manifest["separate_modules"][key], "wrong module")
    data = Boot.parse(image)
    if profile in {"review", "installed"}:
        directory = OUT / "alioth-touch-recovery" / ("power4" if profile == "review" else profile)
        meta = json.loads((directory / "audit.json").read_text())
        modules["recovery.ko"] = (directory / "ft8756.ko").read_bytes()
        require(sha(modules["recovery.ko"]) == meta["module_sha256"] and
                meta["dtb"] == sha(data.dtb) and meta["target"] == profile, "wrong touch module")
        directory = OUT / "alioth-gauge-endpoints" / ("power4" if profile == "review" else profile)
        meta = json.loads((directory / "audit.json").read_text())
        modules["gauge.ko"] = (directory / "qcom_fg.ko").read_bytes()
        require(sha(modules["gauge.ko"]) == meta["module_sha256"] and
                meta["dtb_sha256"] == sha(data.dtb) and meta["target"] == profile, "wrong gauge module")
    if profile == "review":
        folder = OUT / "alioth-peripherals-power4-haptic-a"
        hashes = {line.split()[1]: line.split()[0] for line in (folder / "SHA256SUMS").read_text().splitlines()}
        for key in ("rc-core.ko", "ir-spi.ko", "haptics/aw8697.ko"):
            blob = (folder / key).read_bytes()
            require(sha(blob) == hashes[key], "wrong peripheral module")
            modules[Path(key).name] = blob
    return gzip.decompress(data.kernel), modules


def sysroot_modules(modules):
    """Leave original modules compressed so the guest exercises kernel Zstd."""
    base = BUILD / "sysroot/usr/lib"
    firmware = {}
    for line in LOCK.read_text().splitlines():
        digest, relative = line.split("  ")
        path = ROOT / relative
        module = path.is_relative_to(base / "modules/7.2.0/kernel") and path.name.endswith(".ko.zst")
        regulatory = path.parent == base / "firmware" and path.name in ("regulatory.db", "regulatory.db.p7s")
        require((module or regulatory) and path.resolve() == path and
                re.fullmatch(r"[a-z0-9_.-]+", path.name), "unexpected sysroot input")
        data = path.read_bytes()
        require(sha(data) == digest, "changed sysroot file " + relative)
        target = modules if module else firmware
        require(path.name not in target, "duplicate sysroot input")
        target[path.name] = data
    require(len(firmware) == 2 and sum(k.endswith(".ko.zst") for k in modules) == 19,
            "missing sysroot input")
    return firmware


def prepare(tmp, modules, firmware, *, init=BUILD / "alioth-vm-init/init"):
    cpio = BUILD / "alioth-binderfs-kernel-out/usr/gen_init_cpio"
    shutil.copyfile(init, tmp / "init")
    files = ["dir /dev 0755 0 0", "dir /proc 0555 0 0", "dir /sys 0555 0 0",
             "nod /dev/console 0600 0 0 c 5 1", "dir /alioth-test-guest 0555 0 0",
             f"file /init {tmp}/init 0755 0 0"]
    for name, binary in modules.items():
        (tmp / name).write_bytes(binary)
        files.append(f"file /{name} {tmp}/{name} 0400 0 0")
    files.extend(["dir /lib 0755 0 0", "dir /lib/firmware 0755 0 0"])
    for name, data in firmware.items():
        (tmp / name).write_bytes(data)
        files.append(f"file /lib/firmware/{name} {tmp}/{name} 0400 0 0")
    spec = tmp / "guest.list"
    spec.write_text("\n".join(files) + "\n")
    buf = subprocess.check_output([cpio, "-t", "1787961600", spec])
    (tmp / "initramfs.gz").write_bytes(gzip.compress(buf, mtime=0))


def run(profile):
    image, modules = inputs(profile)
    firmware = sysroot_modules(modules)
    with TemporaryDirectory(dir="/tmp", prefix="alioth-vm-") as folder:
        tmp = Path(folder)
        prepare(tmp, modules, firmware)
        (tmp / "Image").write_bytes(image)
        cmd = [QEMU, "-no-user-config", "-nodefaults", "-machine", "virt,gic-version=3",
               "-accel", "tcg,thread=single", "-cpu", "cortex-a72", "-smp", "1", "-m", "512M",
               "-display", "none", "-serial", "stdio", "-monitor", "none", "-no-reboot", "-nic", "none",
               "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
               "-kernel", tmp / "Image", "-initrd", tmp / "initramfs.gz",
               "-append", "console=ttyAMA0 earlycon=pl011,0x09000000 panic=-1 loglevel=5 rdinit=/init alioth.testguest=1"]
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=35, cwd=tmp,
                                env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(VM / "lib"), "LC_ALL": "C"})
        log = BUILD / f"logs/alioth-virt-{profile}.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text(result.stdout)
        require(result.returncode == 0 and not BAD.search(result.stdout) and MARKER in result.stdout
                and all("PASS module /" + name + " " in result.stdout for name in modules),
                f"QEMU failed, inspect {log}")
        print(json.dumps({"profile": profile, "image_sha256": sha(image), "modules": list(modules),
                          "boot": "QEMU virt", "device_tested": False}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=("installed", "review", "daily", "cellular"), nargs="+")
    for name in parser.parse_args().profile:
        run(name)
