"""Distinguish BHI, the SBL image exchange and a working AMSS channel."""
import ctypes
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import time
from contextlib import contextmanager

PCI_DRIVER = Path("/sys/bus/pci/drivers/alioth-x55-pci")
SAHARA_DRIVER = Path("/sys/bus/mhi/drivers/alioth_sahara")
PARAM = Path("/sys/module/alioth_x55_pci/parameters/alioth_sdx55m")
IMAGE_IDS = dict(X55, **{"efs1.bin": 16, "efs2.bin": 17, "efs3.bin": 20, "mdmddr.mbn": 34})
IDENTIFIERS = set(IMAGE_IDS.values())
CLIENT = re.compile(r"sbl=([01]) amss=([01]) requested=([0-9a-f]{16}) ended=([0-9a-f]{16}) "
                    r"last=(\d{1,2}) unknown=(\d{1,2}) "
                    r"error=(none|probe|queue|transfer|protocol|image_id|range|missing|end_image)\n")
PHASES = {"idle", "claim", "irq", "register", "prepare", "check_pbl", "bhi", "amss", "failed"}
STATES = {"firmware_error", "controller_error", "pbl", "sbl", "amss", "transition"}


def emit(**record):
    print("K40-X55 " + json.dumps(record, separators=(",", ":"), sort_keys=True), flush=True)


def status(path):
    st = path.lstat()
    ensure(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o400 and st.st_uid == 0,
           "status_mode")
    return path.read_text("ascii")


def parse_client(text):
    value = CLIENT.fullmatch(text)
    ensure(value, "client_status")
    sbl, amss, requested, ended, last, unknown, error = value.groups()
    def ids(bits):
        result = {i for i in range(64) if int(bits, 16) & 1 << i}
        ensure(result <= IDENTIFIERS, "client_ids")
        return sorted(result)
    first, done = ids(requested), ids(ended)
    ensure(set(done) <= set(first) and int(last) in (first or [0]) and int(unknown) < 64
           and int(amss) <= int(sbl), "client_sequence")
    return dict(sbl=int(sbl), amss=int(amss), requested=first, ended=done,
                last=int(last), unknown=int(unknown), error=error)


def decode_event(data, parent):
    parts = data.split(b"\0")
    prefix = b"change@" + parent + b"/"
    if not parts[0].startswith(prefix):
        return None
    name = parts[0][len(prefix):]
    if not re.fullmatch(rb"mhi[0-9]+", name):
        return None
    values = [v for v in parts if v.startswith(b"EXEC_ENV=")]
    if not values:
        return None
    ensure(len(values) == 1 and b"ACTION=change" in parts and
           b"DEVPATH=" + parent + b"/" + name in parts, "mhi_event")
    return name.decode("ascii"), {b"EXEC_ENV=SECONDARY BOOTLOADER": "sbl",
                                   b"EXEC_ENV=MISSION MODE": "amss"}.get(values[0], "unexpected")


def file_events(data):
    pos, result = 0, set()
    while pos < len(data):
        _, mask, _, size = struct.unpack_from("=iIII", data, pos)
        pos += 16
        ensure(size and pos + size <= len(data) and mask == 0x20, "open_event")
        name = data[pos:pos + size].split(b"\0", 1)[0].decode("ascii")
        ensure(name in IMAGE_IDS, "unknown_open")
        result.add(IMAGE_IDS[name])
        pos += size
    return result


@contextmanager
def watch(directory):
    # Scope IN_OPEN to the sealed directory. Keep only file IDs and the
    # execution-environment events of the single PCIe2 controller.
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    ensure(fd >= 0, "inotify")
    try:
        ensure(libc.inotify_add_watch(fd, bytes(directory), 0x20) >= 0, "open_watch")
        with socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, 15) as bus:
            bus.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            bus.bind((0, 1))
            bus.setblocking(False)
            yield bus, fd
    finally:
        os.close(fd)


def drain(bus, fd, ctrl, phases, opened):
    while True:
        try:
            data, sender = bus.recvfrom(8192)
        except BlockingIOError:
            break
        if sender[0] == 0:
            event = decode_event(data, b"/" + bytes(ctrl.parent.relative_to("/sys")))
            if event:
                name, phase = event
                ensure(name == ctrl.name and phase in ("sbl", "amss") and phase not in phases
                       and (not phases or phases == ["sbl"]), "controller_transition")
                phases.append(phase)
    while True:
        try:
            opened.update(file_events(os.read(fd, 8192)))
        except BlockingIOError:
            return


def controller():
    pci = (PCI_DRIVER / "boot_status")
    phase = status(pci).strip()
    ensure(phase in PHASES, "pci_status")
    emit(phase="probe", driver=phase)
    ensure(phase in ("bhi", "amss") and (SLOT / "driver").samefile(PCI_DRIVER)
           and status(PARAM) == "Y\n", "pci_binding")
    ctrls = [d for d in SLOT.resolve(strict=True).iterdir() if re.fullmatch(r"mhi[0-9]+", d.name)]
    ensure(len(ctrls) == 1, "controller_count")
    return ctrls[0]


def sample(ctrl):
    driver = status(PCI_DRIVER / "boot_status").strip()
    cached = status(SLOT / "x55_state").strip()
    ensure(driver in PHASES and cached in STATES and (SLOT / "driver").samefile(PCI_DRIVER),
           "pci_state")
    client = parse_client(status(SAHARA_DRIVER / "boot_status"))
    ports = {p.name for p in ctrl.iterdir() if p.name.startswith(ctrl.name + "_")}
    sbl, runtime = (ctrl.name + "_" + tag for tag in ("SAHARA", "SAHARA_EFS"))
    ensure(ports <= {sbl, runtime}, "extra_channels")
    bound = (ctrl / runtime / "driver")
    runtime_bound = ports == {runtime} and bound.is_symlink() and bound.samefile(SAHARA_DRIVER)
    return {**client, "driver": driver, "cached": cached, "runtime_bound": runtime_bound}


def ready_amss(state, opened):
    return (state["driver"] == state["cached"] == "amss" and state["runtime_bound"]
            and state["sbl"] == state["amss"] == 1 and state["error"] == "none"
            and not state["unknown"] and state["requested"] == state["ended"]
            and {6, 8} <= set(state["ended"]) and set(state["ended"]) | {21} <= opened)


def observe(handles, started):
    ctrl = controller()
    prior = None
    stable = None
    phases, opened = [], set()
    while (elapsed := time.monotonic() - started) < 65:
        drain(*handles, ctrl, phases, opened)
        state = sample(ctrl)
        power = supply()
        evidence = dict(**state, opened=sorted(opened), events=list(phases))
        if prior != evidence:
            emit(phase="transfer", ms=round(elapsed * 1000), **evidence, **power)
            prior = evidence
        ensure(state["driver"] != "failed" and not state["cached"].endswith("_error"),
               "controller_failed")
        ensure(state["error"] == "none", "sahara_failed")
        if ready_amss(state, opened):
            if stable is None:
                stable = elapsed
            elif elapsed - stable >= 2:
                emit(phase="mission", ms=round(elapsed * 1000), stable_ms=round((elapsed - stable) * 1000),
                     **evidence, **power)
                return
        else:
            ensure(stable is None, "mission_lost")
        time.sleep(0.1)
    raise TrialStop("startup_timeout")
