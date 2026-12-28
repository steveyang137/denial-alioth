"""Only synthetic QRTR service payloads. No QRTR socket or physical SIM."""
import os
from pathlib import Path
import runpy
import shutil
import struct
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "cellular/radio/qmi.py"
QMI = runpy.run_path(str(SOURCE))
request, reply = QMI["qmi_request"], QMI["qmi_reply"]
TXN = 0x1234
MESSAGES = {"card": (11, 47), "mode": (2, 45), "serving": (3, 36), "signal": (3, 79),
            "strength": (3, 32), "scan": (3, 33)}


def tlv(tag, data):
    return struct.pack("<BH", tag, len(data)) + data


def response(kind, *fields, result=b"\0" * 4):
    body = (tlv(2, result) if result is not None else b"") + b"".join(fields)
    return struct.pack("<BHHH", 2, TXN, MESSAGES[kind][1], len(body)) + body


def decode(kind, *fields):
    return reply(kind, TXN, response(kind, *fields))


def app(status, kind=2, pin=2, use_upin=0, pers=2, aid=b"opaque"):
    return (bytes([kind, status, pers, 11, 0, 0, len(aid)]) + aid +
            bytes([use_upin, pin, 3, 10, 1, 3, 10]))


def slot(state, *apps, upin=0, error=0):
    return bytes([state, upin, 0, 0, error, len(apps)]) + b"".join(apps)


def cards(*entries):
    return b"\xff" * 8 + bytes([len(entries)]) + b"".join(entries)


NETWORKS = (b"\x02\x00" + b"\x01\x00\x01\x00\x01\x05alpha" +
            b"\x02\x00\x02\x00\x02\x04\xff\x80\x00!")
TECH = b"\x02\x00" + b"\x01\x00\x01\x00\x08" + b"\x02\x00\x02\x00\x0c"
LTE = struct.pack("<bbhh", -71, -11, -106, 45)


class RadioQmi(unittest.TestCase):
    def test_requests_are_exactly_six_header_only_messages(self):
        self.assertEqual(QMI["QMI_SERVICES"], {key: service for key, (service, _) in MESSAGES.items()})
        for kind, (_, mid) in MESSAGES.items():
            self.assertEqual(request(kind, TXN), bytes([0, 0x34, 0x12, mid, 0, 0, 0]))
        for bad in (0, True, 1.5, -1, 65536, "1"):
            with self.assertRaises(ValueError):
                request("card", bad)
        for bad in ("register", "unlock", "set_mode", "identity", "SCAN", None, []):
            with self.assertRaises(ValueError):
                request(bad, TXN)

    def test_header_and_tlv_framing(self):
        wire = response("mode", tlv(1, b"\x00"))
        for broken in [*(wire[:i] for i in range(len(wire))), wire + b"\0", None,
                       b"\x04" + wire[1:], request("mode", TXN),
                       response("mode", tlv(1, b"\x00"), b"\x88\x02"),
                       response("mode", tlv(1, b"\x00"), b"\x88\x02\x00\x01"),
                       response("mode", tlv(1, b"\x00"), tlv(1, b"\x01")),
                       response("mode", tlv(1, b"\x00"), tlv(2, b"\0" * 4))]:
            with self.assertRaisesRegex(ValueError, "^qmi_format$"):
                reply("mode", TXN, broken)
        with self.assertRaises(ValueError):
            reply("mode", TXN + 1, wire)
        with self.assertRaises(ValueError):
            reply("card", TXN, wire)

    def test_qmi_error_has_no_status_even_with_a_valid_card_array(self):
        for kind in MESSAGES:
            wire = response(kind, tlv(0x10, cards(slot(0))), result=struct.pack("<HH", 1, 52))
            self.assertEqual(reply(kind, TXN, wire), {"ok": False, "error": 52})
        for result in (None, b"", b"\0" * 5, struct.pack("<HH", 1, 0),
                       struct.pack("<HH", 0, 52), struct.pack("<HH", 3, 1)):
            with self.assertRaises(ValueError):
                reply("card", TXN, response("card", result=result))

    def test_only_explicit_absence_counts(self):
        self.assertEqual(decode("card"), {"ok": True, "slots": []})
        for body, expected in [(cards(), []), (cards(slot(0), slot(0)), ["absent", "absent"]),
                               (cards(slot(2, error=6), slot(255)), ["error", "unknown"]),
                               (cards(slot(1), slot(0)), ["present", "absent"])]:
            self.assertEqual(decode("card", tlv(16, body)), {"ok": True, "slots": expected})
        with self.assertRaises(ValueError):
            decode("card", tlv(16, cards(slot(0, app(7)))))
        with self.assertRaises(ValueError):
            decode("card", tlv(16, cards(slot(0), slot(0), slot(0))))

    def test_initially_invalid_status_masks_apparent_absence(self):
        status = tlv(16, cards(slot(0), slot(1, app(7))))
        for validity, expected in ((b"\x02\0\0", ["unknown", "unknown"]),
                                   (b"\x02\0\1", ["unknown", "ready"]),
                                   (b"\x02\1\0", ["absent", "unknown"])):
            self.assertEqual(decode("card", status, tlv(0x12, validity))["slots"], expected)
        for malformed in (b"", b"\1\1", b"\2\1", b"\1\1\1", b"\2\1\2"):
            with self.assertRaises(ValueError):
                decode("card", status, tlv(0x12, malformed))

    def test_sim_usim_not_ready_locked_and_fault(self):
        for obj, status in [(app(7, kind=1), "ready"), (app(7), "ready"),
                            (app(0), "initializing"), (app(1), "initializing"),
                            (app(2), "locked"), (app(3), "locked"), (app(5), "locked"),
                            (app(4, pers=1), "initializing"), (app(4, pers=3), "locked"),
                            (app(7, pin=4), "locked"), (app(6), "error"),
                            (app(7, kind=5), "present"), (app(255), "present")]:
            result = decode("card", tlv(16, cards(slot(1, obj))))
            self.assertEqual(result, {"ok": True, "slots": [status]})
        body = cards(slot(1, app(7, use_upin=1), upin=1),
                     slot(1, app(7, aid=b"synthetic"), app(3, kind=5)))
        self.assertEqual(decode("card", tlv(16, body)), {"ok": True, "slots": ["locked", "ready"]})

    def test_length_prefixed_aids_and_names_cannot_consume_other_fields(self):
        for kind, value in [("card", cards(slot(1, app(7)), slot(0))),
                            ("scan", NETWORKS)]:
            for damaged in [*(value[:n] for n in range(len(value))), value + b"\0"]:
                with self.assertRaisesRegex(ValueError, "^qmi_format$"):
                    decode(kind, tlv(16, damaged))
        with self.assertRaises(ValueError):
            decode("card", tlv(16, cards(slot(1, app(7, use_upin=2)))))

    def test_mode_and_registration_do_not_imply_signal(self):
        for code, label in ((0, "online"), (1, "low_power"), (3, "offline"), (255, "unknown")):
            self.assertEqual(decode("mode", tlv(1, bytes([code]))), {"ok": True, "mode": label})
        for code, label in enumerate(("not_registered", "registered", "searching", "denied", "unknown")):
            out = decode("serving", tlv(1, bytes([code, 0, 0, 2, 4, 0, 8, 12, 255])),
                         tlv(0x12, b"discarded"), tlv(0x1d, b"discarded"))
            self.assertEqual(out, {"ok": True, "registration": label, "radios": ["lte", "nr5g"]})
        for kind, val in [("serving", b""), ("serving", b"\0" * 4 + b"\x02\x08"),
                          ("mode", b"\x00\x01")]:
            with self.assertRaises(ValueError):
                decode(kind, tlv(1, val))

    def test_measurements_are_signed_dbm_only(self):
        out = decode("signal", tlv(0x14, LTE), tlv(0x17, struct.pack("<hh", -112, 87)),
                     tlv(0x12, struct.pack("<b", -88)), tlv(0x13, struct.pack("<bh", -91, 10)),
                     tlv(0x18, struct.pack("<h", -16)))
        self.assertEqual(out, {"ok": True, "dbm": {"gsm_rssi": -88, "umts_rssi": -91,
                                                   "lte_rssi": -71, "lte_rsrp": -106,
                                                   "nr5g_rsrp": -112}})
        for rssi, rsrp in ((-128, -32768), (0, 0), (-125, -141), (127, 32767), (-1, -1)):
            body = struct.pack("<bbhh", rssi, -10, rsrp, 0)
            self.assertEqual(decode("signal", tlv(0x14, body), tlv(0x17, body[2:]))["dbm"], {})
        self.assertEqual(decode("signal", tlv(0x80, b"discarded")), {"ok": True, "dbm": {}})

    def test_legacy_strength_and_unsigned_rssi_list(self):
        out = decode("strength", tlv(1, struct.pack("<bB", -70, 8)),
                     tlv(0x10, struct.pack("<HbBbB", 2, -79, 8, -73, 5)),
                     tlv(0x11, struct.pack("<HBBBB", 2, 82, 4, 255, 8)),
                     tlv(0x18, struct.pack("<h", -100)))
        self.assertEqual(out, {"ok": True, "dbm": {"gsm_rssi": -82, "umts_rssi": -73,
                                                   "lte_rssi": -70, "lte_rsrp": -100}})
        for radio in (0, 3, 255):
            self.assertEqual(decode("strength", tlv(1, struct.pack("<bB", -81, radio)))["dbm"], {})

    def test_standalone_rssi_and_lte_rsrp_bounds_and_message_scope(self):
        for power in (0, 30, 31, 81, 124, 125, 128, 255):
            entry = tlv(0x11, struct.pack("<HBB", 1, power, 8))
            expected = {"lte_rssi": -power} if power in (31, 81, 124) else {}
            self.assertEqual(decode("strength", entry)["dbm"], expected)
        for power in (-32768, -141, -140, -101, -44, -43, 0, 32767):
            entry = tlv(0x18, struct.pack("<h", power))
            expected = {"lte_rsrp": power} if power in (-140, -101, -44) else {}
            self.assertEqual(decode("strength", entry)["dbm"], expected)
            # The same tag on Signal Info has a different meaning.
            self.assertEqual(decode("signal", entry)["dbm"], {})

    def test_strength_duplicate_sources_and_error_cannot_inflate_readings(self):
        samples = (tlv(1, struct.pack("<bB", -70, 8)),
                   tlv(0x10, struct.pack("<HbB", 1, -76, 8)),
                   tlv(0x11, struct.pack("<HBB", 1, 80, 8)),
                   tlv(0x18, struct.pack("<h", -103)))
        # The original empty-request decoder keeps one reading per metric,
        # preferring the main strength over the lists regardless of TLV order.
        for fields in (samples, samples[::-1]):
            self.assertEqual(decode("strength", *fields)["dbm"], {"lte_rssi": -70, "lte_rsrp": -103})
            error = response("strength", *fields, result=struct.pack("<HH", 1, 74))
            self.assertEqual(reply("strength", TXN, error), {"ok": False, "error": 74})
        self.assertEqual(decode("strength", *samples[2:])["dbm"], {"lte_rssi": -80, "lte_rsrp": -103})
        for entry in (tlv(0x11, b"\2\0\x50\x08"), tlv(0x11, b"\0\0\x50\x08"), tlv(0x18, b"\xff")):
            with self.assertRaisesRegex(ValueError, "qmi_format"):
                decode("strength", entry)

    def test_length_mismatches_are_not_read_as_signal(self):
        for kind, tag, data in [("signal", 0x14, LTE), ("signal", 0x17, b"\0" * 4),
                                ("strength", 1, b"\0" * 2), ("strength", 16, b"\x01\0\x0a\x08"),
                                ("scan", 17, TECH), ("scan", 19, b"\0" * 4)]:
            for broken in (data[:-1], data + b"\0"):
                with self.assertRaises(ValueError):
                    decode(kind, tlv(tag, broken))

    def test_scan_counts_entries_and_drops_names_and_codes(self):
        out = decode("scan", tlv(16, NETWORKS), tlv(17, TECH), tlv(19, b"\0" * 4))
        self.assertEqual(out, {"ok": True, "count": 2, "radios": ["lte", "nr5g"],
                               "scan_status": "complete"})
        self.assertEqual(decode("scan", tlv(16, b"\0\0")),
                         {"ok": True, "count": 0, "radios": [], "scan_status": "unreported"})
        self.assertIsNone(decode("scan")["count"])

    def test_interrupted_scan_never_reports_partial_or_empty_as_complete(self):
        for code, status in ((1, "aborted"), (2, "link_failure"), (3, "unknown")):
            out = decode("scan", tlv(16, NETWORKS), tlv(17, TECH), tlv(19, struct.pack("<I", code)))
            self.assertEqual(out, {"ok": True, "count": None, "radios": [], "scan_status": status})


def libqmi_round_trip():
    """QEMU-only check against the stock ARM64 service decoder."""
    import ctypes as c
    import platform
    if not __debug__ or platform.machine() != "aarch64":
        raise RuntimeError("comparison requires ARM64 with checks enabled")
    lib = c.CDLL("/arm/usr/lib/libqmi-glib.so.5.12.0")
    ptr, byte, word, size, num = c.c_void_p, c.c_uint8, c.c_uint16, c.c_size_t, c.c_int

    def entry(name, result, *args):
        func = getattr(lib, name)
        func.argtypes, func.restype = args, result
        return func

    new = entry("qmi_message_new", ptr, num, byte, word, word)
    respond = entry("qmi_message_response_new", ptr, ptr, num)
    add = entry("qmi_message_add_raw_tlv", num, ptr, byte, c.c_char_p, size, ptr)
    raw = entry("qmi_message_get_data", ptr, ptr, c.POINTER(size), ptr)
    describe = entry("qmi_message_get_printable_full", ptr, ptr, ptr, c.c_char_p)
    unref = entry("qmi_message_unref", None, ptr)
    free = entry("g_free", None, ptr)

    def data(message):
        length = size()
        buf = raw(message, c.byref(length), None)
        assert buf
        return c.string_at(buf, length.value)

    cases = {
        "card": (16, cards(slot(0), slot(1, app(7))), b"card_state = 'absent'", ["absent", "ready"]),
        "mode": (1, b"\0", b"translated = online", "online"),
        "serving": (1, b"\x02\x02\x02\x02\x01\x08", b"not-registered-searching", "searching"),
        "signal": (20, LTE, b"rsrp = '-106'", {"lte_rssi": -71, "lte_rsrp": -106}),
        "strength": (1, struct.pack("<bB", -77, 8), b"strength = '-77'", {"lte_rssi": -77}),
        "scan": (16, NETWORKS.replace(b"\xff\x80\x00!", b"beta"), b"description = 'beta'", 2),
    }
    for kind, (service, mid) in MESSAGES.items():
        tag, value, label, expected = cases[kind]
        outgoing = new(service, 1, TXN, mid)
        assert outgoing and data(outgoing) == request(kind, TXN)
        incoming = respond(outgoing, 0)
        assert incoming and add(incoming, tag, value, len(value), None)
        raw_message = data(incoming)
        assert raw_message == response(kind, tlv(tag, value))
        parsed = reply(kind, TXN, raw_message)
        assert parsed["ok"] and expected in parsed.values()
        text = describe(incoming, None, b"")
        assert text
        detail = c.string_at(text)
        assert label in detail and (kind != "card" or b"type = 'usim' state = 'ready'" in detail)
        free(text)
        unref(incoming)
        unref(outgoing)

    # Cross-check optional NAS measurements in memory only. The radio trial
    # still sends the original empty request checked above.
    def rendered(message):
        text = describe(message, None, b"")
        assert text
        try:
            return c.string_at(text)
        finally:
            free(text)

    # Synthesize both measurements from the ninth redacted summary. Other
    # parameters are placeholders. No original reply payload is required.
    for kind, tag, value, labels, expected in (
            ("signal", 0x14, struct.pack("<bbhh", -52, 0, -78, 0),
             (b"rssi = '-52'", b"rsrp = '-78'"), {"lte_rssi": -52, "lte_rsrp": -78}),
            ("strength", 1, struct.pack("<bB", -52, 8),
             (b"strength = '-52'", b"radio_interface = 'lte'"), {"lte_rssi": -52})):
        outgoing = new(3, 1, TXN, MESSAGES[kind][1])
        assert outgoing and data(outgoing) == request(kind, TXN)
        incoming = respond(outgoing, 0)
        assert incoming and add(incoming, tag, value, len(value), None)
        translated = rendered(incoming)
        assert all(label in translated for label in labels), translated
        assert reply(kind, TXN, data(incoming)) == {"ok": True, "dbm": expected}
        unref(incoming)
        unref(outgoing)

    outgoing = new(3, 1, TXN, 0x20)
    assert outgoing and add(outgoing, 0x10, b"\x81\x00", 2, None)
    assert data(outgoing) == bytes.fromhex("00 34 12 20 00 05 00 10 02 00 81 00")
    assert b"rssi, lte-rsrp" in rendered(outgoing)
    incoming = respond(outgoing, 0)
    assert incoming
    for tag, value in ((0x11, struct.pack("<HBB", 1, 80, 8)), (0x18, struct.pack("<h", -103))):
        assert add(incoming, tag, value, len(value), None)
    printed = rendered(incoming)
    assert b"rssi = '80' radio_interface = 'lte'" in printed
    assert b'"LTE RSRP" (0x18)' in printed and b"translated = -103" in printed
    assert reply("strength", TXN, data(incoming)) == {
        "ok": True, "dbm": {"lte_rssi": -80, "lte_rsrp": -103}}
    unref(incoming)
    unref(outgoing)


if os.environ.get("ALIOTH_X55_E2E") == "1":
    class Arm64Qmi(unittest.TestCase):
        def test_stock_libqmi_service_codec(self):
            import sys
            from unittest.mock import patch

            with patch.object(sys, "path", sys.path.copy()):
                panel = runpy.run_path(str(ROOT / "scripts/build-alioth-panel120.py"))
            target = ROOT / "build/sysroot/usr"
            panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                            "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
            panel["pinned"](target / "bin/python3.14",
                            "c6bc1ef497b896b7575c546b13f9bafe52e2066f184fdd3fec6af4b5b6349947")
            panel["pinned"](target / "lib/libqmi-glib.so.5.12.0",
                            "20d572456a40123639950251b9a32d58e29b568cba2a5ded6bf8bfe443668484")
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                work = Path(tmp)
                (work / "tests").mkdir()
                (work / "cellular/radio").mkdir(parents=True)
                shutil.copyfile(SOURCE, work / "cellular/radio/qmi.py")
                shutil.copyfile(__file__, work / "tests/test.py")
                panel["sandbox"](
                    work, "--ro-bind", target, "/arm/usr", "--symlink", "usr/lib", "/arm/lib",
                    "--chdir", "/stage", "/usr/bin/qemu-aarch64", "-L", "/arm",
                    "/arm/usr/bin/python3.14", "-IB", "-c",
                    "import runpy; runpy.run_path('/stage/tests/test.py')['libqmi_round_trip']()")


if __name__ == "__main__":
    unittest.main()
