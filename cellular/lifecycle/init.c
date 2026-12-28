// SPDX-License-Identifier: MIT
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/syscall.h>
#include <unistd.h>

#define NEED(x) do { if (!(x)) { perror("FAIL " #x); _exit(1); } } while (0)
#define STATS "/sys/power/suspend_stats/"

static void module(const char *file)
{
	int fd = open(file, O_RDONLY | O_CLOEXEC);
	NEED(fd >= 0 && !syscall(SYS_finit_module, fd, "", 0) && !close(fd));
}

static void check(const char *path, const char *expected)
{
	char buf[64] = {0};
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	NEED(fd >= 0 && read(fd, buf, sizeof(buf) - 1) > 0 && !close(fd));
	NEED(!strcmp(buf, expected));
}

static void put(const char *path, const char *value, int error)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	NEED(fd >= 0);
	ssize_t n = write(fd, value, strlen(value));
	NEED(error ? (n == -1 && errno == error) : n == (ssize_t)strlen(value));
	NEED(!close(fd));
}

int main(void)
{
	NEED(getpid() == 1 && !mount("sysfs", "/sys", "sysfs", 0, NULL));
	check("/sys/firmware/devicetree/base/compatible", "linux,dummy-virt");
	module("/mhi.ko");
	module("/trial.ko");
	for (int i = 0; i < 2; i++) {
		put("/sys/power/state", "freeze", EBUSY);
		check(STATS "last_failed_dev", "alioth-mhi-trial\n");
		check(STATS "last_failed_errno", "-16\n");
	}
	check(STATS "failed_suspend", "2\n");
	check(STATS "success", "0\n");
	for (int i = 0; i < 2; i++) {
		put("/sys/class/rtc/rtc0/wakealarm", "+2", 0);
		put("/sys/power/state", "freeze", 0);
	}
	check(STATS "success", "2\n");
	check(STATS "fail", "2\n");
	check(STATS "failed_resume", "0\n");
	NEED(!syscall(SYS_delete_module, "trial", O_NONBLOCK));
	NEED(!syscall(SYS_delete_module, "mhi", O_NONBLOCK));
	puts("PASS two busy, two resumed, both modules unloaded");
	fflush(stdout);
	reboot(RB_POWER_OFF);
	return 1;
}
