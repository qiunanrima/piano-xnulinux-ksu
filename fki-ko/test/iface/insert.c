// SPDX-License-Identifier: GPL-2.0-only
/* Single-call loader for the GKI file/blob interface tests only. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	const char *params;
	int fd, ret, err;

	if (argc != 3) {
		fprintf(stderr, "usage: insert MODULE file|file-dev|blob\n");
		return 2;
	}
	if (!strcmp(argv[2], "file"))
		params = "t=file path=fd:3 n=1048581";
	else if (!strcmp(argv[2], "file-dev"))
		params = "t=file path=fd:3 n=1048581 dev=fd:4 devn=8388608";
	else if (!strcmp(argv[2], "blob"))
		params = "t=blob path=fd:3 blob=fki-ifacetest.bin n=300001";
	else {
		fprintf(stderr, "insert: unknown test\n");
		return 2;
	}
	fd = open(argv[1], O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		perror("insert: open module");
		return 2;
	}
	ret = syscall(SYS_finit_module, fd, params, 0);
	err = errno;
	if (close(fd)) {
		perror("insert: close module");
		return 2;
	}
	if (ret == -1 && err == EAGAIN)
		return 0;
	if (ret == -1)
		fprintf(stderr, "insert: finit_module: %s\n", strerror(err));
	else
		fprintf(stderr, "insert: finit_module: expected EAGAIN\n");
	return 2;
}
