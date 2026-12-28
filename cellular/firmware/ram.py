"""Use only during the single, supervised X55M startup on the temporary tree."""
import os
import resource
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path

SEARCH = Path("/sys/module/firmware_class/parameters/path")
KUPFER = b"/usr/lib/firmware/kupfer"
OEM_SET = "714c4b3c6520ccf7dac12ac4833e640a1877bbe6a432b50eb6fbf6897a22cc6c"
MASKS = ("ModemManager.service", "dbus-org.freedesktop.ModemManager1.service")
RAM_FLAGS = ("nodev", "nosuid", "noexec", "noswap")


def checked_run(*argv, timeout=8):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True, timeout=timeout,
                          env={"PATH": "/usr/bin", "LC_ALL": "C"}).stdout


def ram_check(readonly):
    mounts = [line.split() for line in Path("/proc/self/mounts").read_text().splitlines()
              if line.split()[1] == str(FW_ROOT)]
    ensure(len(mounts) == 1 and mounts[0][2] == "tmpfs", "ram_mount")
    opts = mounts[0][3].split(",")
    ensure(set(RAM_FLAGS) <= set(opts) and ("ro" if readonly else "rw") in opts,
           "ram_flags")
    st = FW_ROOT.lstat()
    ensure(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o700
           and (Path("/proc/1/root") / str(FW_ROOT)[1:]).samefile(FW_ROOT),
           "ram_visibility")


@contextmanager
def ram_storage():
    # The firmware loader looks up files in init's mount namespace.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    ensure(Path("/proc/self/ns/mnt").samefile("/proc/1/ns/mnt"), "mount_namespace")
    ensure(Path("/run").resolve(strict=True) == Path("/run") and
           any(s.split()[1:3] == ["/run", "tmpfs"]
               for s in Path("/proc/self/mounts").read_text().splitlines()), "runtime_root")
    ensure(missing(FW_ROOT), "ram_directory_exists")
    FW_ROOT.mkdir(mode=0o700)
    try:
        checked_run("/usr/bin/mount", "-in", "-t", "tmpfs", "-o",
                    ",".join((*RAM_FLAGS, "mode=0700", "size=160M")), "tmpfs", FW_ROOT)
        try:
            ram_check(False)
            (FW_ROOT / "qcom").mkdir(mode=0o700)
            (FW_ROOT / FW_SUB).mkdir(mode=0o700)
            yield FW_ROOT / FW_SUB
        finally:
            checked_run("/usr/bin/umount", "-in", FW_ROOT)
    finally:
        FW_ROOT.rmdir()


def seal_ram():
    checked_run("/usr/bin/mount", "-in", "-o", ",".join(("remount", "ro", *RAM_FLAGS)), FW_ROOT)
    ram_check(True)


def search_path():
    # param_get_string adds one LF. Preserve the original parameter verbatim.
    raw = SEARCH.read_bytes()
    ensure(raw.endswith(b"\n") and raw[:-1] in (KUPFER, KUPFER + b"\n", bytes(FW_ROOT)),
           "search_path")
    return raw[:-1]


@contextmanager
def search_ram():
    ram_check(True)
    original = search_path()
    try:
        if original != bytes(FW_ROOT):
            SEARCH.write_bytes(bytes(FW_ROOT))
        ensure(search_path() == bytes(FW_ROOT), "path_switch")
        yield
    finally:
        if original != bytes(FW_ROOT):
            SEARCH.write_bytes(original)
        ensure(search_path() == original, "path_restore")


def copy_exact(source, target, size):
    """Kernel-to-kernel copy. No private bytes or digests in Python or logs."""
    remaining = size
    while remaining:
        count = os.sendfile(target, source, size - remaining, min(remaining, 1 << 20))
        ensure(0 < count <= remaining, "short_copy")
        remaining -= count
    st = os.fstat(target)
    ensure(st.st_size == size and st.st_nlink == 1 and stat.S_ISREG(st.st_mode)
           and stat.S_IMODE(st.st_mode) == 0o400 and st.st_uid == os.geteuid(), "copy_size")


def stage_files(destination):
    handset(trial=True)
    ram_check(False)
    ensure(destination == FW_ROOT / FW_SUB, "ram_location")
    sources = {name: partition(name) for name in (*PARTS, "modem_b")}
    ensure(len({st.st_rdev for _, st, _ in sources.values()}) == len(sources), "duplicate_source")
    with open_source(sources["modem_b"]) as src:
        active = inspect_oem(src, MODEM_BYTES)
        ensure(active["set_sha256"] == OEM_SET, "changed_oem")
        stage_oem(src, MODEM_BYTES, active, destination)
    supply()
    # No access to any other partition, including the integrated modem.
    for name, (filename, size) in PARTS.items():
        with open_source(sources[name]) as src:
            out = os.open(destination / filename,
                          os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
            try:
                copy_exact(src.fileno(), out, size)
            finally:
                os.close(out)
    ensure(set(os.listdir(destination)) == set(X55) | {f for f, _ in PARTS.values()},
           "file_set")


def trial_gates():
    handset(trial=True)
    supply()
    no_fallback()
    ensure(missing(Path(os.fsdecode(KUPFER)) / FW_SUB), "kupfer_fallback")
    ensure(kernel_args("module_blacklist") == kernel_args("modprobe.blacklist") ==
           ["mhi_pci_generic"] and kernel_args("firmware_class.path") == [str(FW_ROOT)]
           and kernel_args("systemd.mask") == list(MASKS)
           and Path("/sys/module/kernel/parameters/module_blacklist").read_text().strip()
           == "mhi_pci_generic", "boot_policy")
    search_path()
    for unit in MASKS:
        state = checked_run("/usr/bin/systemctl", "show", "--property=LoadState,ActiveState", unit)
        ensure(set(state.splitlines()) == {b"LoadState=masked", b"ActiveState=inactive"}, "manager")
    port = RC / "pcie@0"
    node = port / "wwan@0"
    root = SLOT.parent / "0002:00:00.0"
    ensure((port / "aspm-no-l0s").read_bytes() == b"" and (node / "qcom,flashless").read_bytes() == b""
           and (node / "compatible").read_bytes() == b"pci17cb,0306\0" and missing(node / "status")
           and (DT / "aliases/alioth-modem").read_bytes() == b"/soc@0/pcie@1c10000/pcie@0/wwan@0\0"
           and (node / "reg").read_bytes() == (0x10000).to_bytes(4, "big") + bytes(16)
           and (root / "of_node").samefile(port) and (SLOT / "of_node").samefile(node), "endpoint_tree")
    ensure([(SLOT / name).read_text().strip() for name in
            ("vendor", "device", "subsystem_vendor", "subsystem_device")] ==
           ["0x17cb", "0x0306", "0x17cb", "0x010c"] and missing(SLOT / "driver"), "pci_slot")
    ensure(all(not name.startswith("alioth_x55_pci.") for name in Path("/proc/cmdline").read_text().split()),
           "controller_override")
    available, = (int(s.split()[1]) for s in Path("/proc/meminfo").read_text().splitlines()
                  if s.startswith("MemAvailable:"))
    ensure(available > 768 * 1024, "free_memory")
