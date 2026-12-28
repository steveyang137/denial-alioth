/* SPDX-License-Identifier: GPL-2.0-only */
/* Included only in the virtual guest PID 1, after the machine checks. */
#define SLOT "/sys/bus/pci/devices/0002:01:00.0"

static void expect_blocked(const char *file, const char *module)
{
    int fd = open(file, O_RDONLY | O_CLOEXEC);
    int flags = strstr(file, ".ko.zst") ? MODULE_INIT_COMPRESSED_FILE : 0;
    check(fd >= 0, file);
    check(syscall(SYS_finit_module, fd, "", flags) == -1 && errno == EPERM, module);
    close(fd);
    check(!contains("/proc/modules", module), "forbidden module loaded");
}

static void test_slot(void)
{
    bool hold = contains("/proc/cmdline", "alioth.hold=1");
    char path[256];
    check(contains(SLOT "/vendor", "0x1b36") && contains(SLOT "/device", "0x000d"),
          "QEMU xHCI endpoint not enumerated");
    check(contains(SLOT "/of_node/status", hold ? "disabled" : "okay"), "wrong endpoint status");
    ssize_t n = readlink(SLOT "/driver", path, sizeof(path) - 1);
    if (hold) {
        check(n < 0 && errno == ENOENT, "unexpected binding");
    } else {
        check(n > 0 && n < (ssize_t)sizeof(path) - 1, "missing control driver");
        path[n] = 0;
        check(strstr(path, "/xhci_hcd") != NULL, "wrong control driver");
    }
    load("/mhi.ko.zst", "mhi");
    if (contains("/proc/cmdline", "alioth.block=1")) {
        check(contains("/sys/module/kernel/parameters/module_blacklist",
                       "mhi_pci_generic,alioth_sahara"), "missing kernel blacklist");
        expect_blocked("/mhi_pci_generic.ko.zst", "mhi_pci_generic");
        expect_blocked("/candidate.ko", "mhi_pci_generic");
        expect_blocked("/alioth_sahara.ko", "alioth_sahara");
        dprintf(1, "PASS blocked stock, guard4 and Sahara\n");
    } else {
        exercise("/mhi_pci_generic.ko.zst", "mhi_pci_generic");
        exercise("/candidate.ko", "mhi_pci_generic");
        exercise("/alioth_sahara.ko", "alioth_sahara");
        dprintf(1, "PASS loadable stock, guard4 and Sahara\n");
    }
    unload("/mhi.ko.zst", "mhi");
    exercise("/panel.ko.zst", "panel_samsung_ams667xx01");
    dprintf(1, "PASS virtual PCI slot visible, driver=%s\n", hold ? "none" : "xhci");
}
