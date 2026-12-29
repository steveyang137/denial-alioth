// SPDX-License-Identifier: GPL-2.0-only
/* Never run on a handset. */
#ifndef __aarch64__
#error "requires an arm64 guest"
#endif
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/module.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/syscall.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { \
    dprintf(2, "FAIL VM %d %s errno=%d\n", __LINE__, #x, errno); _exit(1); \
} } while (0)
#define DEV "/sys/bus/pci/devices/0002:01:00.0"
#define PARAM "/sys/module/guest/parameters/"
#define TREE "/sys/firmware/devicetree/base"

static void expect(const char *path, const char *value, size_t size)
{
    char buf[80];
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    CHECK(fd >= 0 && read(fd, buf, sizeof(buf)) == (ssize_t)size);
    CHECK(!memcmp(value, buf, size) && !close(fd));
}

static int load(const char *path, const char *args)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    CHECK(fd >= 0);
    int ret = syscall(SYS_finit_module, fd, args, strstr(path, ".zst") ? MODULE_INIT_COMPRESSED_FILE : 0);
    int rc = ret ? errno : 0;
    CHECK(!close(fd));
    return rc;
}

int main(int argc, char **argv)
{
    if (getpid() != 1 || getuid() || access("/alioth-test-guest", F_OK))
        return 2;
    setvbuf(stdout, NULL, _IONBF, 0);
    CHECK(!mount("sysfs", "/sys", "sysfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL));
    expect(TREE "/compatible", "linux,dummy-virt", sizeof("linux,dummy-virt"));
    CHECK(argc == 2 && access(DEV, F_OK));
    CHECK(load("/alioth_x55_board.ko", "enable=1") == ENODEV);
    CHECK(load("/guest.ko", "") == ENODEV);
    CHECK(access(DEV, F_OK));
    puts("PASS refuses wrong board or missing opt-in");
    int rc = load("/guest.ko", "enable=1");
    printf("guest init result %d\n", rc);
    if (!strcmp(argv[1], "voltage")) {
        CHECK(rc == EINVAL && access(DEV, F_OK));
        puts("PASS wrong supply rejected");
    } else {
        CHECK(!rc);
        CHECK(!access(DEV, F_OK) && access(DEV "/driver", F_OK));
        CHECK(access("/sys/bus/pci/drivers/guest-same-id-generic", F_OK) && errno == ENOENT);
        expect(PARAM "vectors", "0\n", 2);
        if (!strcmp(argv[1], "ok") || !strcmp(argv[1], "msi")) {
            expect(PARAM "fault", "0\n", 2);
            expect(PARAM "phase", "5\n", 2);
            expect(PARAM "routed", "4\n", 2);
            expect(PARAM "same_id_checks", "2\n", 2);
            expect(DEV "/driver_override", "alioth-x55-pci\n", 15);
            puts("PASS boot-time binding and IRQ teardown");
            CHECK(!load("/mhi.ko.zst", ""));
            CHECK(!load("/alioth_sahara.ko", ""));
            CHECK(!load("/alioth_ipcr.ko", ""));
            CHECK(!load("/alioth_x55_pci.ko", "alioth_sdx55m=1"));
            expect("/sys/bus/pci/drivers/alioth-x55-pci/boot_status", "idle\n", 5);
            CHECK(access(DEV "/driver", F_OK));
            CHECK(!syscall(SYS_delete_module, "alioth_x55_pci", O_NONBLOCK));
            CHECK(!syscall(SYS_delete_module, "alioth_ipcr", O_NONBLOCK));
            CHECK(!syscall(SYS_delete_module, "alioth_sahara", O_NONBLOCK));
            puts("PASS phone stack refused virtual PCI");
        } else {
            CHECK(!strcmp(argv[1], "mismatch"));
            expect(PARAM "phase", "4\n", 2);
            expect(PARAM "fault", "-19\n", 4);
            expect(PARAM "routed", "0\n", 2);
            expect(PARAM "same_id_checks", "0\n", 2);
            puts("PASS foreign endpoint unbound");
        }
        CHECK(load("/guest.ko", "enable=1") == EEXIST);
    }
    puts("PASS live guest complete");
    reboot(RB_POWER_OFF);
    return 1;
}
