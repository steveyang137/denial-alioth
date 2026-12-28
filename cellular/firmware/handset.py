"""Fixed read-only inputs on the K40. The transport is deliberately external."""
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import struct
import sys

PARTS = {"mdm1m9kefs1": ("efs1.bin", 8 << 20),
         "mdm1m9kefs2": ("efs2.bin", 8 << 20),
         "mdm1m9kefs3": ("efs3.bin", 8 << 20),
         "mdmddr": ("mdmddr.mbn", 1 << 20)}
MODEM_BYTES = 469762048
BOOT_BYTES = 30085120
BOOT_SUM = "2a4562e5d2f757392973bdedcfde4bdc640340eac61555d2d88edd0c613812c6"
RAMDISK_SUM = "f86193ad0e48c792b30349a9ce8c588193eff050362cf1ae37934e60b56728a0"
POWER4_ID = bytes.fromhex("cad875598eb6bddf8b4cdafd53d7c7bec7058d6a")
X55_ID = bytes.fromhex("470c2f51a4351aa8d948b61ed5983c8b9cc04f5c")
DT = Path("/sys/firmware/devicetree/base")
RC = DT / "soc@0/pcie@1c10000"
FW_ROOT = Path("/run/alioth-x55")
FW_SUB = Path("qcom/sdx55m")
SLOT = Path("/sys/bus/pci/devices/0002:01:00.0")


class TrialStop(Exception):
    """Fixed, non-identifying reason for declining to proceed."""


def ensure(condition, reason):
    if not condition:
        raise TrialStop(reason)


def missing(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def kernel_args(name):
    return [t.split("=", 1)[1] for t in Path("/proc/cmdline").read_text().split()
            if t.startswith(name + "=")]


def handset(*, trial):
    ensure(sys.flags.isolated and sys.flags.dont_write_bytecode and
           os.getresuid() == (0, 0, 0) and os.uname().machine == "aarch64" and
           os.uname().release == "7.2.0", "kernel")
    ensure((DT / "compatible").read_bytes().split(b"\0")[0] == b"xiaomi,alioth" and
           kernel_args("androidboot.slot_suffix") == ["_b"], "board_slot")
    notes = Path("/sys/kernel/notes").read_bytes()
    ensure((POWER4_ID in notes, X55_ID in notes) == (not trial, trial), "build_id")
    marker = DT / "chosen/denial,x55-boot"
    if trial:
        ensure(marker.read_bytes() == b"v1\0" and (RC / "status").read_bytes() == b"okay\0",
               "trial_tree")
    else:
        ensure(missing(marker) and (RC / "status").read_bytes() == b"disabled\0"
               and missing(SLOT), "daily_tree")


def supply():
    battery = Path("/sys/class/power_supply/qcom-battery")
    charger = battery.parent / "pm8150b-charger"
    online = ((battery / "present").read_text().strip() == "1" and
              (charger / "online").read_text().strip() == "1" and
              (charger / "present").read_text().strip() == "1" and
              (charger / "health").read_text().strip() == "Good" and
              Path("/sys/class/typec/port0/power_role").read_text().strip()
              in {"sink", "[sink]", "source [sink]"})
    charge = int((battery / "capacity").read_text())
    temp = int((battery / "temp").read_text())
    ensure(online and 40 <= charge <= 100 and 50 <= temp < 400, "supply")
    return {"charge": charge, "temp_decic": temp, "usb": True}


def partition(label):
    """Verify the label, sysfs identity and geometry before opening anything."""
    ensure(label in PARTS or label in {"boot_b", "modem_b"}, "partition")
    path = (Path("/dev/disk/by-partlabel") / label).resolve(strict=True)
    st = path.lstat()
    ensure(path.parent == Path("/dev") and stat.S_ISBLK(st.st_mode) and st.st_uid == 0,
           "block_device")
    dev = st.st_rdev
    sysfs = Path(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}")
    lines = (sysfs / "uevent").read_text().splitlines()
    ensure("DEVTYPE=partition" in lines and "PARTNAME=" + label in lines and
           "DEVNAME=" + path.name in lines, "partition_label")
    size = int((sysfs / "size").read_text()) * 512
    if label == "boot_b":
        ensure(BOOT_BYTES <= size <= 256 << 20, "boot_capacity")
    else:
        ensure(size == (MODEM_BYTES if label == "modem_b" else PARTS[label][1]),
               "partition_size")
    return path, st, size


def open_source(verified):
    path, identity, size = verified
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        ensure(os.path.samestat(st, identity) and st.st_rdev == identity.st_rdev and
               struct.unpack("=Q", fcntl.ioctl(fd, 0x80081272, bytes(8)))[0] == size,
               "block_identity")
        return os.fdopen(fd, "rb", buffering=0)
    except BaseException:
        os.close(fd)
        raise


def recovery():
    with open_source(partition("boot_b")) as src:
        ensure(hashlib.sha256(src.read(BOOT_BYTES)).hexdigest() == BOOT_SUM, "boot_b")
    with Path("/boot/initramfs-linux.img").open("rb") as ramdisk:
        ensure(hashlib.file_digest(ramdisk, "sha256").hexdigest() == RAMDISK_SUM, "ramdisk")
    ensure(missing(Path("/var/lib/pacman/db.lck")), "upgrade_active")


def no_fallback():
    for suffix in ("updates/7.2.0", "updates", "7.2.0", ""):
        ensure(missing(Path("/lib/firmware") / suffix / FW_SUB), "fallback_firmware")
    ensure(missing(FW_ROOT), "ram_directory_exists")
    for name in ("alioth_sahara", "alioth_x55_pci", "mhi_pci_generic", "mhi_net"):
        ensure(missing(Path("/sys/module") / name), "existing_driver")


def inspect_active():
    """The only payloads read here are the boot image and public OEM files."""
    handset(trial=False)
    supply()
    recovery()
    no_fallback()
    ensure(not any(kernel_args(k) for k in ("module_blacklist", "modprobe.blacklist",
                                           "firmware_class.path")), "daily_args")
    inputs = [partition(name) for name in (*PARTS, "modem_b")]
    ensure(len({st.st_rdev for _, st, _ in inputs}) == len(inputs), "duplicate_source")
    with open_source(inputs[-1]) as src:
        oem = inspect_oem(src, MODEM_BYTES)
    return {"daily_recovery_verified": True, "private_labels_verified": True,
            "oem": oem, **supply()}
