"""Synthetic file-service replays for the RAM and flow trials.

Matching aggregate counts cannot establish the handset's actual packet order.
All sizes, payloads, request sequences and peer timing here are constructed.
"""
import errno
import json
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
FLOW = compile(runpy.run_path(str(RADIO / "bundle_flow.py"))["flow_library"](), "flow-v1", "exec")
FIXTURE = Path(__file__).with_name("fixtures") / "k40-x55-radio-flow.json"
MCFG = b"/readwrite/mcfg.tmp\0octet\0"
SIZE = b"tsize\0" b"0\0"
END_STAT = b"\x00\x05\x00\x09\x00"


def ack(block):
    return struct.pack(">HH", 4, block)


def data(block, payload):
    return struct.pack(">HH", 3, block) + payload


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


class FilePeer:
    """Exercise the flow bundle's service with simulated transport counters."""
    def __init__(self):
        env = {}
        exec(FLOW, env)
        env["pr_read"] = lambda reader, files, key, start, n: bytes(n)
        # One seven-block transfer, five nine-block transfers, then two small reads.
        files = {"a": (6 * 7680 + 2111,), "b": (8 * 7680 + 2111,), "c": (32,)}
        self.service = env["RamService"](None, files)
        self.obj = self.service.objects["ram_mcfg"]
        self.now = 3.7
        self.unconfirmed = 0
        self.counts = dict.fromkeys(env["FLOW_FIELDS"], 0)
        self.counts["foreign"] = 0
        for op in ("rrq", "wrq"):
            self.counts.update({op + "_" + field: 0 for field in (*env["RAM_FIELDS"], "pending")})

    def exchange(self, request):
        if request[:2] in (b"\0\1", b"\0\2"):
            op = "rrq" if request[1] == 1 else "wrq"
            for field in ("in", "queued", "delivered"):
                self.counts[op + "_" + field] += 1
            if request[2:].startswith(MCFG):
                self.counts[op + "_mcfg"] += 1
            if request[2:].startswith(b"/readwrite/server_check.txt\0"):
                self.counts[op + "_check"] += 1
        replies = self.service.handle(1, request, self.now)
        for packet in replies:
            if not packet:  # token release
                self.unconfirmed = 0
                continue
            self.counts["tx_queued"] += 1
            self.counts["tx_data_queued"] += packet[:2] == b"\0\3"
            self.unconfirmed += 1
            if self.unconfirmed == 5:
                self.counts["confirm_requested"] += 1
            if self.unconfirmed == 6:  # simulate a control RESUME one frame later
                self.counts["resume_control"] += 1
                self.unconfirmed = 0
        return replies

    def stat(self, request):
        answer = self.exchange(request + SIZE)
        if answer[0][:2] != b"\0\6" or self.exchange(END_STAT) != [b""]:
            raise AssertionError("expected a size-only query")
        return answer

    def read_stock(self, key, negotiate=True):
        request = RRQ + key + b"\0octet\0"
        if negotiate:
            if self.exchange(request + OPTIONS) != [b"\0\6" + OPTIONS]:
                raise AssertionError("expected negotiated read options")
            batch = self.exchange(ack(0))
        else:
            batch = self.exchange(request)
        for _ in range(3):  # at most nine blocks in windows of four
            if not batch or any(p[:2] != b"\0\3" for p in batch):
                raise AssertionError("expected a DATA window")
            batch = self.exchange(ack(int.from_bytes(batch[-1][2:4], "big")))
            if batch == [b""]:
                return
        raise AssertionError("stock read did not finish")


class FlowSnapshots(unittest.TestCase):
    def peer(self):
        peer = FilePeer()
        self.addCleanup(peer.service.close)
        return peer

    def test_six_synthetic_sequences_match_all_four_counter_snapshots(self):
        reports = json.loads(FIXTURE.read_text())["reports"]
        snapshots = {row["ms"]: row for row in reports if row["phase"] == "pr"}

        def check(peer, ms, expired):
            peer.now = ms / 1000
            self.assertEqual(peer.service.expire(peer.now), expired)
            expected = {k: v for k, v in snapshots[ms].items() if type(v) is int and k != "ms"}
            self.assertEqual(len(expected), 52)
            self.assertEqual({**peer.counts, **peer.service.summary()}, expected)

        # Three replies can be split between ACKs for incoming DATA and
        # optional OACKs for the two small stock reads. Only write 1 finishes.
        for first, second, oacks in ((1, 0, 2), (1, 1, 1), (1, 2, 0),
                                     (2, 0, 1), (2, 1, 0), (3, 0, 0)):
            with self.subTest(first=first, second=second, oacks=oacks):
                peer = self.peer()
                send = peer.exchange
                send(b"\0\2/readwrite/server_check.txt\0octet\0")
                send(data(1, b"x"))
                for _ in range(2):
                    send(b"\0\1/readwrite/other\0octet\0")
                peer.stat(RRQ + b"a\0octet\0")
                peer.read_stock(b"a")
                for _ in range(5):
                    peer.read_stock(b"b")
                check(peer, 4019, [])
                check(peer, 6026, [])

                peer.now = 13
                self.assertEqual(send(b"\0\1" + MCFG)[0][:4], b"\0\5\0\1")
                for i in range(2):
                    peer.stat(RRQ + b"c\0octet\0")
                    peer.read_stock(b"c", negotiate=i < oacks)
                send(b"\0\2" + MCFG)
                for i in range(1, first):
                    self.assertEqual(send(data(i, bytes(512))), [ack(i)])
                self.assertEqual(send(data(first, b"x")), [ack(first), b""])
                peer.stat(b"\0\1" + MCFG)
                send(b"\0\2" + MCFG)
                self.assertIsNone(peer.obj.size)
                for i in range(1, second + 1):
                    self.assertEqual(send(data(i, b"x" * 512)), [ack(i)])
                check(peer, 14051, [])
                check(peer, 16070, [1])
                self.assertIsNone(peer.obj.size)
                self.assertFalse(any(peer.obj.buffer))

    def test_completed_replacements_allow_stat_and_full_readback(self):
        peer = self.peer()
        send = peer.exchange
        self.assertEqual(send(b"\0\1" + MCFG)[0][:4], b"\0\5\0\1")
        # Include a full final block which needs an empty terminating DATA.
        for payload in (b"ab", b"x" * 1020, b"y" * 2040 + b"end"):
            size = str(len(payload)).encode()
            self.assertEqual(send(b"\0\2" + MCFG + OPTIONS + SIZE),
                             [b"\0\6blksize\0" b"1020\0wsize\0" b"1\0"])
            self.assertIsNone(peer.obj.size)
            for i, offset in enumerate(range(0, len(payload) + 1, 1020), 1):
                block = payload[offset:offset + 1020]
                expected = [ack(i)] + ([b""] if len(block) < 1020 else [])
                self.assertEqual(send(data(i, block)), expected)
            self.assertEqual(peer.stat(b"\0\1" + MCFG), [b"\0\6tsize\0" + size + b"\0"])
            opts = b"blksize\0" b"512\0rsize\0"
            self.assertEqual(send(b"\0\1" + MCFG + opts + b"131072\0"),
                             [b"\0\6" + opts + size + b"\0"])
            for i, offset in enumerate(range(0, len(payload) + 1, 512), 1):
                self.assertEqual(send(ack(i - 1)), [data(i, payload[offset:offset + 512])])
            self.assertEqual(send(ack(i)), [b""])
        report = peer.service.summary()
        success = ("ram_mcfg_written", "ram_stat_done", "ram_mcfg_read")
        self.assertEqual(tuple(report[key] for key in success), (3, 3, 3))
        for field in ("expired", "ram_aborted", "invalid", "ram_replayed", "active"):
            self.assertEqual(report[field], 0)
        peer.service.close()
        self.assertFalse(any(peer.obj.buffer))


if __name__ == "__main__":
    unittest.main()
