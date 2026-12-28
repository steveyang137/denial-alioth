#!/usr/bin/env python3
"""Report only K40 PCIe2 discovery facts from cached sysfs attributes."""
import argparse
import json
from pathlib import Path

RC = "soc@0/pcie@1c10000"
PORT = RC + "/pcie@0"
EP = PORT + "/wwan@0"
PHY = "soc@0/phy@1c16000"
BLOCKED = {b"mhi_pci_generic", b"alioth_sahara"}


def read(path):
    try:
        with path.open("rb") as handle:
            data = handle.read(257)
        return data if len(data) <= 256 else None
    except OSError:
        return None


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def matches(path, value):
    actual = read(path)
    return None if actual is None else actual == value


def same_node(path, node):
    try:
        return path.is_symlink() and path.samefile(node)
    except OSError:
        return None


def both(*values):
    if False in values:
        return False
    return None if None in values else True


def absent(path):
    state = present(path)
    return None if state is None else not state


def identify(device, prefix, expected):
    return both(matches(device / (prefix + "vendor"), b"0x17cb\n"),
                matches(device / (prefix + "device"), expected))


def snapshot(sysfs):
    dt = sysfs / "firmware/devicetree/base"
    pci = sysfs / "bus/pci/devices"
    root = pci / "0002:00:00.0"
    slot = pci / "0002:01:00.0"
    board = read(dt / "compatible")
    if not board or board.split(b"\0", 1)[0] != b"xiaomi,alioth":
        return {"stage": "board_unconfirmed"}
    rc = read(dt / RC / "status")
    if rc != b"okay\0":
        return {"stage": "pcie2_disabled" if rc == b"disabled\0" else "controller_unconfirmed"}
    if not both(matches(dt / PHY / "status", b"okay\0"),
                matches(dt / RC / "linux,pci-domain", (2).to_bytes(4, "big")),
                matches(dt / PORT / "aspm-no-l0s", b""),
                matches(dt / "aliases/alioth-modem", ("/" + EP).encode() + b"\0"),
                matches(dt / EP / "compatible", b"pci17cb,0306\0"),
                matches(dt / EP / "reg", (0x10000).to_bytes(4, "big") + bytes(16)),
                matches(dt / EP / "status", b"disabled\0"),
                present(dt / EP / "qcom,flashless") is False):
        return {"stage": "not_probe_tree"}

    block = read(sysfs / "module/kernel/parameters/module_blacklist")
    result = {
        "stage": "incomplete",
        "kernel_block": None if block is None else BLOCKED <= set(block.strip().split(b",")),
        "modules_absent": (both(*(absent(sysfs / "module" / name.decode()) for name in BLOCKED))
                           if (sysfs / "module").is_dir() else None),
        "root_port": None, "endpoint": None, "x55": None, "subsystem_17cb_010c": None,
        "of_node_matches": None, "driver_bound": None,
    }
    if not pci.is_dir():
        return result
    result["root_port"], result["endpoint"] = present(root), present(slot)
    if result["endpoint"] is True:
        result["driver_bound"] = present(slot / "driver")
        result["x55"] = identify(slot, "", b"0x0306\n")
        if result["x55"]:
            result["subsystem_17cb_010c"] = identify(slot, "subsystem_", b"0x010c\n")
        result["of_node_matches"] = both(same_node(root / "of_node", dt / PORT),
                                          same_node(slot / "of_node", dt / EP))
    if result["driver_bound"] or result["kernel_block"] is False or result["modules_absent"] is False:
        result["stage"] = "unexpected_binding_or_policy"
    elif result["root_port"] is False:
        result["stage"] = "root_port_missing"
    elif result["endpoint"] is False:
        result["stage"] = "endpoint_missing"
    elif False in (result["x55"], result["subsystem_17cb_010c"], result["of_node_matches"]):
        result["stage"] = "wrong_endpoint_or_tree"
    elif (result["root_port"] and result["x55"] and result["subsystem_17cb_010c"]
          and result["of_node_matches"]
          and result["driver_bound"] is False and result["kernel_block"] and result["modules_absent"]
          and present(slot) is True and present(slot / "driver") is False):
        result["stage"] = "x55_visible_unbound"
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--snapshot", action="store_true", required=True)
    parser.parse_args()
    print(json.dumps(snapshot(Path("/sys")), sort_keys=True))
