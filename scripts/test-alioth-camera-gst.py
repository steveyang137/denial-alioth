"""Shared QEMU arguments used by the X55M guest."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
VM = BUILD / "alioth-camera-vm/root/usr"
QEMU = VM / "bin/qemu-system-aarch64"


def qemu_command(image, ramdisk):
    return ["timeout", "--kill-after=2s", "55s", QEMU, "-no-user-config", "-nodefaults",
            "-machine", "virt,gic-version=3", "-accel", "tcg,thread=single", "-cpu", "cortex-a72",
            "-smp", "1", "-m", "512M", "-display", "none", "-serial", "stdio", "-monitor", "none",
            "-no-reboot", "-nic", "none", "-sandbox",
            "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
            "-kernel", image, "-initrd", ramdisk, "-append",
            "console=ttyAMA0 earlycon=pl011,0x09000000 panic=-1 loglevel=5 rdinit=/init"]
