"""Small, transport-free QRTR QMI codec for the K40 radio trial.

Service selection and the decision to search belong to the caller. Only
summary fields leave the parser. See QMI.zh-CN.md for wire references.
"""
import struct


# (service, message ID). All six requests have empty request bodies.
QMI_QUERIES = {
    "card": (11, 0x002F),       # UIM Get Card Status
    "mode": (2, 0x002D),        # DMS Get Operating Mode
    "serving": (3, 0x0024),     # NAS Get Serving System
    "signal": (3, 0x004F),      # NAS Get Signal Info
    "strength": (3, 0x0020),    # NAS Get Signal Strength
    "scan": (3, 0x0021),        # NAS Network Scan
}
QMI_SERVICES = {name: ids[0] for name, ids in QMI_QUERIES.items()}
QMI_RADIOS = {1: "cdma", 2: "evdo", 4: "gsm", 5: "umts", 8: "lte", 9: "tdscdma", 12: "nr5g"}
QMI_MODES = ("online", "low_power", "factory_test", "offline", "reset", "shutting_down",
             "persistent_low_power", "mode_only_low_power")
QMI_REGISTRATIONS = ("not_registered", "registered", "searching", "denied", "unknown")
QMI_SCAN_RESULTS = ("complete", "aborted", "link_failure")
QMI_HEADER = struct.Struct("<BHHH")


def qmi_check(condition):
    if not condition:
        raise ValueError("qmi_format")


def qmi_message_id(kind, txn):
    qmi_check(type(kind) is str and kind in QMI_QUERIES and type(txn) is int and 1 <= txn <= 65535)
    return QMI_QUERIES[kind][1]


def qmi_request(kind, txn):
    """Return one QMI service request, without a QMUX or QRTR header."""
    return QMI_HEADER.pack(0, txn, qmi_message_id(kind, txn), 0)


def qmi_fields(kind, txn, payload):
    mid = qmi_message_id(kind, txn)
    size = QMI_HEADER.size
    qmi_check(type(payload) is bytes and len(payload) >= size)
    qmi_check(QMI_HEADER.unpack_from(payload) == (2, txn, mid, len(payload) - size))
    data = memoryview(payload)
    fields = {}
    offset = size
    while offset < len(data):
        qmi_check(offset + 3 <= len(data))
        tag, length = struct.unpack_from("<BH", data, offset)
        offset += 3
        qmi_check(tag not in fields and offset + length <= len(data))
        fields[tag] = data[offset:offset + length]
        offset += length
    return fields


def qmi_unpack(fmt, value):
    qmi_check(value is not None and len(value) == struct.calcsize(fmt))
    return struct.unpack(fmt, value)


def qmi_label(labels, value):
    return labels[value] if value < len(labels) else "unknown"


def qmi_slot_state(state, apps):
    if state == 0:
        qmi_check(not apps)
        return "absent"
    if state != 1:
        return "error" if state == 2 else "unknown"
    # Only SIM/USIM applications establish 3GPP readiness. A locked,
    # unrelated ISIM or PIN2 alone cannot invalidate a ready USIM.
    statuses = set()
    for kind, status, personalization, pin in apps:
        if kind not in (1, 2):
            continue
        if status == 6:
            statuses.add("error")
        elif status in (2, 3, 5) or pin in (1, 4, 5) or personalization in (3, 4, 5):
            statuses.add("locked")
        elif status == 7:
            statuses.add("ready")
        elif status in (0, 1, 4):
            statuses.add("initializing")
    for result in ("error", "locked", "initializing", "ready"):
        if result in statuses:
            return result
    return "present"


def qmi_slots(fields):
    value = fields.get(0x10)
    if value is None:
        return []
    # Four logical subscription indices precede the reported card array.
    # Its order alone does not prove the physical tray mapping.
    qmi_check(len(value) >= 9 and value[8] <= 2)
    # During boot the modem can mark an apparent "absent" report invalid.
    # With no validity TLV, the legacy UIM status applies as reported.
    validity = fields.get(0x12)
    if validity is not None:
        qmi_check(len(validity) == 1 + value[8] and validity[0] == value[8]
                  and all(flag in (0, 1) for flag in validity[1:]))
    offset = 9
    slots = []
    for index in range(value[8]):
        qmi_check(offset + 6 <= len(value))
        state, upin, _, _, _, count = value[offset:offset + 6]
        offset += 6
        apps = []
        for _ in range(count):
            qmi_check(offset + 7 <= len(value))
            kind, status, personalization = value[offset:offset + 3]
            offset += 7 + value[offset + 6]  # Skip the entire variable-length AID.
            qmi_check(offset + 7 <= len(value))
            use_upin, pin1 = value[offset:offset + 2]
            qmi_check(use_upin in (0, 1))
            apps.append((kind, status, personalization, upin if use_upin else pin1))
            offset += 7
        valid = validity is None or validity[1 + index] == 1
        slots.append(qmi_slot_state(state, apps) if valid else "unknown")
    qmi_check(offset == len(value))
    return slots


def qmi_radios(values):
    return sorted({QMI_RADIOS[r] for r in values if r in QMI_RADIOS})


def qmi_serving(value):
    qmi_check(value is not None and len(value) >= 5 and len(value) == 5 + value[4])
    return {"registration": qmi_label(QMI_REGISTRATIONS, value[0]),
            "radios": qmi_radios(value[5:])}


def qmi_array(value, stride):
    """An array with a 16-bit count and fixed-width elements."""
    qmi_check(len(value) >= 2)
    count, = struct.unpack_from("<H", value)
    qmi_check(len(value) == 2 + stride * count)
    return value[2:]


def qmi_scan(fields):
    status = "unreported"
    if 0x13 in fields:
        code, = qmi_unpack("<I", fields[0x13])
        status = qmi_label(QMI_SCAN_RESULTS, code)
    count = None
    radios = []
    if 0x10 in fields:
        entries = fields[0x10]
        qmi_check(len(entries) >= 2)
        count, = struct.unpack_from("<H", entries)
        offset = 2
        for _ in range(count):
            # Skip the network codes, flags and opaque length-prefixed name.
            qmi_check(offset + 6 <= len(entries))
            offset += 6 + entries[offset + 5]
        qmi_check(offset == len(entries))
    if 0x11 in fields:
        radios = qmi_radios(qmi_array(fields[0x11], 5)[4::5])
    if 0x12 in fields:
        qmi_array(fields[0x12], 5)
    if status not in ("complete", "unreported"):
        # Some devices include partial results even on a failed scan.
        count, radios = None, []
    return {"scan_status": status, "count": count, "radios": radios}


def qmi_rssi(dbm, radio, reading):
    if radio in QMI_RADIOS and -125 < reading < -30:
        dbm.setdefault(QMI_RADIOS[radio] + "_rssi", reading)


def qmi_rsrp(dbm, radio, reading):
    if -140 <= reading <= -44:
        dbm[QMI_RADIOS[radio] + "_rsrp"] = reading


def qmi_signal(fields):
    dbm = {}
    for tag, radio, fmt in ((0x10, 1, "<bh"), (0x11, 2, "<bhBi"), (0x12, 4, "<b"),
                            (0x13, 5, "<bh"), (0x14, 8, "<bbhh"), (0x15, 9, "<b")):
        if tag in fields:
            sample = qmi_unpack(fmt, fields[tag])
            qmi_rssi(dbm, radio, sample[0])
            if tag == 0x14:
                qmi_rsrp(dbm, radio, sample[2])
    if 0x17 in fields:
        rsrp, _ = qmi_unpack("<hh", fields[0x17])
        qmi_rsrp(dbm, 12, rsrp)
    return dbm


def qmi_strength(fields):
    dbm = {}
    if 1 in fields:
        reading, radio = qmi_unpack("<bB", fields[1])
        qmi_rssi(dbm, radio, reading)
    if 0x10 in fields:
        for reading, radio in struct.iter_unpack("<bB", qmi_array(fields[0x10], 2)):
            qmi_rssi(dbm, radio, reading)
    if 0x11 in fields:
        # RSSI List uses unsigned magnitudes, unlike signed Strength List.
        for magnitude, radio in struct.iter_unpack("<BB", qmi_array(fields[0x11], 2)):
            qmi_rssi(dbm, radio, -magnitude)
    if 0x18 in fields:
        rsrp, = qmi_unpack("<h", fields[0x18])
        qmi_rsrp(dbm, 8, rsrp)
    return dbm


def qmi_reply(kind, txn, payload):
    """Return a redacted result or raise ValueError for a malformed response."""
    fields = qmi_fields(kind, txn, payload)
    result, error = qmi_unpack("<HH", fields.get(2))
    qmi_check((result == 0 and error == 0) or (result == 1 and error != 0))
    if result:
        return {"ok": False, "error": error}
    if kind == "card":
        data = {"slots": qmi_slots(fields)}
    elif kind == "mode":
        mode, = qmi_unpack("<B", fields.get(1))
        data = {"mode": qmi_label(QMI_MODES, mode)}
    elif kind == "serving":
        data = qmi_serving(fields.get(1))
    elif kind == "scan":
        data = qmi_scan(fields)
    elif kind == "signal":
        data = {"dbm": qmi_signal(fields)}
    else:
        data = {"dbm": qmi_strength(fields)}
    return {"ok": True, **data}
