#ifndef JRBAR_TEST_PACING_H
#define JRBAR_TEST_PACING_H

/// The number of tests Swift Testing may run at once in this process, as set
/// when the test bundle loaded (0 if pacing did not run).
long jrbar_test_parallelization_width(void);

#endif
