#!/usr/bin/env python3
"""Replay guard4 PM callbacks in diskless ARM64 guests, never on a PCI bus."""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
VM = runpy.run_path(str(ROOT / "scripts/test-alioth-camera-gst.py"))
BUILD = runpy.run_path(str(ROOT / "scripts/build-alioth-panel120.py"))
need, pinned = BUILD["require"], BUILD["pinned"]
MHI = Path("drivers/bus/mhi")
DRIVER = MHI / "host/pci_generic.c"
PATCH = HERE / "guard4-lifecycle.patch"
ORIGINAL = "cb9ab665878b79b283dc9e913d1e2883d244d6250a298e33641a14d2b2eaf46b"
FIXED = "a6798a15a377656561cae4a127d8d9c7e0812a4a614067c9958a6f456150610a"
IMAGE = "arch/arm64/boot/Image"
PINS = {
    ".config": "c1fa38b555c94504518456c7a6ef8a640e55e3b77916f75aee559fd2ba24c2bf",
    "Module.symvers": "1c6e466fff83e2cf723fd80fbcafe49578a78d9afafef60f6b7a9b1f81152bbb",
    IMAGE: "e8bf9644dde41e092eb723c4c644c7c2bdbb97e75367dbf96c6dc43d9d577af5",
    "usr/gen_init_cpio": "a992bcb814df2b4c375e9629ba1d2393d51d53784b380a6ddc6da5b5a057c95c",
    "drivers/bus/mhi/host/mhi.ko": "92c2b364abeddc08dc042c8ec2d214c637f8e1cbc1dc28cdfc21853cda857545",
}


def sources(work, kernel, fixed):
    source = kernel / "src"
    driver = work / DRIVER
    driver.parent.mkdir(parents=True)
    shutil.copyfile(pinned(source / DRIVER, ORIGINAL), driver)
    if fixed:
        subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", PATCH],
                       cwd=work, check=True, timeout=5)
        pinned(driver, FIXED)
    text = driver.read_text()
    # Keep the driver's status bits, timer, work, teardown and PM functions.
    # The guest has no probe, device ID table, PCI driver or modem boot path.
    def section(begin, end):
        return text[text.index(begin):text.index(end, text.index(begin))]

    (work / "types.inc").write_text(
        '#include "host/internal.h"\n' +
        section("#define HEALTH_CHECK_PERIOD", "/* PCI VID") +
        section("enum mhi_pci_device_status {", "static int mhi_pci_read_reg"))
    (work / "callbacks.inc").write_text(
        section("static void mhi_pci_status_cb", "static int mhi_pci_claim") +
        section("static int mhi_pci_runtime_get", "static int mhi_pci_generic_edl_trigger") +
        section("static void mhi_pci_remove", "static void mhi_pci_shutdown") +
        section("static int  __maybe_unused mhi_pci_runtime_suspend", "static int __maybe_unused mhi_pci_freeze"))
    (work / "host").mkdir()
    for rel, expected in (
        ("common.h", "bed7992151ca7af159d162c5244fb182a992e64bcb098b8b645dd3d1c7303d8d"),
        ("host/internal.h", "420483b10675646d44e1e292740675b142e65e86bfc7ebec6b629d66254231d5"),
    ):
        shutil.copyfile(pinned(source / MHI / rel, expected), work / rel)
    shutil.copyfile(driver, work / "pci_generic.c")
    for name in ("device.c", "init.c"):
        shutil.copyfile(HERE / name, work / name)
    (work / "Makefile").write_text("obj-m := mhi_pci_generic.o trial.o\n"
                                   "mhi_pci_generic-y := pci_generic.o\ntrial-y := device.o\n")
    (work / "init.list").write_text(
        "dir /dev 0755 0 0\ndir /sys 0555 0 0\nnod /dev/console 0600 0 0 c 5 1\n"
        "file /init /stage/init 0700 0 0\nfile /trial.ko /stage/trial.ko 0600 0 0\n"
        "file /mhi.ko /stage/mhi.ko 0600 0 0\n")


def compile_guest(work, kernel):
    target = "/work/build/" + kernel.name
    shutil.copyfile(kernel / "obj" / MHI / "host/mhi.ko", work / "mhi.ko")
    BUILD["sandbox"](work, "--ro-bind", kernel, target, "--chdir", "/stage", "bash", "-euc", f"""
set -o pipefail
export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- LOCALVERSION="" SOURCE_DATE_EPOCH=1787961600
export KBUILD_BUILD_USER=local KBUILD_BUILD_HOST=alioth-review KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP="Sat Aug 29 00:00:00 UTC 2026"
make -s -j2 -C {target}/obj M=/stage W=1 KCFLAGS="-Werror -ffile-prefix-map={target}=/usr/src/linux" modules
test "$(modinfo -F depends trial.ko)" = mhi
test "$(modinfo -F vermagic mhi_pci_generic.ko)" = "7.2.0 SMP preempt mod_unload aarch64"
aarch64-linux-gnu-nm -u trial.ko > imports
aarch64-linux-gnu-gcc -static -O2 -Wall -Wextra -Werror init.c -o init
{target}/obj/usr/gen_init_cpio -t 1787961600 init.list | gzip -1n > initramfs.gz
""")
    imports = {line.split()[-1] for line in (work / "imports").read_text().splitlines()}
    need({n for n in imports if n.startswith(("mhi_", "pci_", "ioremap", "request_firmware"))}
         == {"mhi_pm_suspend", "mhi_pm_resume"}, "unexpected device API")


def check(log, fixed):
    need(not re.search(r"FAIL|WARNING:|BUG:|Kernel panic|Oops:|KASAN:|Unknown symbol|Call trace:|[Uu]nbalanced", log)
         and log.count("Machine model: linux,dummy-virt") == 1
         and log.count("PASS two busy, two resumed, both modules unloaded") == 1
         and log.count("reboot: Power down") == 1, "unsafe or incomplete guest log")
    depth, timer = (0, 1) if fixed else (2, 0)
    rows = ["online depth=0 timer=1 disabled=0 M3=0 M0=0",
            f"pending depth={depth // 2} timer={timer} disabled=0 M3=0 M0=0",
            f"wake depth={depth} timer={timer} disabled=0 M3=0 M0=0",
            f"suspended depth={depth + 1} timer={1 - timer} disabled=1 M3=1 M0=0",
            f"AMSS depth={depth} timer=1 disabled=0 M3=1 M0=1",
            f"SBL depth={depth} timer={timer} disabled=0 M3=1 M0=1",
            f"removed depth={depth} timer={1 - timer} disabled=0 M3=1 M0=1"]
    need(re.findall(r"trial (\w+ depth=.*)", log) == rows, "incorrect PM or recovery state")


def replay(label, fixed):
    need(label in ("a", "b"), "guard4 required")
    kernel = ROOT / "build" / ("alioth-cellular-guard4-" + label)
    obj = kernel / "obj"
    for name, expected in PINS.items():
        pinned(obj / name, expected)
    pinned(VM["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    pinned(ROOT / "build/host-root/usr/bin/aarch64-linux-gnu-gcc",
           "fcf6be0b21e6d6d9271c52d0a348954c006c5858b8e6e595a3c133c841a84edf")
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        work = Path(tmp)
        sources(work, kernel, fixed)
        compile_guest(work, kernel)
        command = VM["qemu_command"](obj / IMAGE, work / "initramfs.gz")
        command[-1] = command[-1].replace("loglevel=5", "loglevel=6")
        result = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=60,
                                env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(VM["VM"] / "lib")})
        log = result.stdout.decode(errors="replace").replace("\r", "")
        try:
            result.check_returncode()
            check(log, fixed)
        except Exception:
            print(log[-3500:])
            raise
        print(label, "candidate" if fixed else "control", *re.findall(r"trial (\w+ depth=.*)", log), sep="\n")
        return tuple(sha256((work / f).read_bytes()).hexdigest()
                     for f in ("mhi_pci_generic.ko", "trial.ko", "initramfs.gz"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", nargs="+", choices=("a", "b"))
    args = parser.parse_args()
    for fixed in (False, True):
        builds = {replay(label, fixed) for label in args.labels}
        need(len(builds) == 1, "non-reproducible modules or guest")
        print("PASS", *builds.pop(), flush=True)
