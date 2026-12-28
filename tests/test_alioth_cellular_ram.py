"""Replay the single-file X55M trial with temporary regular files only."""
from contextlib import nullcontext
import fcntl
import hashlib
import os
from pathlib import Path
import runpy
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = runpy.run_path(str(ROOT / "cellular/firmware/bundle.py"))["trial_library"]()
VOLUME = runpy.run_path(str(ROOT / "tests/test_alioth_cellular_oem.py"))["volume"]
MODULES = {"alioth_sahara.ko": b"client", "alioth_x55_pci.ko": b"controller"}
INITIAL = ("sbl=0 amss=0 requested=0000000000000000 ended=0000000000000000 "
           "last=0 unknown=0 error=none\n")


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Handset(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.blocks = {}
        self.opens, self.calls, self.writes, self.records = [], [], [], []
        self.shared_mounts = self.visible = True
        self.sealed = False
        self.masked = b"LoadState=masked\nActiveState=inactive\n"
        self.initial = INITIAL
        self.g = g = {}
        exec(LIBRARY, g)
        self.stop = g["TrialStop"]
        phone = self

        class LocalPath(type(Path())):
            def lstat(self):
                info = super().lstat()
                if self == phone.ram:
                    return SimpleNamespace(st_uid=0, st_mode=info.st_mode)
                return phone.identity(info)

            def samefile(self, other):
                if self == phone.base / "proc/self/ns/mnt":
                    return other == "/proc/1/ns/mnt" and phone.shared_mounts
                if self == phone.base / "proc/1/root" / str(phone.ram)[1:]:
                    return other == phone.ram and phone.visible
                return super().samefile(other)

        def path(value):
            p = LocalPath(value)
            if p.is_absolute() and not p.is_relative_to(self.base):
                return LocalPath(self.base) / p.relative_to("/")
            return p

        self.ram = path(g["FW_ROOT"])
        for name, value in list(g.items()):
            if isinstance(value, Path):
                g[name] = path(value)
        # Override every external operation in this isolated namespace.
        sandbox = SimpleNamespace(**vars(os))
        sandbox.getresuid = lambda: (0, 0, 0)
        sandbox.uname = lambda: SimpleNamespace(machine="aarch64", release="7.2.0")
        sandbox.umask = Mock()
        sandbox.open = self.local_open
        sandbox.fstat = lambda fd: self.identity(os.fstat(fd))
        self.search = g["KUPFER"] + b"\n"
        g.update(Path=path, os=sandbox, sys=SimpleNamespace(
            flags=SimpleNamespace(isolated=True, dont_write_bytecode=True)),
            fcntl=SimpleNamespace(ioctl=self.ioctl, fcntl=fcntl.fcntl, F_GETFL=fcntl.F_GETFL),
            resource=SimpleNamespace(setrlimit=Mock(), RLIMIT_CORE=4),
            subprocess=None, socket=None, ctypes=None, checked_run=self.command,
            SEARCH=SimpleNamespace(read_bytes=lambda: self.search + b"\n", write_bytes=self.switch),
            emit=lambda **record: self.records.append(record), status=lambda p: self.initial,
            watch=lambda directory: nullcontext(directory), observe=Mock())
        self.marker = self.base / "run/alioth-x55-used"
        self.mounts = "tmpfs /run tmpfs rw 0 0\n"
        self.put("proc/self/mounts", self.mounts)
        self.put("proc/meminfo", "MemAvailable: 1234567 kB\n")
        self.put(g["DT"] / "compatible", b"xiaomi,alioth\0qcom,sm8250\0")
        for key, value in {"qcom-battery/present": 1, "qcom-battery/capacity": 67,
                           "qcom-battery/temp": 290, "pm8150b-charger/online": 1,
                           "pm8150b-charger/present": 1, "pm8150b-charger/health": "Good"}.items():
            self.put("sys/class/power_supply/" + key, str(value))
        self.put("sys/class/typec/port0/power_role", "source [sink]")
        self.put("boot/initramfs-linux.img", b"ramdisk")
        self.put(g["CORE_PATH"], b"core")
        self.marker.parent.mkdir(exist_ok=True)
        self.cmd = "androidboot.slot_suffix=_b"
        self.put("proc/cmdline", self.cmd)
        self.put("sys/kernel/notes", g["POWER4_ID"])
        self.put(g["RC"] / "status", b"disabled\0")

        # Simulate the label and geometry interfaces over tiny fake payloads.
        self.assertEqual({k: size >> 20 for k, (_, size) in g["PARTS"].items()},
                         {"mdm1m9kefs1": 8, "mdm1m9kefs2": 8, "mdm1m9kefs3": 8, "mdmddr": 1})
        fat = VOLUME()
        g.update(BOOT_BYTES=512, BOOT_SUM=sha(b"B" * 512), RAMDISK_SUM=sha(b"ramdisk"),
                 CORE_SHA=sha(b"core"), START_MODULES={k: sha(v) for k, v in MODULES.items()},
                 MODEM_BYTES=len(fat), PARTS={k: (name, i * 512) for i, (k, (name, _))
                                             in enumerate(g["PARTS"].items(), 1)})
        self.block("boot_b", b"B" * 512)
        modem = self.block("modem_b", fat)
        with modem.open("rb") as source:
            g["OEM_SET"] = g["inspect_oem"](source, len(fat))["set_sha256"]
        for name, (_, size) in g["PARTS"].items():
            self.block(name, bytes([size // 512]) * size)

    def put(self, name, value):
        path = self.base / name
        self.assertTrue(path.is_relative_to(self.base))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, (bytes, bytearray)) else value.encode())
        return path

    def block(self, label, data):
        index = len(self.blocks) + 1
        path = self.put("dev/mock" + str(index), data)
        link = self.base / "dev/disk/by-partlabel" / label
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(path)
        entry = f"sys/dev/block/8:{index}/"
        self.put(entry + "uevent", f"DEVTYPE=partition\nPARTNAME={label}\nDEVNAME={path.name}\n")
        self.put(entry + "size", str(len(data) // 512))
        self.blocks[path.stat().st_ino] = (label, os.makedev(8, index))
        return path

    def identity(self, info):
        if info.st_ino not in self.blocks:
            return info
        return SimpleNamespace(st_ino=info.st_ino, st_dev=info.st_dev,
                               st_rdev=self.blocks[info.st_ino][1], st_mode=stat.S_IFBLK, st_uid=0)

    def local_open(self, path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            self.assertFalse(Path(path).is_absolute())
        elif path == "/":
            self.assertTrue(flags & os.O_DIRECTORY)
        elif path == "/run/alioth-x55-used":
            self.assertEqual(flags & (os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW),
                             os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW)
            path = self.marker
        else:
            self.assertTrue(Path(path).is_relative_to(self.base))
            if Path(path).parent == self.base / "dev":
                self.assertEqual(flags, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
                self.opens.append(self.blocks[path.stat().st_ino][0])
        return os.open(path, flags, mode, dir_fd=dir_fd)

    def ioctl(self, fd, cmd, arg):
        self.assertEqual((cmd, arg), (0x80081272, bytes(8)))
        return struct.pack("=Q", os.fstat(fd).st_size)

    def trial(self):
        g = self.g
        self.cmd += (" module_blacklist=mhi_pci_generic modprobe.blacklist=mhi_pci_generic"
                     f" firmware_class.path={self.ram} systemd.mask=ModemManager.service"
                     " systemd.mask=dbus-org.freedesktop.ModemManager1.service")
        self.put("proc/cmdline", self.cmd)
        self.put("sys/kernel/notes", g["X55_ID"])
        self.put("sys/module/kernel/parameters/module_blacklist", "mhi_pci_generic\n")
        self.put(g["DT"] / "chosen/denial,x55-boot", b"v1\0")
        self.put(g["RC"] / "status", b"okay\0")
        port, slot = g["RC"] / "pcie@0", g["SLOT"]
        node = port / "wwan@0"
        self.put(port / "aspm-no-l0s", b"")
        self.put(node / "qcom,flashless", b"")
        self.put(node / "compatible", b"pci17cb,0306\0")
        self.put(node / "reg", struct.pack(">5I", 65536, 0, 0, 0, 0))
        self.put(g["DT"] / "aliases/alioth-modem", b"/soc@0/pcie@1c10000/pcie@0/wwan@0\0")
        for device, target in ((slot, node), (slot.parent / "0002:00:00.0", port)):
            device.mkdir(parents=True, exist_ok=True)
            (device / "of_node").symlink_to(target)
        for key, value in {"vendor": "0x17cb", "device": "0x0306", "subsystem_vendor": "0x17cb",
                           "subsystem_device": "0x010c"}.items():
            self.put(slot / key, value)

    def switch(self, data):
        self.assertTrue(self.sealed)
        self.writes.append(data)
        self.search = data
        return len(data)

    def command(self, program, *args, timeout=8):
        # No subprocess is launched. Emulate the effects visible to Python.
        self.calls.append((program, *args))
        if program == "/usr/bin/systemctl":
            self.assertEqual(args[:2], ("show", "--property=LoadState,ActiveState"))
            return self.masked
        if program == "/usr/bin/mount":
            self.assertEqual(args[-1], self.ram)
            options = args[args.index("-o") + 1].split(",")
            self.assertTrue({"noswap", "nosuid", "nodev", "noexec"} <= set(options))
            self.sealed = "remount" in options
            if self.sealed:
                self.assertIn("ro", options)
            else:
                self.assertIn("mode=0700", options)
                options.append("rw")
            self.put("proc/self/mounts", self.mounts + f"tmpfs {self.ram} tmpfs {','.join(options)} 0 0\n")
        elif program == "/usr/bin/umount":
            self.assertEqual(args[-1], self.ram)
            self.ram.rename(self.base / "detached")
            self.ram.mkdir(mode=0o700)
            self.put("proc/self/mounts", self.mounts)
            self.sealed = False
        elif program == "/usr/bin/insmod":
            if args == (self.g["CORE_PATH"],):
                (self.base / "sys/module/mhi").mkdir()
            else:
                self.assertTrue(self.sealed)
                self.assertEqual(self.search, bytes(self.ram))
                self.assertEqual(args[0].read_bytes(), MODULES[args[0].name])
                self.assertEqual(stat.S_IMODE(args[0].stat().st_mode), 0o400)
        else:
            self.fail("unexpected command")
        return b""

    def run_trial(self):
        self.g["run_once"](MODULES)

    def changes(self, function, cases):
        for name, value, reason in cases:
            path = self.base / name
            original = path.read_bytes() if path.exists() else None
            with self.subTest(name=name, reason=reason):
                self.put(path, value)
                try:
                    with self.assertRaisesRegex(self.stop, "^" + reason + "$"):
                        function()
                finally:
                    if original is None:
                        path.unlink()
                    else:
                        path.write_bytes(original)

    def test_daily_inspection_never_opens_private_sources(self):
        result = self.g["inspect_active"]()
        self.assertTrue(result["private_labels_verified"] and result["daily_recovery_verified"])
        self.assertEqual(result["oem"]["set_sha256"], self.g["OEM_SET"])
        self.assertEqual(self.opens, ["boot_b", "modem_b"])
        self.assertFalse(self.calls or self.writes or self.marker.exists())

    def test_daily_identity_recovery_and_power(self):
        g = self.g
        self.changes(g["inspect_active"], [
            (g["DT"] / "compatible", b"other\0xiaomi,alioth\0", "board_slot"),
            ("proc/cmdline", self.cmd + " " + self.cmd, "board_slot"),
            ("sys/kernel/notes", g["POWER4_ID"] + g["X55_ID"], "build_id"),
            (g["RC"] / "status", b"okay\0", "daily_tree"),
            ("sys/class/power_supply/qcom-battery/capacity", "39", "supply"),
            ("sys/class/power_supply/qcom-battery/temp", "400", "supply"),
            ("sys/class/typec/port0/power_role", "[source] sink", "supply"),
            ("sys/class/power_supply/pm8150b-charger/health", "Unknown", "supply"),
            ("dev/mock1", b"x" * 512, "boot_b"),
            ("boot/initramfs-linux.img", b"changed", "ramdisk"),
            ("var/lib/pacman/db.lck", "", "upgrade_active"),
            ("proc/cmdline", self.cmd + " firmware_class.path=/other", "daily_args"),
        ])
        g["os"].getresuid = lambda: (1000, 0, 0)
        with self.assertRaisesRegex(self.stop, "^kernel$"):
            g["inspect_active"]()
        self.assertLessEqual(set(self.opens), {"boot_b"})

    def test_partition_scope_size_and_recheck_on_open(self):
        g = self.g
        for name in ("modem_a", "boot_a", "modemst1", "persist", "../other"):
            with self.assertRaisesRegex(self.stop, "^partition$"):
                g["partition"](name)
        self.changes(g["inspect_active"], [
            ("sys/dev/block/8:1/size", "0", "boot_capacity"),
            ("sys/dev/block/8:2/uevent", "DEVTYPE=partition\nPARTNAME=modem_a\nDEVNAME=mock2\n",
             "partition_label"),
            ("sys/dev/block/8:3/size", "42", "partition_size"),
        ])
        path, identity, size = g["partition"]("modem_b")
        for other, length in ((g["partition"]("boot_b")[1], size), (identity, size + 512)):
            with self.assertRaisesRegex(self.stop, "^block_identity$"):
                with g["open_source"]((path, other, length)):
                    self.fail("identity changed")
        original = g["partition"]
        g["partition"] = lambda label: original("modem_b" if label == "mdmddr" else label)
        with self.assertRaisesRegex(self.stop, "^duplicate_source$"):
            g["inspect_active"]()

    def test_trial_requires_matching_tree_policy_and_masked_services(self):
        self.trial()
        g = self.g
        self.changes(self.run_trial, [
            (g["DT"] / "chosen/denial,x55-boot", b"v2\0", "trial_tree"),
            ("sys/kernel/notes", g["POWER4_ID"], "build_id"),
            ("proc/cmdline", self.cmd.replace("modprobe.blacklist=", "other="), "boot_policy"),
            ("proc/cmdline", self.cmd.replace("systemd.mask=", "bad="), "boot_policy"),
            ("sys/module/kernel/parameters/module_blacklist", "", "boot_policy"),
            ("proc/cmdline", self.cmd + " alioth_x55_pci.alioth_sdx55m=1", "controller_override"),
            (g["RC"] / "pcie@0/wwan@0/status", b"disabled\0", "endpoint_tree"),
            (g["RC"] / "pcie@0/aspm-no-l0s", b"1", "endpoint_tree"),
            (g["SLOT"] / "subsystem_device", "0x010b", "pci_slot"),
            (g["SLOT"] / "driver", "", "pci_slot"),
            ("sys/module/mhi_pci_generic", "", "existing_driver"),
            ("lib/firmware/updates/7.2.0/qcom/sdx55m", "", "fallback_firmware"),
            ("usr/lib/firmware/kupfer/qcom/sdx55m", "", "kupfer_fallback"),
            ("proc/meminfo", "MemAvailable: 786432 kB\n", "free_memory"),
        ])
        self.masked = b"LoadState=masked\nActiveState=active\n"
        with self.assertRaisesRegex(self.stop, "^manager$"):
            self.run_trial()
        self.assertFalse(self.opens or self.writes or self.marker.exists())

    def test_marker_blocks_even_shared_module_loading(self):
        self.trial()
        self.marker.symlink_to(self.base / "missing")
        with self.assertRaises(FileExistsError):
            self.run_trial()
        self.assertTrue(self.marker.is_symlink())
        self.assertTrue(all(c[0] == "/usr/bin/systemctl" for c in self.calls))
        self.assertFalse(self.writes or self.ram.exists())

    def test_ram_requires_initial_namespace_visible_private_tmpfs_and_noswap(self):
        storage = self.g["ram_storage"]
        self.shared_mounts = False
        with self.assertRaisesRegex(self.stop, "^mount_namespace$"), storage():
            self.fail("unexpected staging")
        self.shared_mounts = True
        self.put("proc/self/mounts", self.mounts.replace("tmpfs", "ext4"))
        with self.assertRaisesRegex(self.stop, "^runtime_root$"), storage():
            self.fail("unexpected staging")
        self.put("proc/self/mounts", self.mounts)
        self.assertFalse(self.calls)
        with storage():
            active = (self.base / "proc/self/mounts").read_text()
            self.changes(lambda: self.g["ram_check"](False), [
                ("proc/self/mounts", active.replace("noswap", "swap"), "ram_flags"),
                ("proc/self/mounts", active.replace("tmpfs", "ext4"), "ram_mount"),
                ("proc/self/mounts", active * 2, "ram_mount"),
            ])
            with self.assertRaisesRegex(self.stop, "^ram_flags$"), self.g["search_ram"]():
                self.fail("unsealed search path")
            self.visible = False
            with self.assertRaisesRegex(self.stop, "^ram_visibility$"):
                self.g["ram_check"](False)
        self.assertFalse(self.writes or self.ram.exists())

    def test_search_path_preserves_exact_newlines_and_checks_both_writes(self):
        with self.g["ram_storage"]():
            self.g["seal_ram"]()
            search = self.g["search_ram"]
            for original in (self.g["KUPFER"], self.g["KUPFER"] + b"\n", bytes(self.ram)):
                self.search = original
                self.writes.clear()
                with self.assertRaisesRegex(self.stop, "^aborted$"), search():
                    self.assertEqual(self.search, bytes(self.ram))
                    raise self.stop("aborted")
                self.assertEqual(self.search, original)
                self.assertEqual(self.writes, [] if original == bytes(self.ram) else [bytes(self.ram), original])
            self.search = b"/unknown"
            with self.assertRaisesRegex(self.stop, "^search_path$"), search():
                self.fail("unknown path")
            self.search = self.g["KUPFER"]
            self.g["SEARCH"].write_bytes = lambda v: None
            with self.assertRaisesRegex(self.stop, "^path_switch$"), search():
                self.fail("switch failed")
            self.g["SEARCH"].write_bytes = lambda v: self.switch(v) if v == bytes(self.ram) else None
            with self.assertRaisesRegex(self.stop, "^path_restore$"), search():
                self.assertEqual(self.search, bytes(self.ram))
        self.assertFalse(self.ram.exists())

    def test_changed_oem_stops_before_private_copy(self):
        self.trial()
        self.g["OEM_SET"] = "0" * 64
        with self.assertRaisesRegex(self.stop, "^changed_oem$"):
            self.run_trial()
        self.assertEqual(self.opens, ["boot_b", "modem_b"])
        self.assertFalse(self.writes or self.ram.exists())
        self.assertTrue(self.marker.exists())
        self.g["observe"].assert_not_called()

    def test_short_copy_unwinds_before_sealing(self):
        self.trial()
        self.g["os"].sendfile = Mock(return_value=0)
        with self.assertRaisesRegex(self.stop, "^short_copy$"):
            self.run_trial()
        self.g["os"].sendfile.assert_called_once()
        self.assertEqual(self.opens, ["boot_b", "modem_b", "mdm1m9kefs1"])
        self.assertFalse(self.writes or self.ram.exists())
        self.assertTrue(self.marker.exists())

    def test_partial_copy_resumes_exactly_and_checks_target_permissions(self):
        data = bytes(range(251)) * 4300
        requests = []

        def partial(target, source, offset, count):
            self.assertLessEqual(count, 1 << 20)
            requests.append((offset, count))
            return os.sendfile(target, source, offset, min(count, 123456))

        self.g["os"].sendfile = partial
        target = self.base / "copy"
        with self.put("sample", data).open("rb") as src, target.open("xb") as out:
            os.fchmod(out.fileno(), 0o400)
            self.g["copy_exact"](src.fileno(), out.fileno(), len(data))
            self.assertEqual(src.tell(), 0)
            self.assertEqual(requests[0], (0, 1 << 20))
            self.assertEqual(requests[1][0], 123456)
            self.assertEqual(target.read_bytes(), data)
            os.fchmod(out.fileno(), 0o600)
            out.seek(0)
            with self.assertRaisesRegex(self.stop, "^copy_size$"):
                self.g["copy_exact"](src.fileno(), out.fileno(), len(data))

    def test_module_integrity_before_and_after_staging(self):
        self.trial()
        with self.assertRaisesRegex(self.stop, "^module_set$"):
            self.g["run_once"]({**MODULES, "extra.ko": b""})
        with self.assertRaisesRegex(self.stop, "^module_integrity$"):
            self.g["run_once"]({**MODULES, "alioth_sahara.ko": b"wrong"})
        self.assertFalse(self.marker.exists())
        seal = self.g["seal_ram"]

        def replace_then_seal():
            name = self.ram / "alioth_sahara.ko"
            name.unlink()
            name.write_bytes(b"changed")
            seal()

        self.g["seal_ram"] = replace_then_seal
        with self.assertRaisesRegex(self.stop, "^module_integrity$"):
            self.run_trial()
        self.assertFalse(self.ram.exists() or self.writes)
        self.g["observe"].assert_not_called()

    def test_client_already_busy_prevents_opt_in(self):
        self.trial()
        original = self.search
        self.initial = INITIAL.replace("sbl=0", "sbl=1")
        with self.assertRaisesRegex(self.stop, "^sahara_busy$"):
            self.run_trial()
        self.assertFalse(any("alioth_sdx55m=1" in c for c in self.calls))
        self.assertEqual(self.writes, [bytes(self.ram), original])
        self.assertFalse(self.ram.exists())

    def test_binding_changes_while_loading_client(self):
        self.trial()

        def late_bind(path):
            self.put(self.g["SLOT"] / "driver", "")
            return INITIAL

        self.g["status"] = late_bind
        with self.assertRaisesRegex(self.stop, "^binding_changed$"):
            self.run_trial()
        self.assertFalse(any("alioth_sdx55m=1" in c for c in self.calls))
        self.assertEqual(self.search, self.g["KUPFER"] + b"\n")
        self.assertFalse(self.ram.exists())

    def test_interrupted_start_restores_and_keeps_marker(self):
        self.trial()
        original = self.search
        (self.base / "sys/module/mhi").mkdir()
        self.g["observe"].side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_trial()
        self.assertEqual(self.search, original)
        self.assertFalse(self.ram.exists())
        self.assertTrue(self.marker.exists())
        self.assertFalse(any(self.g["CORE_PATH"] in c for c in self.calls))
        with self.assertRaises(FileExistsError):
            self.run_trial()
        self.g["observe"].assert_called_once()

    def test_one_complete_trial(self):
        self.trial()
        original = self.search
        self.run_trial()
        self.assertEqual(self.writes, [bytes(self.ram), original])
        self.assertEqual(self.search, original)
        self.assertEqual(self.opens, ["boot_b", "modem_b", *self.g["PARTS"]])
        self.assertEqual([r["phase"] for r in self.records], ["gates", "sealed", "opt_in", "clean"])
        self.assertEqual([c[1:] for c in self.calls if c[0].endswith("/insmod")],
                         [(self.g["CORE_PATH"],), (self.ram / "alioth_sahara.ko",),
                          (self.ram / "alioth_x55_pci.ko", "alioth_sdx55m=1")])
        self.g["observe"].assert_called_once()
        self.assertFalse(self.ram.exists())
        files = self.base / "detached" / self.g["FW_SUB"]
        self.assertEqual(set(os.listdir(files)), self.g["IMAGE_IDS"].keys())
        for file in files.iterdir():
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o400)
        for name, (filename, size) in self.g["PARTS"].items():
            self.assertEqual((files / filename).read_bytes(), bytes([size // 512]) * size)
            self.assertNotIn(filename, str(self.records))
        self.assertEqual(stat.S_IMODE(self.marker.stat().st_mode), 0o400)
        with self.assertRaises(FileExistsError):
            self.run_trial()
        self.g["observe"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
