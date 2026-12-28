"""Bounded, read-only TFTP for the isolated modem_pr trial.

The trial library supplies pr_read. The kernel owns routing and token lifetime.
Only the counters from summary() may leave the supervised process.
"""
import math as pr_math
import re as pr_re


PR_PREFIXES = (
    b"/readonly/firmware/image/modem_pr/",
    b"/readonly/firmware/modem_pr/",
    b"/readonly/vendor/firmware_mnt/image/modem_pr/",
    b"/readonly/vendor/firmware/modem_pr/",
)
PR_OPTIONS = {
    b"blksize": (8, 65464),
    b"timeoutms": (1, 255000),
    b"tsize": (0, 0),
    b"wsize": (1, 65535),
    b"windowsize": (1, 65535),
    b"rsize": (1, 4 << 20),
    b"seek": (0, 4 << 20),
}


class PrRefusal(Exception):
    """Peer input rejected. Never include the request in the diagnostic."""


def pr_options(fields, size):
    if len(fields) % 2:
        raise PrRefusal(8)
    seen = set()
    options = {}
    for key, value in zip(fields[::2], fields[1::2]):
        key = key.lower()
        if not pr_re.fullmatch(rb"[a-z0-9_-]+", key) or not value or key in seen:
            raise PrRefusal(8)
        seen.add(key)
        if key not in PR_OPTIONS:
            continue
        low, high = PR_OPTIONS[key]
        if len(value) > 10 or not value.isdigit() or not low <= int(value) <= high:
            raise PrRefusal(8)
        options[key] = int(value)
    if b"tsize" in options:
        options[b"tsize"] = size
    if b"blksize" in options:
        options[b"blksize"] = min(options[b"blksize"], 8192)
    if b"wsize" in options and b"windowsize" in options:
        raise PrRefusal(8)
    for key in (b"wsize", b"windowsize"):
        if key in options:
            options[key] = min(options[key], 4)
    return options


class PrTransfer:
    def __init__(self, files, packet):
        if len(packet) > 512 or not packet.endswith(b"\0"):
            raise PrRefusal(4)
        parts = packet[2:-1].split(b"\0")
        if len(parts) < 2 or parts[1].lower() != b"octet":
            raise PrRefusal(4)
        name = parts[0].lower()
        for prefix in PR_PREFIXES:
            if name.startswith(prefix):
                name = name[len(prefix):]
                break
        else:
            raise PrRefusal(2)
        if not pr_re.fullmatch(rb"(?:[a-z0-9_-]+/)*[a-z0-9_-]+(?:\.[a-z0-9_-]+)?", name):
            raise PrRefusal(2)
        self.path = name.decode("ascii")
        if self.path not in files:
            raise PrRefusal(1)
        size = files[self.path][0]
        if type(size) is not int or not 0 <= size <= 4 << 20:
            raise ValueError("invalid verified file size")
        options = pr_options(parts[2:], size)
        self.offset = options.get(b"seek", 0)
        self.length = options.get(b"rsize", size - self.offset)
        self.block = options.get(b"blksize", 512)
        self.window = options.get(b"wsize", options.get(b"windowsize", 1))
        self.final = self.length // self.block + 1  # including a possible empty DATA
        if self.offset > size or self.offset + self.length > size or self.final > 65535:
            raise PrRefusal(8)
        self.request = packet
        self.stat = b"tsize" in options
        self.oack = b"\x00\x06" + b"".join(
            key + b"\0" + str(value).encode("ascii") + b"\0" for key, value in options.items())
        self.acked = -1 if options else 0  # OACK requires ACK 0 before the first read.
        self.last = 0
        self.retries = 0
        self.idle = min(30.0, max(1.0, options.get(b"timeoutms", 1000) * 0.003))
        self.data = None

    def send(self, reader, files):
        if self.acked == -1:
            return [self.oack]
        if self.data is None:
            # pr_read verifies the entire file. Read the selected range only once.
            data = pr_read(reader, files, self.path, self.offset, self.length)
            if type(data) is not bytes or len(data) != self.length:
                raise ValueError("invalid verified read")
            self.data = data
        self.last = min(self.acked + self.window, self.final)
        packets = []
        for number in range(self.acked + 1, self.last + 1):
            start = (number - 1) * self.block
            packets.append(b"\x00\x03" + number.to_bytes(2, "big") +
                           self.data[start:start + self.block])
        return packets


class PrService:
    def __init__(self, reader, files):
        self.reader = reader
        self.files = files
        self.sessions = {}
        self.counts = dict(rrq=0, pr_opened=0, missing=0, denied=0, invalid=0,
                           data_packets=0, data_bytes=0, completed=0, stat_done=0,
                           cancelled=0, expired=0, replayed=0)
        self.now = 0
        self.closed = False

    def close(self):
        self.sessions.clear()
        self.reader = self.files = None
        self.closed = True

    def summary(self):
        return dict(self.counts, active=len(self.sessions))

    def _advance(self, now):
        if (self.closed or type(now) not in (float, int) or not pr_math.isfinite(now)
                or now < self.now):
            raise ValueError("invalid service state")
        self.now = now

    def expire(self, now):
        self._advance(now)
        tokens = [key for key, item in self.sessions.items() if item.deadline <= now]
        for key in tokens:
            del self.sessions[key]
        self.counts["expired"] += len(tokens)
        return tokens

    def handle(self, session, packet, now):
        """Return a response batch. Its optional trailing b'' only releases a token."""
        self._advance(now)
        if type(session) is not int or not 1 <= session <= 8 or type(packet) is not bytes:
            raise ValueError("invalid transport input")
        try:
            return self._receive(session, packet, now)
        except PrRefusal as exc:
            self.sessions.pop(session, None)
            code = exc.args[0]
            self.counts[{1: "missing", 2: "denied"}.get(code, "invalid")] += 1
            return [b"\x00\x05" + code.to_bytes(2, "big") + b"refused\0", b""]
        except (OSError, ValueError):
            # Local integrity or I/O failures stop *all* service, even on retry.
            self.close()
            raise ValueError("verified read failed") from None

    def _receive(self, session, packet, now):
        item = self.sessions.get(session)
        op = packet[:2]
        if item and item.deadline <= now:
            del self.sessions[session]
            self.counts["expired"] += 1
            return [b""]
        if op == b"\x00\x05" and len(packet) >= 4:
            self.sessions.pop(session, None)
            stat = item and item.acked == -1 and item.stat and packet[2:4] == b"\x00\x09"
            self.counts["stat_done" if stat else "cancelled"] += 1
            return [b""]
        if op == b"\x00\x01":
            self.counts["rrq"] += 1
            if item is None:
                item = self.sessions[session] = PrTransfer(self.files, packet)
                self.counts["pr_opened"] += 1
                item.deadline = now + item.idle
            elif packet != item.request:
                raise PrRefusal(5)
            else:
                item.retries += 1
        elif op == b"\x00\x04" and len(packet) == 4:
            if item is None:
                raise PrRefusal(5)
            ack = int.from_bytes(packet[2:], "big")
            if ack > item.last:
                raise PrRefusal(4)
            if ack == item.final:
                del self.sessions[session]
                self.counts["completed"] += 1
                return [b""]
            if ack < item.acked:
                return []
            if ack == item.acked:
                item.retries += 1
            else:
                item.acked = ack
                item.retries = 0
                item.deadline = now + item.idle
        else:
            raise PrRefusal(2 if op == b"\x00\x02" else 4)
        if item.retries > 3:
            raise PrRefusal(4)
        if item.retries:
            self.counts["replayed"] += 1
        packets = item.send(self.reader, self.files)
        if item.acked >= 0:
            self.counts["data_packets"] += len(packets)
            self.counts["data_bytes"] += sum(len(data) - 4 for data in packets)
        return packets
