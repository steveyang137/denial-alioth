"""The RAM trial's aggregate counters cannot distinguish three simulated stalls."""
import errno
from pathlib import Path
import runpy
import struct
import unittest


RADIO = Path(__file__).resolve().parents[1] / "cellular/radio"
LIB = compile(runpy.run_path(str(RADIO / "bundle_ram.py"))["ram_library"](), "ram-v1", "exec")
# Invented lengths yield 1, 2, 3, 4, 4 and 11 DATA packets with 7680-byte blocks.
FILES = {str(i): (n,) for i, n in enumerate((1000, 9000, 16500, 25000, 26714, 82000))}
RRQ = b"\0\1/readonly/firmware/image/modem_pr/"
OPTIONS = b"blksize\0" b"7680\0wsize\0" b"4\0"


class Transport:
    """Fake clock and configuration writes. Model one token reused after release."""
    O_WRONLY = O_CLOEXEC = O_NOFOLLOW = 0

    def __init__(self, cause, resume_ms):
        self.cause, self.resume_ms = cause, resume_ms
        self.ms = self.unconfirmed = 0
        self.prefix = b""
        self.data = []
        self.blocked = set()
        self.retry = None

    def monotonic(self):
        return self.ms / 1000

    def sleep(self, seconds):
        self.ms += round(seconds * 1000)

    def open(self, path, flags):
        return 1

    def close(self, fd):
        pass

    def write(self, fd, wire):
        part = bytes.fromhex(wire.decode("ascii"))
        token, action, offset = struct.unpack_from("<BBH", part)
        if token != 1 or offset != len(self.prefix):
            raise AssertionError("unexpected token or fragment offset")
        if action == 0:
            self.unconfirmed = 0
        elif action == 1:
            self.prefix += part[4:]
        else:
            op, block = struct.unpack_from(">HH", self.prefix or part[4:])
            # OACK counts as frame 1. DATA4 requests QRTR confirmation.
            # In the two injected error cases it is confirmed immediately.
            if self.unconfirmed == 10 or (op == 3 and block == 10 and self.cause != "flow"):
                self.blocked.add((self.unconfirmed, block, offset))
                if self.retry is not None and self.retry != wire:
                    raise AssertionError("changed fragment on retry")
                self.retry = wire
                if self.cause != "flow" or self.ms < self.resume_ms:
                    code = errno.EBUSY if self.cause == "lock" else errno.EAGAIN
                    raise OSError(code, self.cause)
                self.unconfirmed = 0
            self.prefix = b""
            self.unconfirmed += 1
            if op == 3:
                self.data.append(block)
                if block == 4 and self.cause != "flow":
                    self.unconfirmed = 0
        return len(wire)


class FlowReplay(unittest.TestCase):
    def replay(self, cause, resume_ms=852):
        env = {}
        exec(LIB, env)
        port = Transport(cause, resume_ms)
        env.update(os=port, time=port, pr_read=lambda reader, files, key, start, n: bytes(n))
        service = env["RamService"](None, FILES)
        self.addCleanup(service.close)

        def exchange(request):
            for packet in service.handle(1, request, port.monotonic()):
                env["pr_send"](1, packet)

        def ack(block):
            exchange(struct.pack(">HH", 4, block))

        exchange(b"\0\2/readwrite/server_check.txt\0octet\0")
        exchange(b"\0\3\0\1x")
        for _ in range(2):
            exchange(b"\0\1/readwrite/other\0octet\0")
        exchange(RRQ + b"0\0octet\0tsize\0" b"0\0")
        exchange(b"\x00\x05\x00\x09\x00")  # end size query
        for key, (size,) in FILES.items():
            exchange(RRQ + key.encode() + b"\0octet\0" + OPTIONS)
            ack(0)
            if size // 7680 < 4:
                ack(size // 7680 + 1)

        # ACK8 generates DATA9–11 together, before the first write of DATA9.
        ack(4)
        if cause == "flow" and resume_ms < 850:
            ack(8)
            ack(11)
        else:
            with self.assertRaisesRegex(env["TrialStop"], "^configuration_flow$"):
                ack(8)
        self.assertEqual(port.blocked, {(10 if cause == "flow" else 5, 10, 6000)})
        return port, service.summary()

    def test_late_resume_mhi_eagain_and_lock_busy_have_identical_reports(self):
        reports = []
        for cause in ("flow", "mhi", "lock"):
            with self.subTest(cause=cause):
                port, report = self.replay(cause)
                self.assertEqual((port.ms, len(port.data), len(port.prefix)), (850, 23, 6000))
                self.assertEqual(port.data[-9:], list(range(1, 10)))
                expected = dict(rrq=7, ram_denied=2, ram_check_written=1, pr_opened=7,
                                completed=5, stat_done=1, active=1, replayed=0,
                                data_packets=25, data_bytes=160214)
                self.assertEqual({k: report[k] for k in expected}, expected)
                reports.append(report)
        self.assertEqual(reports, [reports[0]] * 3)

    def test_resume_at_848_ms_retries_only_the_pending_fragment(self):
        port, report = self.replay("flow", 848)
        self.assertEqual((port.ms, len(port.data), port.prefix), (848, 25, b""))
        self.assertEqual(port.data[-11:], list(range(1, 12)))
        self.assertEqual((report["completed"], report["active"], report["replayed"]), (6, 0, 0))
        self.assertEqual((report["data_packets"], report["data_bytes"]), (25, 160214))


if __name__ == "__main__":
    unittest.main()
