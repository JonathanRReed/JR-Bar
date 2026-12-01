#ifndef JRBAR_TEST_ISOLATION_H
#define JRBAR_TEST_ISOLATION_H

/// The temporary home this test process uses in place of the person's
/// (NULL if isolation did not run). Removed when the process exits.
const char *jrbar_test_home(void);

/// The folder preferences domains are written to in this test process
/// (the home's Defaults folder, never a Library/Preferences).
const char *jrbar_test_preferences(void);

#endif
