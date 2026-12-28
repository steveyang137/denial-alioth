// SPDX-License-Identifier: GPL-2.0-only
/* PID 1 only in a diskless ARM64 virt guest with no radio or firmware. */
#ifndef __aarch64__
#error This fixture requires AArch64
#endif
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/module.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/utsname.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { \
    dprintf(2, "FAIL %d %s errno=%d\n", __LINE__, #x, errno); _exit(1); \
} } while (0)
#define PARAM "/sys/module/alioth_x55_pci/parameters/alioth_sdx55m"
#define DRIVER "/sys/bus/pci/drivers/alioth-x55-pci"

void test_selector(void);

static void expect(const char *path, const char *value, size_t count)
{
    char data[64];
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    CHECK(fd >= 0 && read(fd, data, sizeof(data)) == (ssize_t)count);
    CHECK(!memcmp(data, value, count) && !close(fd));
}

static void load(const char *file)
{
    int fd = open(file, O_RDONLY | O_CLOEXEC);
    int flags = strstr(file, ".ko.zst") ? MODULE_INIT_COMPRESSED_FILE : 0;
    CHECK(fd >= 0);
    CHECK(syscall(SYS_finit_module, fd, "", flags) == 0);
    CHECK(!close(fd));
}

static void empty_bus(void)
{
    DIR *dir = opendir("/sys/bus/mhi/devices");
    CHECK(dir);
    struct dirent *entry;
    errno = 0;
    while ((entry = readdir(dir)) != NULL)
        CHECK(!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, ".."));
    CHECK(!errno && !closedir(dir));
}

int main(void)
{
    struct stat st;
    struct utsname uts;
    if (getpid() != 1 || getuid() || access("/x55-guest-only", F_OK))
        return 2;
    setvbuf(stdout, NULL, _IONBF, 0);
    CHECK(!mount("sysfs", "/sys", "sysfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL));
    expect("/sys/firmware/devicetree/base/compatible", "linux,dummy-virt", sizeof("linux,dummy-virt"));
    CHECK(!uname(&uts) && !strcmp(uts.release, "7.2.0") && !strcmp(uts.machine, "aarch64"));
    test_selector();
    if (!access("/mhi.ko.zst", F_OK)) {
        load("/mhi.ko.zst");
        load("/qrtr.ko.zst");
        load("/qrtr-mhi.ko.zst");
        puts("PASS stock dependencies");
    } else {
        load("/mhi.ko");
        load("/qrtr.ko");
        load("/qrtr-mhi.ko");
        puts("PASS rebuilt dependencies");
    }
    empty_bus();
    load("/rmnet.ko");
    load("/mhi_net.ko");
    load("/alioth_sahara.ko");
    load("/alioth_x55_pci.ko");
    CHECK(!stat(PARAM, &st) && (st.st_mode & 0777) == 0400);
    expect(PARAM, "N\n", 2);
    CHECK(!access(DRIVER, F_OK));
    CHECK(!access("/sys/bus/mhi/drivers/alioth_sahara", F_OK));
    CHECK(!access("/sys/bus/mhi/drivers/mhi_net", F_OK));
    CHECK(!access("/sys/bus/mhi/drivers/qcom_mhi_qrtr", F_OK));
    CHECK(access("/sys/module/mhi_pci_generic", F_OK) && errno == ENOENT);
    empty_bus();
    int fd = socket(AF_QIPCRTR, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    CHECK(fd >= 0 && !close(fd));
    puts("PASS PCI and MHI drivers registered, gate N 0400, QRTR socket, no endpoints");
    const char *names[] = {"alioth_x55_pci", "alioth_sahara", "mhi_net", "rmnet",
                           "qrtr_mhi", "qrtr", "mhi"};
    for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
        CHECK(!syscall(SYS_delete_module, names[i], O_NONBLOCK));
        char path[128];
        snprintf(path, sizeof(path), "/sys/module/%s", names[i]);
        CHECK(access(path, F_OK) && errno == ENOENT);
    }
    CHECK(access(DRIVER, F_OK) && errno == ENOENT);
    puts("PASS seven modules unloaded");
    usleep(300000);
    reboot(RB_POWER_OFF);
    return 1;
}
