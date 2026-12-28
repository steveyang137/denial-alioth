"""Two volatile TFTP objects. Concatenate after pr_service.py, before the trial.

The supervisor owns the memory lock. The transport binds the peer to a token
until release and drops late packets for the released transfer port.
"""

RAM_LIMIT = 128 * 1024
RAM_NAMES = {
    b"/readwrite/mcfg.tmp": "ram_mcfg",
    b"/readwrite/server_check.txt": "ram_check",
}
_RAM_ZERO = bytes(4096)
_RAM_RRQ, _RAM_WRQ = b"\x00\x01", b"\x00\x02"
_RAM_DATA, _RAM_ACK, _RAM_ERROR = b"\x00\x03", b"\x00\x04", b"\x00\x05"


class _RamObject:
    def __init__(self):
        self.buffer = bytearray(RAM_LIMIT)
        self.size = None  # distinct from a committed, empty object

    def erase(self):
        self.size = None
        view = memoryview(self.buffer)
        for pos in range(0, RAM_LIMIT, len(_RAM_ZERO)):
            view[pos:pos + len(_RAM_ZERO)] = _RAM_ZERO


def _ram_options(fields, writing, size):
    # RFC 2347/2348/2349/7440 plus the modem's millisecond and range options.
    if len(fields) % 2:
        raise PrRefusal(8)
    limits = {**PR_OPTIONS, b"timeout": (1, 255), b"seek": (0, RAM_LIMIT),
              b"rsize": (1, 0xffffffff), b"tsize": (0, RAM_LIMIT if writing else 0)}
    options = {}
    seen = set()
    for name, raw in zip(fields[::2], fields[1::2]):
        key = name.lower()
        if key in seen or not pr_re.fullmatch(rb"[a-z0-9_-]+", key) or not raw:
            raise PrRefusal(8)
        seen.add(key)
        if key not in limits:
            continue
        low, high = limits[key]
        if len(raw) > 10 or not raw.isdigit() or not low <= int(raw) <= high:
            raise PrRefusal(8)
        options[key] = int(raw)
    if ({b"wsize", b"windowsize"} <= seen or {b"timeout", b"timeoutms"} <= seen):
        raise PrRefusal(8)
    if writing:
        if options.get(b"seek") or b"rsize" in options:
            raise PrRefusal(8)
        # Decline an unknown/zero size hint. The cap also applies without tsize.
        if options.get(b"tsize") == 0:
            del options[b"tsize"]
    else:
        offset = options.get(b"seek", 0)
        if offset > size:
            raise PrRefusal(8)
        if b"rsize" in options:
            options[b"rsize"] = min(options[b"rsize"], size - offset)
        if b"tsize" in options:
            options[b"tsize"] = size
    if b"blksize" in options:
        options[b"blksize"] = min(options[b"blksize"], 1020 if writing else 8192)
    for key in (b"wsize", b"windowsize"):
        if key in options:
            options[key] = 1
    return options


class _RamTransfer:
    def __init__(self, obj, key, packet, now):
        parts = packet[2:-1].split(b"\0")
        if not packet.endswith(b"\0") or len(parts) < 2 or parts[1].lower() != b"octet":
            raise PrRefusal(4)
        self.key, self.obj = key, obj
        self.writing = packet[:2] == _RAM_WRQ
        if not self.writing and obj.size is None:
            raise PrRefusal(1)
        options = _ram_options(parts[2:], self.writing, obj.size)
        self.request = packet
        self.oack = b"\x00\x06" + b"".join(
            k + b"\0" + str(v).encode("ascii") + b"\0" for k, v in options.items())
        self.block = options.get(b"blksize", 512)
        self.size_hint = options.get(b"tsize")
        timeout = options.get(b"timeoutms", options.get(b"timeout", 1) * 1000)
        self.idle = min(30.0, max(1.0, timeout * 0.003))
        self.deadline = now + self.idle
        self.last = 0  # last accepted DATA or last transmitted DATA
        if self.writing:
            # Discard the old version only after admission and option validation.
            obj.erase()
        else:
            self.start = options.get(b"seek", 0)
            self.end = self.start + options.get(b"rsize", obj.size - self.start)
            self.final = (self.end - self.start) // self.block + 1
            if not options:
                self.last = 1

    def response(self):
        if not self.last and len(self.oack) > 2:
            return self.oack
        number = self.last.to_bytes(2, "big")
        if self.writing:
            return _RAM_ACK + number
        start = self.start + (self.last - 1) * self.block
        return _RAM_DATA + number + memoryview(self.obj.buffer)[start:min(start + self.block, self.end)]

    def receive_data(self, packet, number):
        payload = memoryview(packet)[4:]
        if not 1 <= number <= self.last + 1 or len(payload) > self.block:
            raise PrRefusal(4)
        start = (number - 1) * self.block
        end = start + len(payload)
        final = len(payload) < self.block
        if end > RAM_LIMIT:
            raise PrRefusal(3)
        if self.size_hint is not None and (end > self.size_hint or (final and end != self.size_hint)):
            raise PrRefusal(3)
        target = memoryview(self.obj.buffer)[start:end]
        if number <= self.last:
            # Every earlier block was full. Only exact repeats may be acknowledged.
            if final or target != payload:
                raise PrRefusal(4)
            return False
        target[:] = payload
        self.last = number
        if final:
            self.obj.size = end
        return True


class RamService(PrService):
    def __init__(self, reader, files):
        super().__init__(reader, files)
        self.objects = {key: _RamObject() for key in RAM_NAMES.values()}
        for key in self.objects:
            for suffix in ("_wrq", "_written", "_rrq", "_read"):
                self.counts[key + suffix] = 0
        self.counts.update(ram_denied=0, ram_aborted=0, ram_replayed=0, ram_stat_done=0)

    def close(self):
        for obj in self.objects.values():
            obj.erase()
        super().close()

    def _discard(self, token):
        item = self.sessions.pop(token, None)
        if isinstance(item, _RamTransfer):
            self.counts["ram_aborted"] += 1
            if item.writing:
                item.obj.erase()

    def expire(self, now):
        self._advance(now)
        expired = [token for token, item in self.sessions.items() if item.deadline <= now]
        for token in expired:
            self._discard(token)
        self.counts["expired"] += len(expired)
        return expired

    def _receive(self, session, packet, now):
        item = self.sessions.get(session)
        if item and item.deadline <= now:
            self._discard(session)
            self.counts["expired"] += 1
            return [b""]
        op = packet[:2]
        key = None
        ram_session = isinstance(item, _RamTransfer)
        if op in (_RAM_RRQ, _RAM_WRQ):
            if len(packet) <= 512:
                key = RAM_NAMES.get(packet[2:].partition(b"\0")[0])
            if key:
                self.counts[key + ("_wrq" if op == _RAM_WRQ else "_rrq")] += 1
            elif (op == _RAM_RRQ and not ram_session and len(packet) > 2
                  and not packet[2:512].lower().startswith(b"/readwrite/")):
                return super()._receive(session, packet, now)
        elif not ram_session and op != _RAM_DATA:
            return super()._receive(session, packet, now)
        try:
            if op in (_RAM_WRQ, _RAM_RRQ) and not key:
                raise PrRefusal(2)
            if item is None:
                if not key:
                    raise PrRefusal(5)
                # Multiple readers are safe. Never replace a buffer in use.
                for other in self.sessions.values():
                    if (isinstance(other, _RamTransfer) and key == other.key and
                            (other.writing or op == _RAM_WRQ)):
                        raise PrRefusal(2)
                item = self.sessions[session] = _RamTransfer(self.objects[key], key, packet, now)
                return [item.response()]
            if not ram_session:
                raise PrRefusal(5)
            return self._continue(session, item, packet, now)
        except PrRefusal:
            self._discard(session)
            self.counts["ram_denied"] += 1
            raise

    def _continue(self, token, item, packet, now):
        op = packet[:2]
        if op == _RAM_ERROR and len(packet) >= 4:
            if (not item.writing and not item.last and item.size_hint is not None
                    and packet[2:4] == b"\x00\x09"):
                del self.sessions[token]
                self.counts["ram_stat_done"] += 1
            else:
                self._discard(token)
            return [b""]
        progress = False
        if op in (_RAM_RRQ, _RAM_WRQ):
            if packet != item.request:
                raise PrRefusal(5)
        elif item.writing and op == _RAM_DATA and 4 <= len(packet) <= 1024:
            progress = item.receive_data(packet, int.from_bytes(packet[2:4], "big"))
            if item.obj.size is not None:
                del self.sessions[token]
                self.counts[item.key + "_written"] += 1
                return [item.response(), b""]
        elif not item.writing and op == _RAM_ACK and len(packet) == 4:
            number = int.from_bytes(packet[2:], "big")
            if number > item.last:
                raise PrRefusal(4)
            if number == item.final:
                del self.sessions[token]
                self.counts[item.key + "_read"] += 1
                return [b""]
            if number < item.last - 1:
                return []
            if number == item.last:
                item.last += 1
                progress = True
        else:
            raise PrRefusal(4)
        if progress:
            item.deadline = now + item.idle
        else:
            self.counts["ram_replayed"] += 1
        return [item.response()]
