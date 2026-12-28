"""Aggregate file counters for the same delayed no-SIM trial."""

RAM_STATS = RADIO_DRIVER / "file_stats"
RAM_FIELDS = ("in", "queued", "delivered", "stale", "mcfg", "check")
RAM_RELATION = ("none", "same", "other", "multiple", "unknown")


def ram_protect():
    # The locked process owns both preallocated buffers and transient copies.
    pr_protect()
    libc = ctypes.CDLL(None)
    # PR_SET_DUMPABLE and PR_GET_DUMPABLE. RLIMIT_CORE alone does not cover
    # systems where a pipe receives crash dumps.
    ensure(libc.prctl(4, 0, 0, 0, 0) == 0 and libc.prctl(3, 0, 0, 0, 0) == 0,
           "memory_dump")


def ram_stats():
    raw = status(RAM_STATS)
    ensure(re.fullmatch(r"(?:[0-9]{1,10} ){14}[0-9]{1,10}\n", raw), "stats_format")
    values = tuple(map(int, raw.split()))
    ensure(max(values) < 2**32 and max(values[-2:]) < len(RAM_RELATION), "stats_range")
    counts = {}
    for kind, start in (("rrq", 0), ("wrq", 6)):
        group = values[start:start + 6]
        arrived, queued, delivered, stale, mcfg, check = group
        ensure(delivered + stale <= queued <= arrived and mcfg + check <= arrived
               and queued - delivered - stale <= 64, "stats_sequence")
        counts.update({kind + "_" + key: n for key, n in zip(RAM_FIELDS, group)})
        counts[kind + "_pending"] = queued - delivered - stale
    ensure(counts["rrq_pending"] + counts["wrq_pending"] <= 64 and
           values[12] <= sum(counts[k + "_in"] - counts[k + "_queued"]
                             for k in ("rrq", "wrq")), "stats_balance")
    counts.update(foreign=values[12], hello_source=RAM_RELATION[values[13]],
                  file_source=RAM_RELATION[values[14]])
    return counts


@contextmanager
def ram_managed(reader, files):
    initial = ram_stats()
    ensure(all(v == 0 or v == "none" for v in initial.values()), "prior_file_session")
    service = RamService(reader, files)
    try:
        yield service
    finally:
        service.close()
        ensure(service.closed and not service.sessions and len(service.objects) == 2 and
               all(obj.size is None and len(obj.buffer) == RAM_LIMIT and not any(obj.buffer)
                   for obj in service.objects.values()), "ram_clear")
        emit(phase="ram_clear", buffers_zero=True)


class RamTrial(TrayTrial):
    """Use the exact tray/registration/online policy and only extend reporting."""

    def summary(self, final=False):
        now = self.elapsed()
        if not final and now < self.next_summary:
            return
        counts = dict(self.service.summary(), **ram_stats())
        if final or counts != self.last_summary:
            emit(phase="pr_final" if final else "pr", ms=round(now * 1000), **counts)
            self.last_summary = counts
        self.next_summary = now + 2
