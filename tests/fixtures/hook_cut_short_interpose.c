#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

static int partial_socket = -1;

static ssize_t cut_send(int fd, const void *buffer, size_t length, int flags) {
    if (partial_socket == fd) {
        errno = EIO;
        return -1;
    }
    if (length > 16) {
        partial_socket = fd;
        return send(fd, buffer, 16, flags);
    }
    return send(fd, buffer, length, flags);
}

static int check_spool_at_close(int fd) {
    if (fd == partial_socket) {
        char path[4096];
        struct stat info;
        snprintf(path, sizeof path, "%s/claude.pending.jsonl", getenv("JRBAR_STATE_DIR"));
        if (stat(path, &info) != 0 || info.st_size == 0) _exit(70);
    }
    return close(fd);
}

__attribute__((used, section("__DATA,__interpose")))
static const struct { const void *replacement; const void *original; } replacements[] = {
    { (const void *)cut_send, (const void *)send },
    { (const void *)check_spool_at_close, (const void *)close },
};
