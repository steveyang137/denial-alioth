"""Redacted reply annotations and two fixed-format candidate messages.

Concatenate after qmi.py. No transport or device access. The caller owns
the one-shot gate and must separately verify any change of operating mode.
"""

QMI_CARD_REASONS = (
    "unknown", "power_down", "poll", "no_atr", "voltage_mismatch",
    "parity", "possibly_removed", "technical", "null_bytes", "sap_connected",
)
QMI_OFFLINE_REASONS = (
    "host_image_misconfigured", "pri_image_misconfigured",
    "pri_version_incompatible", "device_memory_full",
)
QMI_NAS_ERRORS = {74: "information_unavailable", 93: "no_radio"}


def qmi_card_reasons(cards, slots):
    # qmi_reply has already validated every length, including all applications
    # and their variable-length AIDs, and applied the card validity flags.
    details = {}
    offset = 9
    for index, status in enumerate(slots):
        # Application state ILLEGAL also maps to "error" in the summary.
        # The error byte is defined only for a card-level error (state 2).
        if status == "error" and cards[offset] == 2:
            details[f"card{index}_reason"] = qmi_label(QMI_CARD_REASONS, cards[offset + 4])
        apps = cards[offset + 5]
        offset += 6
        for _ in range(apps):
            # Seven fixed bytes, opaque application ID, seven more bytes.
            offset += 14 + cards[offset + 6]
    return details


def qmi_mode_reasons(fields, mode):
    details = {}
    if 0x10 in fields:
        mask, = qmi_unpack("<H", fields[0x10])
        if mode == "offline":
            labels = [name for bit, name in enumerate(QMI_OFFLINE_REASONS) if mask & (1 << bit)]
            if mask >> len(QMI_OFFLINE_REASONS):
                labels.append("unknown")
            details["offline_reason"] = "+".join(labels) or "unspecified"
    if 0x11 in fields:
        flag, = qmi_unpack("<B", fields[0x11])
        qmi_check(flag in (0, 1))
        details["hardware_restricted"] = bool(flag)
    return details


def qmi_details(kind, txn, payload):
    """Return optional scalar fields for a matching, structurally valid reply."""
    reply = qmi_reply(kind, txn, payload)
    if not reply["ok"]:
        if QMI_SERVICES[kind] == 3 and reply["error"] in QMI_NAS_ERRORS:
            return {"error_name": QMI_NAS_ERRORS[reply["error"]]}
        return {}
    if kind == "card" and reply["slots"]:
        fields = qmi_fields(kind, txn, payload)
        return qmi_card_reasons(fields[0x10], reply["slots"])
    if kind == "mode":
        return qmi_mode_reasons(qmi_fields(kind, txn, payload), reply["mode"])
    return {}


def qmi_physical_request(txn):
    """UIM Get Slot Status. No slot selection or input TLVs."""
    qmi_check(type(txn) is int and 1 <= txn <= 65535)
    return QMI_HEADER.pack(0, txn, 0x0047, 0)


def qmi_online_request(txn):
    """DMS Set Operating Mode, fixed to ONLINE (0)."""
    qmi_check(type(txn) is int and 1 <= txn <= 65535)
    return QMI_HEADER.pack(0, txn, 0x002E, 4) + b"\x01\x01\x00\x00"


def qmi_candidate_response(txn, payload, message):
    # The original six-query table stays unchanged. Keep views only into
    # Result and Physical Slot Status. Entire optional identity TLVs are skipped.
    qmi_check(type(txn) is int and 1 <= txn <= 65535)
    qmi_check(type(payload) is bytes and len(payload) >= QMI_HEADER.size)
    offset = QMI_HEADER.size
    qmi_check(QMI_HEADER.unpack_from(payload) == (2, txn, message, len(payload) - offset))
    data = memoryview(payload)
    seen = set()
    status = slots = None
    while offset < len(data):
        qmi_check(offset + 3 <= len(data))
        tag, length = struct.unpack_from("<BH", data, offset)
        offset += 3
        qmi_check(tag not in seen and offset + length <= len(data))
        seen.add(tag)
        if tag == 2:
            status = data[offset:offset + length]
        elif message == 0x0047 and tag == 0x10:
            slots = data[offset:offset + length]
        offset += length
    result, error = qmi_unpack("<HH", status)
    qmi_check((result == 0 and error == 0) or (result == 1 and error != 0))
    return error, slots


def qmi_physical_reply(txn, payload):
    error, data = qmi_candidate_response(txn, payload, 0x0047)
    if error:
        return {"ok": False, "error": error}
    slots = []
    if data is not None:
        qmi_check(len(data) >= 1 and data[0] <= 2)
        offset = 1
        for _ in range(data[0]):
            qmi_check(offset + 10 <= len(data))
            card, active = struct.unpack_from("<II", data, offset)
            # Ignore the logical mapping and advance over the opaque ID
            # by its length alone. Never copy, decode or emit its contents.
            length = data[offset + 9]
            offset += 10 + length
            qmi_check(offset <= len(data))
            if card == 2:
                slots.append("present")
            elif card == 1 and active in (0, 1) and length == 0:
                slots.append("absent")
            else:
                slots.append("unknown")
        qmi_check(offset == len(data))
    return {"ok": True, "slots": slots}


def qmi_online_reply(txn, payload):
    error, _ = qmi_candidate_response(txn, payload, 0x002E)
    return {"ok": False, "error": error} if error else {"ok": True}
