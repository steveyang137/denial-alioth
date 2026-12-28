"""Replay the isolated X55M reader with synthetic metadata and payloads only."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
from pathlib import Path
import runpy
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "cellular/radio/pr_service.py"
ROOT = b"/readonly/firmware/image/modem_pr/"
KEY = "so/test-0.mbn"
PATH = ROOT + KEY.encode()


def rrq(*options, path=PATH, mode=b"octet"):
    return b"\x00\x01" + b"\x00".join((path, mode, *options, b""))


def ack(number):
    return b"\x00\x04" + number.to_bytes(2, "big")


def data(number, payload):
    return b"\x00\x03" + number.to_bytes(2, "big") + payload


class PrServiceTest(unittest.TestCase):
    def setUp(self):
        self.payload = bytes(range(256)) * 151
        self.files = {KEY: (len(self.payload),), "so/empty.txt": (0,)}
        self.reader = object()
        self.calls = []
        self.failure = None

        def pr_read(reader, files, path, offset, count):
            self.assertIs(reader, self.reader)
            self.assertIs(files, self.files)
            self.assertIn(path, (KEY, "so/empty.txt"))
            self.assertTrue(0 <= offset <= offset + count <= files[path][0])
            self.calls.append((path, offset, count))
            if isinstance(self.failure, Exception):
                raise self.failure
            if self.failure is not None:
                return self.failure
            return self.payload[offset:offset + count]

        code = runpy.run_path(str(SOURCE), init_globals={"pr_read": pr_read})
        self.create_service = code["PrService"]
        self.service = self.create_service(self.reader, self.files)
        self.send = self.service.handle

    def refusal(self, packet, code, session=1, now=0):
        reply, release = self.send(session, packet, now)
        self.assertEqual(reply[:4], b"\x00\x05" + code.to_bytes(2, "big"))
        self.assertTrue(5 <= len(reply) <= 128 and reply.endswith(b"\x00"))
        self.assertNotIn(KEY.encode(), reply)
        if len(packet) > 8:
            self.assertNotIn(packet[2:], reply)
        self.assertEqual(release, b"")
        return reply

    def test_all_four_prefixes_ascii_case_and_stat_cancellation(self):
        for prefix in (ROOT, b"/readonly/firmware/modem_pr/",
                       b"/readonly/vendor/firmware_mnt/image/modem_pr/",
                       b"/readonly/vendor/firmware/modem_pr/"):
            packet = rrq(b"BLKSize", b"7680", b"timeoutms", b"1000", b"tsize", b"0",
                         b"wsize", b"10", path=prefix.upper() + KEY.upper().encode(), mode=b"Octet")
            expected = b"\x00\x06blksize\x007680\x00timeoutms\x001000\x00tsize\x0038656\x00wsize\x004\x00"
            self.assertEqual(self.send(1, packet, 0), [expected])
            self.assertEqual(self.send(1, b"\x00\x05\x00\x09End of transfer\x00", 0), [b""])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.service.summary(), dict(rrq=4, pr_opened=4, missing=0, denied=0,
                         invalid=0, data_packets=0, data_bytes=0, completed=0, stat_done=4,
                         cancelled=0, expired=0, replayed=0, active=0))

    def test_read_only_and_exact_prefix_before_any_lookup(self):
        self.refusal(b"\x00\x02" + rrq()[2:], 2)
        for name in (b"/readwrite/modem_pr/so/test-0.mbn", b"/readonly/firmware/image/test",
                     b"/readonly/firmware/modem_pr2/so/test-0.mbn", PATH[1:], b"/" + PATH, ROOT,
                     ROOT + b"../x", ROOT + b"so/../x", ROOT + b"so//x", ROOT + b"so/./x",
                     ROOT + b"so/x/", ROOT + b"so\\x", ROOT + b"%2F", ROOT + b"\xff", PATH + b"\n"):
            self.refusal(rrq(path=name), 2)
        self.refusal(rrq(path=ROOT + b"so/other.mbn"), 1)
        self.assertEqual(self.service.summary()["missing"], 1)
        self.assertEqual(self.service.summary()["denied"], 16)
        self.assertEqual(self.service.summary()["pr_opened"], 0)
        self.assertEqual(self.calls, [])

    def test_plain_rrq_default_512_retransmit_and_short_tail(self):
        expected = [data(1, self.payload[:512])]
        self.assertEqual(self.send(1, rrq(), 0), expected)
        self.assertEqual(self.send(1, rrq(), 0.1), expected)
        for block in range(1, 76):
            self.assertEqual(self.send(1, ack(block), 0.2),
                             [data(block + 1, self.payload[block * 512:(block + 1) * 512])])
        self.assertEqual(self.send(1, ack(76), 0.3), [b""])
        self.assertEqual(self.calls, [(KEY, 0, len(self.payload))])
        counts = self.service.summary()
        self.assertEqual((counts["pr_opened"], counts["replayed"], counts["completed"]), (1, 1, 1))
        self.assertEqual(counts["data_bytes"], len(self.payload) + 512)
        self.assertEqual(counts["data_packets"], 77)
        self.assertEqual(self.send(2, rrq(path=ROOT + b"so/empty.txt"), 1), [data(1, b"")])
        self.assertEqual(self.send(2, ack(1), 1), [b""])

    def test_seek_range_stops_at_exact_block_and_eof(self):
        query = rrq(b"seek", b"17", b"rsize", b"16", b"blksize", b"8", b"wsize", b"3")
        expected = b"\x00\x06seek\x0017\x00rsize\x0016\x00blksize\x008\x00wsize\x003\x00"
        self.assertEqual(self.send(2, query, 0), [expected])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.send(2, ack(0), 0), [data(1, self.payload[17:25]),
                         data(2, self.payload[25:33]), data(3, b"")])
        self.assertEqual(self.send(2, ack(3), 0), [b""])
        self.send(2, rrq(b"seek", b"38604", b"rsize", b"52"), 1)
        self.assertEqual(self.send(2, ack(0), 1), [data(1, self.payload[-52:])])
        self.assertEqual(self.send(2, ack(1), 1), [b""])
        self.send(2, rrq(b"seek", b"38656"), 2)
        self.assertEqual(self.send(2, ack(0), 2), [data(1, b"")])
        self.assertEqual(self.send(2, ack(1), 2), [b""])
        self.assertEqual(self.calls, [(KEY, 17, 16), (KEY, 38604, 52), (KEY, 38656, 0)])

    def test_maximum_batch_partial_cumulative_and_stale_ack(self):
        packet = rrq(b"blksize", b"65464", b"windowsize", b"65535")
        expected = [b"\x00\x06blksize\x008192\x00windowsize\x004\x00"]
        self.assertEqual(self.send(8, packet, 0), expected)
        self.assertEqual(self.send(8, packet, 0), expected)
        blocks = [data(i + 1, self.payload[i * 8192:(i + 1) * 8192]) for i in range(5)]
        self.assertEqual(self.send(8, ack(0), 0), blocks[:4])
        self.assertEqual(self.send(8, ack(0), 0), blocks[:4])
        self.assertEqual(self.send(8, ack(2), 0), blocks[2:])
        self.assertEqual(self.send(8, ack(1), 0), [])
        self.assertEqual(self.send(8, ack(5), 0), [b""])
        self.assertEqual(self.calls, [(KEY, 0, len(self.payload))])
        self.assertEqual(self.service.summary()["replayed"], 2)
        self.assertEqual(self.service.summary()["active"], 0)

    def test_duplicate_limit_timeout_and_token_reuse(self):
        query = rrq(b"timeoutms", b"1000")
        for session in range(1, 9):
            self.send(session, query, 10 + session / 10)
        self.assertEqual(self.service.summary()["active"], 8)
        for _ in range(3):
            self.assertEqual(self.send(1, query, 12), [b"\x00\x06timeoutms\x001000\x00"])
        self.refusal(query, 4, 1, 12)
        self.assertEqual(self.send(2, ack(0), 12), [data(1, self.payload[:512])])
        self.assertEqual(self.service.expire(13.5), [3, 4, 5])
        self.assertEqual(self.send(6, ack(0), 14), [b""])
        self.assertEqual(self.service.expire(14), [7, 8])
        self.assertEqual(self.service.expire(15), [2])
        self.assertEqual(self.service.expire(15), [])
        self.assertEqual(self.service.summary()["expired"], 7)
        self.assertEqual(self.service.summary()["active"], 0)
        self.assertEqual(self.send(6, rrq(), 16), [data(1, self.payload[:512])])
        self.assertEqual(self.send(6, b"\x00\x05\x00\x01", 16), [b""])

    def test_error_is_local_to_token_and_opaque(self):
        captured = io.StringIO()
        with redirect_stdout(captured), redirect_stderr(captured):
            self.send(1, rrq(), 0)
            self.send(2, rrq(b"tsize", b"0"), 0)
            for session, code in ((1, 9), (2, 1), (3, 8)):
                packet = b"\x00\x05\x00" + bytes([code]) + b"private" + PATH + b"\x00"
                self.assertEqual(self.send(session, packet, 0), [b""])
        self.assertEqual(captured.getvalue(), "")
        summary = self.service.summary()
        self.assertEqual((summary["cancelled"], summary["stat_done"]), (3, 0))
        self.assertTrue(all(type(value) is int and value >= 0 for value in summary.values()))
        summary["cancelled"] = -1
        self.assertEqual(self.service.summary()["cancelled"], 3)

    def test_malformed_and_unexpected_packets(self):
        for packet in (b"", b"\0", b"\0\1", rrq()[:-1], rrq(mode=b"netascii"),
                       rrq(b"x", b"0" * 512), ack(0)[:-1], ack(0) + b"\x00",
                       b"\x00\x05\x00", data(5, b"test"), b"\x00\x06"):
            self.refusal(packet, 4)
        self.refusal(ack(0), 5)
        self.send(1, rrq(b"tsize", b"0"), 0)
        self.refusal(ack(1), 4)
        self.send(1, rrq(b"tsize", b"0"), 0)
        self.refusal(rrq(), 5)
        self.assertEqual(self.calls, [])

    def test_option_bounds_duplicate_and_unknown_options(self):
        for options in ((b"tsize",), (b"seek", b""), (b"seek", b"38657"), (b"seek", b"-1"),
                        (b"blksize", b"7"), (b"blksize", b"65465"), (b"tsize", b"1"),
                        (b"wsize", b"0"), (b"wsize", b"65536"), (b"timeoutms", b"0"),
                        (b"timeoutms", b"255001"), (b"rsize", b"0"), (b"rsize", b"1.0"),
                        (b"rsize", b"38657"), (b"rsize", b"10", b"seek", b"38647"),
                        (b"seek", b"1", b"SEEK", b"2"), (b"windowsize", b"1", b"wsize", b"2")):
            self.refusal(rrq(*options), 8)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.send(1, rrq(b"unused", b"x", b"seek", b"7"), 0),
                         [b"\x00\x06seek\x007\x00"])
        self.assertEqual(self.send(2, rrq(b"unused", b"x"), 0), [data(1, self.payload[:512])])

    def test_no_block_number_wrap_or_size_overflow(self):
        self.files[KEY] = (4 << 20,)
        self.refusal(rrq(b"blksize", b"8"), 8)
        self.refusal(rrq(b"blksize", b"8", b"rsize", b"524280"), 8)
        self.send(1, rrq(b"blksize", b"8", b"rsize", b"524279"), 0)
        self.files[KEY] = ((4 << 20) + 1,)
        with self.assertRaises(ValueError):
            self.send(2, rrq(), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.service.summary()["active"], 0)

    def test_integrity_failure_is_fatal_no_other_session_survives(self):
        for failure in (ValueError("private"), OSError("private"), b"bad", bytearray(38656)):
            service = self.create_service(self.reader, self.files)
            self.failure = None
            service.handle(1, rrq(), 0)
            self.failure = failure
            with self.assertRaisesRegex(ValueError, "^verified read failed$"):
                service.handle(2, rrq(), 0)
            self.assertEqual(service.summary()["active"], 0)
            self.assertEqual(service.summary()["data_packets"], 1)
            with self.assertRaises(ValueError):
                service.handle(1, ack(1), 0)

    def test_complete_windowed_reads_through_last_legal_block(self):
        self.payload = bytes(range(256)) * (1 << 14)
        self.files[KEY] = (len(self.payload),)
        for block, window, length in ((8, 4, 524279), (512, 1, 512), (7680, 4, 30721),
                                      (8192, 4, len(self.payload))):
            with self.subTest(block=block, length=length):
                numbers = [str(n).encode() for n in (block, window, length)]
                query = rrq(b"blksize", numbers[0], b"wsize", numbers[1], b"rsize", numbers[2])
                self.assertEqual(self.send(1, query, 0), [b"\x00\x06" + query.split(b"octet\0")[1]])
                seen = bytearray()
                last = 0
                while True:
                    batch = self.send(1, ack(last), 0)
                    if batch == [b""]:
                        break
                    self.assertTrue(1 <= len(batch) <= window)
                    for packet in batch:
                        last += 1
                        self.assertEqual(packet[:4], data(last, b""))
                        self.assertTrue(4 <= len(packet) <= block + 4)
                        seen.extend(packet[4:])
                self.assertEqual(last, length // block + 1)
                self.assertEqual(seen, self.payload[:length])
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.service.summary()["completed"], 4)

    def test_combined_verified_reader_checks_entire_synthetic_file_before_data(self):
        # The same global namespace as the trial. No descriptor or medium is opened.
        source = SOURCE.with_name("pr_files.py")
        env = {"__file__": str(source)}
        exec(source.read_text() + "\n" + SOURCE.read_text(), env)
        raw = self.payload[:800]
        meta = (len(raw), (2048, 8192), hashlib.sha256(raw).hexdigest())
        files = MappingProxyType({KEY: meta})
        reader = SimpleNamespace(source=SimpleNamespace(closed=False, fileno=lambda: 42),
                                 unit=512, _pr_files=files)
        service = env["PrService"](reader, files)
        query = rrq(b"seek", b"510", b"rsize", b"12")
        chunks = [raw[:512], raw[512:], raw[:512], raw[512:-1] + b"x"]
        with patch("os.pread", side_effect=chunks) as read:
            service.handle(1, query, 0)
            read.assert_not_called()
            self.assertEqual(service.handle(1, ack(0), 0), [data(1, raw[510:522])])
            self.assertEqual(service.handle(1, ack(1), 0), [b""])
            service.handle(1, query, 0)
            with self.assertRaises(ValueError):
                service.handle(1, ack(0), 0)
        self.assertEqual(service.summary()["data_bytes"], 12)
        self.assertEqual(service.summary()["active"], 0)

    def test_invalid_transport_and_shutdown(self):
        for token in (True, -1, 0, 9, 1.0):
            with self.assertRaises(ValueError):
                self.send(token, rrq(), 0)
        for now in (None, False, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                self.service.expire(now)
        self.send(2, rrq(), 10)
        with self.assertRaises(ValueError):
            self.send(2, ack(1), 9.9)
        self.service.close()
        self.service.close()
        self.assertEqual(self.service.summary()["active"], 0)
        with self.assertRaises(ValueError):
            self.send(2, rrq(), 11)


if __name__ == "__main__":
    unittest.main()
