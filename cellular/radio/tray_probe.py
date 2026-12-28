"""Physical tray evidence for the K40, concatenated after the IID3 transport."""


def tray_compatible(fields):
    """Only logical compatibility. Physical absence is checked independently."""
    cards = fields.get(0x10, b"")
    if len(cards) != 21 or cards[8] != 2:
        return False
    if 0x12 in fields and fields[0x12] != b"\x02\x01\x01":
        return False
    for offset in (9, 15):
        state, reason, apps = cards[offset], cards[offset + 4], cards[offset + 5]
        if apps or not (state == 0 or (state == 2 and reason == 3)):
            return False
    return True


def tray_decoded(kind, txn, raw):
    reply, summary = iid3_decoded(kind, txn, raw)
    if not reply["ok"]:
        return reply, summary
    if kind == "card":
        # Leave both "error" and "no_atr" visible. Do not infer absence
        # from the reason string or lose information about applications.
        compatible = tray_compatible(qmi_fields(kind, txn, raw))
        reply["compatible"] = summary["compatible"] = compatible
    if kind == "signal":
        # libqmi 1.38 qmicli-nas.c labels the one-byte TD-SCDMA value RSCP.
        fields = qmi_fields(kind, txn, raw)
        if 0x15 in fields:
            dbm = reply["dbm"]
            dbm.pop("tdscdma_rssi", None)
            rscp, = qmi_unpack("<b", fields[0x15])
            if -120 <= rscp <= -25:
                dbm["tdscdma_rscp"] = rscp
            summary = radio_summary(kind, reply)
    if kind == "scan":
        fields = qmi_fields(kind, txn, raw)
        if (reply["count"] in (None, 0) and 0x11 in fields and len(fields[0x11]) > 2
                and reply["scan_status"] in ("complete", "unreported")):
            reply.update(count=None, radios=[], scan_status="inconsistent")
            summary = radio_summary(kind, reply)
    if kind in ("scan", "serving") and not reply["radios"]:
        summary["radios"] = "unreported"
    return reply, summary


# The original query method invokes this hook for every matched reply.
pr_decoded = tray_decoded


class TrayTrial(PrTrial):
    def __init__(self, handles, started, service):
        super().__init__(handles, started, service)
        self.stop_reason = None
        self.unregistered = False

    def inhibit(self, reason):
        self.blocked = True
        self.stop_reason = self.stop_reason or reason

    def query(self, kind):
        if kind in ("enable", "scan"):
            ensure(self.unregistered, "registration_unconfirmed")
            self.unregistered = False
        reply = super().query(kind)
        if reply.get("error") in (69, 79, 82, 83, 98, 115):
            self.inhibit("restricted")
        if kind == "enable" and not reply.get("ok"):
            self.inhibit("enable_failed" if reply else "enable_timeout")
        return reply

    def inspect_slots(self):
        logical = self.query("card")
        ensure(not any(x in ("present", "ready", "initializing", "locked")
                       for x in logical.get("slots", ())), "unexpected_sim")
        physical = self.query("physical").get("slots", [])
        ensure("present" not in physical, "unexpected_sim")
        state = self.query("mode")
        self.mode = state.get("mode", "unknown")
        self.online = self.mode == "online"
        if state.get("hardware_restricted") or state.get("reason_bits_set"):
            self.inhibit("restricted")
        confirmed = (logical.get("compatible") and physical == ["absent", "absent"]
                     and self.mode in ("online", "low_power", "offline"))
        self.empty_samples = self.empty_samples + 1 if confirmed else 0

    def registration(self):
        state = self.query("serving").get("registration")
        ensure(state != "registered", "unexpected_registration")
        self.unregistered = state in ("not_registered", "searching")
        if not self.unregistered:
            self.inhibit("registration_unconfirmed")

    def power_readings(self):
        modern = self.query("signal")
        legacy = self.query("strength")
        return bool(modern.get("dbm") or legacy.get("dbm"))

    def run(self):
        try:
            self.wait_for_link()
            # The first IID3 response arrived while both slots were unknown.
            # Keep servicing the read-only endpoint during all settling time.
            for delay in (3, 2, 5):
                self.pause(delay)
                self.inspect_slots()
                if self.empty_samples >= 2 or self.blocked:
                    break
            self.registration()
            if self.empty_samples >= 2 and not self.blocked and not self.online:
                self.query("enable")
            # Even if the modem acknowledged the request, require two new
            # UIM pairs and an actual online reading before searching.
            self.empty_samples = 0
            for delay in (2, 5):
                self.pause(delay)
                self.inspect_slots()
            reception = self.power_readings()
            if self.empty_samples >= 2 and self.online and not self.blocked:
                self.registration()
            # Leave room for one 300 s wait and the final measurements
            # within the unchanged 405 s supervision limit.
            if self.elapsed() >= PR_LIMIT - 315:
                self.inhibit("time_budget")
            if self.empty_samples >= 2 and self.online and not self.blocked:
                self.query("scan")
            else:
                reason = self.stop_reason or ("unconfirmed_empty" if self.empty_samples < 2
                                              else "not_online")
                emit(phase="skipped", kind="scan", reason=reason)
            self.pause(1)
            self.registration()
            reception = self.power_readings() or reception
            self.check()
            emit(phase="finished", sent=self.txn, answers=self.last_link["answers"],
                 empty_confirmed=self.empty_samples >= 2, received_power=reception,
                 enable_sent=self.enabled_once, scan_sent=self.search_sent, **supply())
        finally:
            self.summary(final=True)
