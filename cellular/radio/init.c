// SPDX-License-Identifier: GPL-2.0-only
/* PID 1 in an empty ARM64 virt guest, never on the handset. */
#include "start-init.h"

#define IPCR "/sys/bus/mhi/drivers/alioth_ipcr/"
#define LINK IPCR "link_status"
#define QUERY IPCR "query"

static void absent(const char *name)
{
    CHECK(access(name, F_OK) && errno == ENOENT);
}

static void idle_control(void)
{
    char buf[8];
    struct stat st;
    expect(LINK, "idle\n", 5, 0400);
    CHECK(!stat(QUERY, &st) && S_ISREG(st.st_mode) && (st.st_mode & 0777) == 0600);
    int fd = open(QUERY, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        CHECK(errno == ENODEV);
    } else {
        CHECK(read(fd, buf, sizeof(buf)) == -1 && errno == ENODEV);
        CHECK(!close(fd));
    }
    absent("/sys/module/qrtr");
    absent("/sys/module/qrtr_mhi");
    absent("/sys/module/mhi_net");
    absent("/sys/module/mhi_pci_generic");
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
        absent(IPCR);
        load("/alioth_ipcr.ko", "");
        idle_control();
        load("/alioth_x55_pci.ko", on ? "alioth_sdx55m=1" : "");
        expect(GATE, on ? "Y\n" : "N\n", 2, 0400);
        load("/test_match.ko", "");
        unload("test_match");
        expect(PCI, "idle\n", 5, 0400);
        expect(MHI, initial, strlen(initial), 0400);
        idle_control();
        DIR *devices = opendir("/sys/bus/mhi/devices");
        CHECK(devices);
        struct dirent *entry;
        errno = 0;
        while ((entry = readdir(devices)))
            CHECK(!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, ".."));
        CHECK(!errno && !closedir(devices));
        unload("alioth_x55_pci");
        absent(PCI);
        idle_control();
        unload("alioth_ipcr");
        absent(IPCR);
        puts(on ? "PASS enabled parameter still requires K40" : "PASS default gate N, no binding");
    }
    unload("alioth_sahara");
    absent(MHI);
    unload("mhi");
    puts("PASS status, no endpoints, unload");
    reboot(RB_POWER_OFF);
    return 1;
}
