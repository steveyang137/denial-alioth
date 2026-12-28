"""Parse one atomic driver snapshot. Only aggregate counters leave the trial."""

FLOW_FIELDS = (
    "resume_direct", "resume_control", "resume_other", "resume_other_control",
    "resume_invalid", "resume_ambiguous", "confirm_requested", "tx_queued",
    "tx_data_queued", "qrtr_waits", "mhi_waits", "lock_waits",
)
FLOW_BLOCKS = ("none", "qrtr", "mhi", "device")


def ram_stats():
    raw, newline, flow = status(RAM_STATS).partition("\n")
    result = parse_ram_counts(raw + newline)
    ensure(re.fullmatch(r"(?:[0-9]{1,10} ){12}[0-3]\n", flow), "flow_format")
    *values, blocked = map(int, flow.split())
    counts = dict(zip(FLOW_FIELDS, values))
    ensure(max(values) < 2**32 and len(counts) == len(FLOW_FIELDS), "flow_range")
    ensure(counts["tx_data_queued"] <= counts["tx_queued"] <= 100000 and
           counts["resume_control"] <= counts["confirm_requested"] <= counts["tx_queued"] // 5,
           "flow_balance")
    if blocked:
        counter = ("qrtr_waits", "mhi_waits", "lock_waits")[blocked - 1]
        ensure(counts[counter] > 0, "flow_reason")
    result.update(counts, tx_blocked=FLOW_BLOCKS[blocked])
    return result
