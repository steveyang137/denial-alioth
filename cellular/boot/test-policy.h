/* SPDX-License-Identifier: GPL-2.0-only */
/* Included only after the QEMU-specific PID 1 checks in alioth-vm-init.c. */
#include <sys/inotify.h>
#include <sys/stat.h>
#include "test-slot.h"

#define CUSTOM_PATH "/run/alioth-x55"
#define DB "regulatory.db"
#define MARKER "/sys/firmware/devicetree/base/chosen/denial,x55-boot"

static void exact(const char *path, const char *expected, size_t size)
{
    char buf[128];
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    check(fd >= 0 && size < sizeof(buf) && read(fd, buf, sizeof(buf)) == (ssize_t)size &&
          !memcmp(buf, expected, size), path);
    close(fd);
}

static int watch_directory(const char *path)
{
    int fd = inotify_init1(IN_CLOEXEC | IN_NONBLOCK);
    check(fd >= 0 && inotify_add_watch(fd, path, IN_OPEN) >= 0, "guest firmware watch");
    return fd;
}

static int begin_policy(void)
{
    if (!contains("/proc/cmdline", "alioth.trial=1")) {
        check(access(MARKER, F_OK) && errno == ENOENT, "marker on control");
        test_slot();
        return -1;
    }
    exact(MARKER, "v1", sizeof("v1"));
    exact(SLOT "/vendor", "0x1b36\n", 7);
    exact(SLOT "/device", "0x000d\n", 7);
    exact(SLOT "/of_node/qcom,flashless", "", 0);
    exact(SLOT "/of_node/../aspm-no-l0s", "", 0);
    check(access(SLOT "/of_node/status", F_OK) && errno == ENOENT, "explicit endpoint status");
    char driver[256];
    ssize_t n = readlink(SLOT "/driver", driver, sizeof(driver) - 1);
    check(n > 0 && n < (ssize_t)sizeof(driver) - 1, "control PCI driver absent");
    driver[n] = 0;
    check(strstr(driver, "/xhci_hcd") != NULL, "incorrect control PCI driver");
    dprintf(1, "PASS virtual PCI slot visible, driver=xhci\n");

    exact("/sys/module/kernel/parameters/module_blacklist", "mhi_pci_generic\n",
          strlen("mhi_pci_generic\n"));
    exact("/sys/module/firmware_class/parameters/path", CUSTOM_PATH "\n", strlen(CUSTOM_PATH "\n"));
    load("/mhi.ko.zst", "mhi");
    expect_blocked("/mhi_pci_generic.ko.zst", "mhi_pci_generic");
    expect_blocked("/candidate.ko", "mhi_pci_generic");
    exercise("/alioth_sahara.ko", "alioth_sahara");
    unload("/mhi.ko.zst", "mhi");
    exercise("/panel.ko.zst", "panel_samsung_ams667xx01");
    dprintf(1, "PASS stock and guard4 blocked, Sahara loadable\n");

    /* Early boot has a custom path configured before that directory exists. */
    check(access(CUSTOM_PATH, F_OK) && errno == ENOENT, "custom path already present");
    return watch_directory("/lib/firmware");
}

static void expect_opens(int fd, const char *path)
{
    unsigned int opened = 0;
    for (int attempt = 0; attempt < 100 && opened != 3; ++attempt) {
        _Alignas(struct inotify_event) char buf[1024];
        ssize_t n = read(fd, buf, sizeof(buf));
        if (n < 0 && errno == EAGAIN) {
            usleep(10000);
            continue;
        }
        check(n > 0, "watch read failed");
        for (char *p = buf; p < buf + n;) {
            const struct inotify_event *e = (void *)p;
            check(e->len && (e->mask & IN_OPEN) && p + sizeof(*e) + e->len <= buf + n, "watch event");
            if (!strcmp(e->name, DB))
                opened |= 1;
            if (!strcmp(e->name, DB ".p7s"))
                opened |= 2;
            p += sizeof(*e) + e->len;
        }
    }
    close(fd);
    check(opened == 3, "firmware loader did not open both files");
    dprintf(1, "PASS cfg80211 opened database and signature under %s\n", path);
}

static void finish_policy(int fd)
{
    if (fd < 0)
        return;
    expect_opens(fd, "/lib/firmware");
    /* Move only the virtual guest's normal cfg80211 validation files. */
    check(!mkdir("/run", 0755) && !mkdir(CUSTOM_PATH, 0700), "guest firmware directory");
    check(!rename("/lib/firmware/" DB, CUSTOM_PATH "/" DB) &&
          !rename("/lib/firmware/" DB ".p7s", CUSTOM_PATH "/" DB ".p7s"), "guest firmware move");
    fd = watch_directory(CUSTOM_PATH);
    wireless();
    expect_opens(fd, CUSTOM_PATH);
}
