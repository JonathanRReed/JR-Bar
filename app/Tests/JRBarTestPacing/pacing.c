// Bounds how many tests Swift Testing starts at once in the test process.
//
// Unbounded, Swift Testing starts every test together. About 2,800 of them
// are main-actor tests, so they all queue on the one main thread at the
// start of a run, and every await in an async main-actor test then waits
// behind the whole queue again. On a busy Mac that wait alone outlasted the
// tests' time limits. With the width bounded to twice the core count, the
// main queue holds a few dozen jobs at most, and the background pool still
// has more tests than cores to run.
//
// Swift Testing reads the width when its entry point starts, which is after
// the test bundle is loaded, so a load-time constructor can set it. A width
// the person sets themselves, or `--no-parallel`, wins.
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#include "JRBarTestPacing.h"

static const char *const width_variable = "SWT_EXPERIMENTAL_MAXIMUM_PARALLELIZATION_WIDTH";

__attribute__((constructor)) static void jrbar_bound_test_parallelization(void) {
    if (getenv(width_variable) != NULL) return;
    long cores = sysconf(_SC_NPROCESSORS_ONLN);
    char width[32];
    snprintf(width, sizeof width, "%ld", (cores < 1 ? 1 : cores) * 2);
    setenv(width_variable, width, 0);
}

long jrbar_test_parallelization_width(void) {
    const char *width = getenv(width_variable);
    return width == NULL ? 0 : strtol(width, NULL, 10);
}
