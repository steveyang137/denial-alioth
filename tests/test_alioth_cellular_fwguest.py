"""Keep the X55 firmware lookup replay synthetic, diskless and guest-only."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "cellular/firmware/guest.py"
with mock.patch.object(sys, "path", sys.path.copy()):
    GUEST = runpy.run_path(str(SCRIPT))

START = "PASS virt ARM64 Linux 7.2.0, tmpfs 0700 noswap"
END = "PASS guest module unloaded and staging removed"
POWER_OFF = "reboot: Power down"
CUSTOM = [
    START,
    "PASS empty firmware directory rejected",
    "PASS short ID 38 filename present, canonical request rejected",
    "PASS 0400 synthetic images, sbl1 loader and 17 direct requests",
    "PASS Sahara command switch, 17 repeated reads and multi-chunk transfers",
    "PASS all requests rejected after unlink and unmount",
    END, POWER_OFF,
]
DEFAULT = [START, "PASS staged files invisible without firmware_class.path", END, POWER_OFF]
READ_ONLY = "PASS read-only tmpfs noswap nosuid nodev noexec rejects writes"
WRITABLE = "PASS tmpfs writable again for cleanup"
STOPPED = "PASS startup missing ID 38 ends SBL exchange"
STARTUP_CUSTOM = [
    *CUSTOM[:3],
    READ_ONLY,
    "PASS Kupfer override hides staged files, temporary path read back",
    *CUSTOM[3:5],
    "PASS startup 17 READ_DATA64, 16 PENDING, 1 COMPLETE and boot_status",
    WRITABLE,
    CUSTOM[5],
    "PASS original Kupfer parameter restored and read back",
    STOPPED, END, POWER_OFF,
]
STARTUP_DEFAULT = [START, READ_ONLY, DEFAULT[1], WRITABLE, STOPPED, END, POWER_OFF]


class FirmwareGuest(unittest.TestCase):
    def test_original_packet_code_and_independent_names(self):
        with tempfile.TemporaryDirectory() as temp:
            ext = Path(temp) / "ext"
            GUEST["sources"](ext)
            original = GUEST["SAHARA"].read_text().split("static void sahara_work(", 1)[0]
            self.assertEqual((ext / "sahara.inc").read_text(), original)
            self.assertIn("request_firmware_direct(&s->fw, images[id]", original)
            self.assertIn("static int next_packet(", original)
            for forbidden in ("module_mhi_driver(", "mhi_queue_buf(", "sahara_probe("):
                self.assertNotIn(forbidden, original)
            names = (ext / "names.inc").read_text()
            self.assertEqual(len(names.splitlines()), 17)
            for index, name in ((21, "sbl1.mbn"), (38, "xbl_config.elf"), (16, "efs1.bin"),
                                (17, "efs2.bin"), (20, "efs3.bin"), (34, "mdmddr.mbn")):
                self.assertIn(f'{{ {index}, "{name}" }}', names)
            self.assertNotIn("xbl_cfg.elf", names)
            with mock.patch.dict(GUEST["NAMES"], {"mdmddr.mbn": 33}):
                with self.assertRaisesRegex(ValueError, "firmware table"):
                    GUEST["sources"](Path(temp) / "mismatch")

    def test_startup_uses_full_patched_packet_handler_and_real_status(self):
        with tempfile.TemporaryDirectory() as temp:
            ext = Path(temp) / "ext"
            GUEST["sources"](ext, startup=True)
            patched = (ext / "alioth_sahara.c").read_text()
            protocol = (ext / "sahara.inc").read_text()
            self.assertEqual(protocol, patched.split("static atomic_t boot_aborted", 1)[0])
            self.assertIn("case READ_DATA64:", protocol)
            self.assertIn("s->state = mode ? FINISHED : IDLE;", protocol)
            self.assertIn("sysfs_emit(", protocol)
            self.assertNotIn("EXPORT_SYMBOL", protocol)
            self.assertNotIn("mhi_queue_buf(", protocol)
            self.assertNotIn("sahara_probe(", protocol)
            self.assertIn("-DFWGUEST_STARTUP", (ext / "Kbuild").read_text())
            mask = sum(1 << index for index in GUEST["NAMES"].values())
            self.assertIn(f"requested={mask:016x} ended={mask:016x}", (ext / "fwguest.c").read_text())
            self.assertNotIn("case READ_DATA64:", GUEST["SAHARA"].read_text())
            with mock.patch.dict(GUEST["sources"].__globals__, {"PATCHED_SHA": "0" * 64}):
                with self.assertRaisesRegex(ValueError, "changed input"):
                    GUEST["sources"](Path(temp) / "changed", startup=True)

    def test_no_payloads_drivers_or_publish_action(self):
        spec = [row.split() for row in GUEST["CPIO"].splitlines()]
        self.assertEqual([row[1:3] for row in spec if row[0] == "file"],
                         [["/init", "init"], ["/fwguest.ko", "fwguest.ko"]])
        self.assertEqual([row[1] for row in spec if row[0] == "nod"], ["/dev/console"])
        self.assertFalse({row[0] for row in spec} - {"dir", "file", "nod"})
        module = (SCRIPT.parent / "guest-module.c").read_text()
        for marker in ("#ifndef CONFIG_ARM64", "task_pid_nr(current) != 1",
                       '!of_machine_is_compatible("linux,dummy-virt")'):
            self.assertIn(marker, module)
        result = subprocess.run([sys.executable, "-IB", SCRIPT, "--output", "invalid"],
                                capture_output=True, timeout=10, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("unrecognized arguments", result.stderr)

    def test_boots_only_differ_by_search_path(self):
        command = GUEST["command"]
        with mock.patch.dict(command.__globals__, {"pinned": lambda path, expected: path}):
            kernel = Path("snapshot")
            normal, custom = [command(kernel, "guest.gz", enabled) for enabled in (False, True)]
        self.assertEqual(normal[:-1], custom[:-1])
        self.assertEqual(normal[-2], "-append")
        self.assertNotIn("firmware_class.path", normal[-1])
        self.assertEqual(custom[-1], normal[-1] + " firmware_class.path=/run/alioth-x55")
        self.assertIn("-nodefaults", normal)
        self.assertEqual(normal[normal.index("-nic") + 1], "none")
        self.assertEqual(normal[normal.index("-accel") + 1], "tcg,thread=single")
        self.assertEqual(normal[normal.index("-machine") + 1], "virt,gic-version=3")
        for forbidden in ("-drive", "-blockdev", "-netdev", "-device", "-virtfs", "-fsdev"):
            self.assertNotIn(forbidden, normal)

    def test_log_requires_each_result_once_in_order(self):
        check = GUEST["check_log"]
        for configured, startup, rows in ((False, False, DEFAULT), (True, False, CUSTOM),
                                          (False, True, STARTUP_DEFAULT), (True, True, STARTUP_CUSTOM)):
            good = "\n".join(rows)
            check(good, configured, startup)
            with self.assertRaises(ValueError):
                check(good, not configured, startup)
            with self.assertRaises(ValueError):
                check(good, configured, not startup)
            for line in rows:
                with self.assertRaises(ValueError):
                    check(good.replace(line, ""), configured, startup)
                with self.assertRaises(ValueError):
                    check(good + "\n" + line, configured, startup)
            for fault in ("FAIL", "WARNING:", "Kernel panic", "Call trace:", "Unknown symbol"):
                with self.assertRaises(ValueError):
                    check(good + "\n" + fault, configured, startup)
            with self.assertRaises(ValueError):
                check("\n".join([rows[1], rows[0], *rows[2:]]), configured, startup)


if __name__ == "__main__":
    unittest.main()
