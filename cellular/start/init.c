// SPDX-License-Identifier: GPL-2.0-only
/* PID 1 in ARM64 virt only. No PCI function, SIM or firmware is present. */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/module.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { \
    dprintf(2, "FAIL %d %s errno=%d\n", __LINE__, #x, errno); _exit(1); \
} } while (0)
#define GATE "/sys/module/alioth_x55_pci/parameters/alioth_sdx55m"
#define PCI "/sys/bus/pci/drivers/alioth-x55-pci/boot_status"
#define MHI "/sys/bus/mhi/drivers/alioth_sahara/boot_status"
void test_selector(void);

static void expect(const char *name, const char *value, size_t len, int mode)
{
    struct stat st;
    char buf[256];
    int fd = open(name, O_RDONLY | O_CLOEXEC);
    CHECK(fd >= 0 && fstat(fd, &st) == 0 && (!mode || (st.st_mode & 0777) == (unsigned)mode));
    CHECK(read(fd, buf, sizeof(buf)) == (ssize_t)len && !memcmp(buf, value, len));
    CHECK(!close(fd));
}

static void load(const char *name, const char *opts)
{
    int fd = open(name, O_RDONLY | O_CLOEXEC);
    int flags = strstr(name, ".zst") ? MODULE_INIT_COMPRESSED_FILE : 0;
    CHECK(fd >= 0 && !syscall(SYS_finit_module, fd, opts, flags) && !close(fd));
}

static void unload(const char *name)
{
    CHECK(!syscall(SYS_delete_module, name, O_NONBLOCK));
}

int main(void)
{
    if (getpid() != 1 || getuid() || access("/x55-guest-only", F_OK))
        return 2;
    setvbuf(stdout, NULL, _IONBF, 0);
    CHECK(!mount("sysfs", "/sys", "sysfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL));
    expect("/sys/firmware/devicetree/base/compatible", "linux,dummy-virt",
           sizeof("linux,dummy-virt"), 0);
    test_selector();
    load(access("/mhi.ko.zst", F_OK) ? "/mhi.ko" : "/mhi.ko.zst", "");
    load("/alioth_sahara.ko", "");
    const char initial[] = "sbl=0 amss=0 requested=0000000000000000 ended=0000000000000000 "
                           "last=0 unknown=0 error=none\n";
    expect(MHI, initial, strlen(initial), 0400);
    for (int on = 0; on <= 1; on++) {
        load("/alioth_x55_pci.ko", on ? "alioth_sdx55m=1" : "");
        expect(GATE, on ? "Y\n" : "N\n", 2, 0400);
        load("/test_match.ko", "");
        unload("test_match");
        expect(PCI, "idle\n", 5, 0400);
        expect(MHI, initial, strlen(initial), 0400);
        DIR *devices = opendir("/sys/bus/mhi/devices");
        CHECK(devices);
        struct dirent *entry;
        errno = 0;
        while ((entry = readdir(devices)))
            CHECK(!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, ".."));
        CHECK(!errno && !closedir(devices));
        unload("alioth_x55_pci");
        CHECK(access(PCI, F_OK) && errno == ENOENT);
        puts(on ? "PASS enabled parameter still requires K40" : "PASS default gate N, no binding");
    }
    unload("alioth_sahara");
    CHECK(access(MHI, F_OK) && errno == ENOENT);
    unload("mhi");
    puts("PASS status, no endpoints, unload");
    reboot(RB_POWER_OFF);
    return 1;
}
