#!/usr/bin/env python3
"""Exercise both QRTR resume paths with the fixed public sample. No hardware."""
import ctypes
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def build_peer(work):
    test = runpy.run_path(str(ROOT / "tests/test_alioth_cellular_radio_flow.py"))
    fixture = test["FlowTransport"]()
    try:
        fixture.stage(work)
    finally:
        fixture.doCleanups()
    shutil.copyfile(HERE / "test-flow-reference.c", work / "test-flow-reference.c")
    subprocess.run(["cc", "-shared", "-fPIC", "-std=gnu11", "-Werror", "-Wall", "-Wextra",
                    "-Wno-unused-parameter", "-O2", "test-flow-reference.c", "-o", "peer.so"],
                   cwd=work, check=True, timeout=30)
    lib = ctypes.CDLL(str(work / "peer.so"))
    block = [ctypes.c_char_p, ctypes.c_uint]
    lib.peer_begin.argtypes = lib.peer_results.argtypes = []
    lib.peer_begin.restype = lib.peer_receive.restype = lib.peer_check.restype = None
    lib.peer_receive.argtypes = lib.peer_segment.argtypes = block
    lib.peer_segment.restype = ctypes.c_int
    lib.peer_check.argtypes = block + [ctypes.c_int]
    lib.peer_results.restype = ctypes.c_char_p
    return lib


def run(peer, control):
    # Each run gets its own globals. Only the pinned reference reader may
    # open a real file. The trial sees a synthetic configuration attribute.
    reference = runpy.run_path(str(HERE / "pr_reference.py"))
    require = reference["require"]
    ns = {}
    exec(runpy.run_path(str(HERE / "bundle_flow.py"))["flow_library"](), ns)

    class Port:
        O_CLOEXEC = O_NOFOLLOW = O_WRONLY = 0

        def open(self, path, flags):
            require(path == ns["PR_CONFIG"] and flags == 0)
            return 1

        def write(self, fd, wire):
            require(fd == 1)
            return peer.peer_segment(wire, len(wire))

        def close(self, fd):
            require(fd == 1)

    class Exchange(ns["RamService"]):
        def handle(self, token, packet, now):
            require(token == 1)
            peer.peer_receive(packet, len(packet))
            replies = super().handle(token, packet, now)
            for answer in replies:
                ns["pr_send"](token, answer)
                peer.peer_check(answer, len(answer), control)
            return replies

    ns.update(os=Port(), pr_read=reference["PR"]["pr_read"])
    reference["SERVICE"]["PrService"] = Exchange
    peer.peer_begin()
    proof = reference["reference"]()
    raw = peer.peer_results().decode("ascii")
    ns["status"] = lambda _: raw
    counts = ns["ram_stats"]()
    target = "resume_control" if control else "resume_direct"
    require(counts["rrq_in"] == counts["rrq_delivered"] == 1013)
    require(counts["tx_data_queued"] == 5539 and counts["tx_queued"] == 6552)
    require(counts["confirm_requested"] == counts[target] == 893)
    require(not any(counts[k] for k in ("rrq_pending", "rrq_stale", "wrq_in", "qrtr_waits",
                                        "mhi_waits", "lock_waits", "resume_ambiguous")))
    return dict(mode=target, **proof, **counts)


def main():
    if len(sys.argv) != 1:
        sys.exit("Only the fixed offline reference is supported. No arguments accepted.")
    with tempfile.TemporaryDirectory() as tmp:
        peer = build_peer(Path(tmp))
        for control in (False, True):
            print(json.dumps(run(peer, control), sort_keys=True))


if __name__ == "__main__":
    main()
