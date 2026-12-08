#include <stdint.h>
#include <stdio.h>
#include <unistd.h>

#define INTERPOSE(replacement, original) \
    __attribute__((used)) static const struct { const void *replacement; const void *original; } \
    interpose_##original __attribute__((section("__DATA,__interpose"))) = { \
        (const void *)(uintptr_t)&replacement, (const void *)(uintptr_t)&original \
    }

static size_t bytes_read;

static ssize_t counted_read(int fd, void *buffer, size_t size) {
    ssize_t count = read(fd, buffer, size);
    if (fd == STDIN_FILENO && count > 0) bytes_read += (size_t)count;
    return count;
}

static ssize_t counted_pread(int fd, void *buffer, size_t size, off_t offset) {
    ssize_t count = pread(fd, buffer, size, offset);
    if (fd == STDIN_FILENO && count > 0) bytes_read += (size_t)count;
    return count;
}

__attribute__((destructor)) static void report_bytes_read(void) {
    fprintf(stderr, "stdin_bytes=%zu\n", bytes_read);
}

INTERPOSE(counted_read, read);
INTERPOSE(counted_pread, pread);
