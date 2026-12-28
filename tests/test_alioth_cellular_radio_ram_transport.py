"""Exercise the separate RAM candidate with a synthetic MHI peer and service."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
HANDOFF = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_handoff.py")))
TRANSPORT = HANDOFF["TRANSPORT"]
FLAGS = tuple("test-ram-transport.c" if f == "test-pr-transport.c" else f for f in TRANSPORT["FLAGS"])
EXPECTED = (TRANSPORT["EXPECTED"].replace("instance 3 version 1", "wire word 3")
            + HANDOFF["EXPECTED_DELIVERED"] + """\
PASS both RAM transfers, same-port readback and late packets
PASS arrivals, queue, handoff, stale, owner checks and source comparison
PASS exact names, permitted reply types and 1020-byte incoming blocks
PASS byte-exact round trips through the transport and RAM service
""")


class RamTransport(unittest.TestCase):
    def pairs(self, work):
        lib = {}
        exec("\n".join((RADIO / f).read_text() for f in ("pr_service.py", "ram_service.py")), lib)
        service = lib["RamService"](None, {})
        self.addCleanup(service.close)
        lines = []

        def literal(data):
            return "(const u8[]){" + ",".join(map(str, data)) + "}" if data else "NULL"

        def pair(incoming):
            replies = service.handle(1, incoming, len(lines) * 0.001)
            self.assertIn(len(replies), (1, 2))
            done = replies[-1] == b""
            out = replies[0]
            lines.append(f"paired({literal(incoming)}, {len(incoming)}, {literal(out)}, "
                         f"{len(out)}, {int(done)});")
            return out, done

        for path, length in ((b"/readwrite/mcfg.tmp", 5127), (b"/readwrite/server_check.txt", 2040)):
            content = bytes((i * 21 + 11) % 256 for i in range(length))
            header = path + b"\0octet\0blksize\0" b"7680\0wsize\0" b"10\0tsize\0"
            out, done = pair(b"\0\2" + header + str(length).encode() + b"\0")
            self.assertFalse(done)
            self.assertIn(b"blksize\0" b"1020\0wsize\0" b"1\0", out)
            for i in range(length // 1020 + 1):
                block = (i + 1).to_bytes(2, "big")
                out, done = pair(b"\0\3" + block + content[i * 1020:(i + 1) * 1020])
                self.assertEqual(out, b"\0\4" + block)
                self.assertEqual(done, i == length // 1020)
            out, done = pair(b"\0\1" + header + b"0\0")
            self.assertFalse(done)
            self.assertIn(b"tsize\0" + str(length).encode() + b"\0", out)
            self.assertEqual(pair(b"\0\4\0\0"), (b"\0\3\0\1" + content, False))
            self.assertEqual(pair(b"\0\4\0\1"), (b"", True))
        self.assertEqual(service.summary()["active"], 0)
        self.assertEqual(service.summary()["data_bytes"], 0)
        self.assertEqual(service.summary()["ram_mcfg_read"], 1)
        self.assertEqual(service.summary()["ram_check_read"], 1)
        (work / "paired.inc").write_text("\n".join(lines) + "\n")

    def stage(self, work):
        with patch.object(sys, "path", sys.path.copy()):
            build = runpy.run_path(str(RADIO / "build_ram.py"))
        build["ram_sources"](work)
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            panel = TRANSPORT["RadioPrTransport"]().stage(fixture)
            shutil.copyfile(fixture / "fixture.inc", work / "fixture.inc")
        src = (work / "alioth_ipcr.c").read_text()
        self.assertIn("__ATTR(file_stats, 0400, file_stats_show, NULL)", src)
        self.assertIn("__ATTR(configuration, 0600, configuration_show, configuration_store)", src)
        self.assertEqual(src.count("&driver_attr_file_stats.attr,"), 1)
        callbacks = src[src.index("#define RADIO_RX"):src.index("static struct driver_attribute")]
        callbacks += src[src.index("static int radio_probe("):
                         src.index("static const struct mhi_device_id radio_channels")]
        (work / "callbacks.inc").write_text(callbacks)
        # Only the expected announcement changes in the pre-existing peer.
        peer = (RADIO / "test-pr-transport.c").read_text()
        self.assertEqual(peer.count("4096, 0x301,"), 1)
        peer = peer.replace("4096, 0x301,", "4096, 3,").replace("instance 3 version 1", "wire word 3")
        (work / "test-pr-transport.c").write_text(peer)
        for name in ("test-pr-handoff.c", "test-ram-transport.c"):
            shutil.copyfile(RADIO / name, work / name)
        self.pairs(work)
        return panel

    def test_host_ram_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=30)
            self.assertEqual(subprocess.check_output([work / "replay"], cwd=work,
                                                     text=True, timeout=10), EXPECTED)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_ram_transport(self):
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                work = Path(tmp)
                panel = self.stage(work)
                panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                                "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *FLAGS)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./replay > result")
                self.assertEqual((work / "result").read_text(), EXPECTED)


if __name__ == "__main__":
    unittest.main()
