/* SPDX-License-Identifier: GPL-2.0-only */
/* PID 1 for an isolated QEMU virt machine. Never run in the host namespace. */
#ifndef __aarch64__
#error "The test guest must be built for AArch64"
#endif
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/module.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/syscall.h>
#include <sys/utsname.h>
#include <termios.h>
#include <unistd.h>

static void check(bool ok, const char *msg)
{
    if (ok)
        return;
    dprintf(2, "FAIL VM %s (%s)\n", msg, strerror(errno));
    /* A failed guest init is a test failure, never reboot a real machine. */
    _exit(1);
}

static bool contains(const char *path, const char *needle)
{
    char buf[2048] = {0};
    int fd = open(path, O_RDONLY);
    if (fd < 0)
        return false;
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    return n > 0 && strstr(buf, needle);
}

static void load(const char *file, const char *name)
{
    char path[128];
    snprintf(path, sizeof(path), "/sys/module/%s", name);
    check(access(path, F_OK) && errno == ENOENT, "module already present");
    int fd = open(file, O_RDONLY | O_CLOEXEC);
    check(fd >= 0, file);
    int flags = strstr(file, ".ko.zst") ? MODULE_INIT_COMPRESSED_FILE : 0;
    check(syscall(SYS_finit_module, fd, "", flags) == 0, file);
    close(fd);
    check(!access(path, F_OK) && contains("/proc/modules", name), "module not present");
}

static void unload(const char *file, const char *name)
{
    char path[128];
    snprintf(path, sizeof(path), "/sys/module/%s", name);
    check(syscall(SYS_delete_module, name, O_NONBLOCK) == 0, "unload");
    check(access(path, F_OK) && errno == ENOENT, "module remains loaded");
    dprintf(1, "PASS module %s %s\n", file, name);
}

static void exercise(const char *file, const char *name)
{
    load(file, name);
    unload(file, name);
}

static void wireless(void)
{
    /* No interfaces or radio hardware are exposed. Keep this separate
       from the optional modem's uncompressed MHI and QRTR modules. */
    static const char *const set[][2] = {
        {"/pwrseq-qcom-wcn.ko.zst", "pwrseq_qcom_wcn"},
        {"/pci-pwrctrl-pwrseq.ko.zst", "pci_pwrctrl_pwrseq"},
        {"/rfkill.ko.zst", "rfkill"}, {"/libarc4.ko.zst", "libarc4"},
        {"/mhi.ko.zst", "mhi"}, {"/qrtr.ko.zst", "qrtr"},
        {"/qrtr-mhi.ko.zst", "qrtr_mhi"},
        {"/cfg80211.ko.zst", "cfg80211"}, {"/mac80211.ko.zst", "mac80211"},
        {"/ath11k.ko.zst", "ath11k"}, {"/ath11k_pci.ko.zst", "ath11k_pci"},
        {"/bluetooth.ko.zst", "bluetooth"}, {"/btbcm.ko.zst", "btbcm"},
        {"/btqca.ko.zst", "btqca"}, {"/hci_uart.ko.zst", "hci_uart"},
    };
    size_t i = 0;
    for (; i < sizeof(set)/sizeof(set[0]); i++)
        load(set[i][0], set[i][1]);
    while (i) {
        --i;
        unload(set[i][0], set[i][1]);
    }
}

static void cellular(void)
{
    /* The virt device tree has no modem. No firmware, PCI passthrough or
       command line module options are supplied. */
    static const char *const set[][2] = {
        {"/mhi.ko", "mhi"}, {"/qrtr.ko", "qrtr"}, {"/rmnet.ko", "rmnet"},
        {"/alioth_sahara.ko", "alioth_sahara"}, {"/qrtr-mhi.ko", "qrtr_mhi"},
        {"/mhi_net.ko", "mhi_net"}, {"/mhi_pci_generic.ko", "mhi_pci_generic"},
    };
    size_t i = 0;
    for (; i < sizeof(set)/sizeof(set[0]); i++)
        load(set[i][0], set[i][1]);
    check(contains("/sys/module/mhi_pci_generic/parameters/alioth_sdx55m", "N\n"),
          "modem upload gate not disabled");
    while (i) {
        --i;
        unload(set[i][0], set[i][1]);
    }
}

int main(void)
{
    struct utsname uts;
    if (getpid() != 1 || access("/alioth-test-guest", F_OK))
        return 2;
    check(!mount("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL), "proc");
    check(!mount("sysfs", "/sys", "sysfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL), "sysfs");
    check(contains("/proc/cmdline", "alioth.testguest=1") &&
          contains("/sys/firmware/devicetree/base/compatible", "linux,dummy-virt"), "unexpected machine");
    check(!uname(&uts) && !strcmp(uts.release, "7.2.0") &&
          !strcmp(uts.machine, "aarch64"), "unsupported uname");
    load("/qcom-vadc-common.ko.zst", "qcom_vadc_common");
    exercise("/qcom-spmi-adc5.ko.zst", "qcom_spmi_adc5");
    exercise("/qcom-spmi-adc-tm5.ko.zst", "qcom_spmi_adc_tm5");
    exercise("/qcom-spmi-temp-alarm.ko.zst", "qcom_spmi_temp_alarm");
    unload("/qcom-vadc-common.ko.zst", "qcom_vadc_common");
    if (!access("/qcom_fg.ko", F_OK))
        exercise("/qcom_fg.ko", "qcom_fg");
    if (!access("/gauge.ko", F_OK)) {
        load("/gauge.ko", "qcom_fg");
        check(contains("/sys/module/qcom_fg/parameters/report_empty", "N\n"),
              "empty-battery reporting not opt-in");
        unload("/gauge.ko", "qcom_fg");
    }
    if (!access("/ft8756.ko", F_OK))
        exercise("/ft8756.ko", "ft8756");
    if (!access("/recovery.ko", F_OK))
        exercise("/recovery.ko", "ft8756");
    if (!access("/rc-core.ko", F_OK)) {
        load("/rc-core.ko", "rc_core");
        exercise("/ir-spi.ko", "ir_spi");
        unload("/rc-core.ko", "rc_core");
        load("/aw8697.ko", "aw8697");
        check(contains("/sys/module/aw8697/parameters/allow_calibration", "N\n"),
              "active calibration not opt-in");
        unload("/aw8697.ko", "aw8697");
    }
    wireless();
    if (!access("/mhi.ko", F_OK))
        cellular();
    dprintf(1, "PASS VM boot %s %s\n", uts.release, uts.machine);
    /* PL011 can still have queued characters when QEMU handles PSCI. */
    tcdrain(STDOUT_FILENO);
    usleep(300000);
    reboot(RB_POWER_OFF);
    return 1;
}
