// Keeps the Swift test process away from the person's home.
//
// The tests made defaults suites with plain names ("jrbar-copy-text-<uuid>")
// and code under them wrote `UserDefaults.standard`, so every run left
// thousands of plists in ~/Library/Preferences. `CFFIXED_USER_HOME` does not
// help there: the preferences daemon still resolves a plain domain name
// against the real home, whether the variable is set at launch or later.
//
// So, when the test bundle loads, before any test runs:
// - HOME and CFFIXED_USER_HOME point at a fresh temporary home, so
//   `NSHomeDirectory()`, Application Support and Caches resolve inside it;
// - every preferences domain named without a path ("jrbar-x", "com.apple.dock")
//   becomes a path in that home's Defaults folder, for suites and for the
//   persistent-domain calls that name a domain. Not Library/Preferences: a
//   path ending in ".../Library/Preferences/<name>" is read as that domain
//   in the real home, and the plist lands in ~/Library/Preferences;
// - `UserDefaults.standard` is a suite in the same folder.
// The global domain and the volatile domains keep their names. The home is
// removed when the process exits. A home the person set (CFFIXED_USER_HOME
// already in the environment) is used as given and left in place.
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#include <removefile.h>
#include <stdlib.h>
#include <unistd.h>

#include "JRBarTestIsolation.h"

static NSString *testHome;
static NSString *testPreferences;
static NSUserDefaults *testStandard;
static BOOL ownsHome;

const char *jrbar_test_home(void) { return testHome.fileSystemRepresentation; }
const char *jrbar_test_preferences(void) { return testPreferences.fileSystemRepresentation; }

static BOOL isShared(NSString *name) {
    if (name.length == 0) return YES;
    NSArray<NSString *> *shared = @[NSGlobalDomain, @".GlobalPreferences", NSArgumentDomain, NSRegistrationDomain];
    return [shared containsObject:name];
}

/// A plain domain name becomes a path in the temporary preferences; a path
/// and the shared domains are left as they are.
static NSString *scratchDomain(NSString *name) {
    if (isShared(name) || [name hasPrefix:@"/"]) return name;
    return [testPreferences stringByAppendingPathComponent:name];
}

// The persistent-domain calls do not take a path: given one, they act on its
// last component in the real ~/Library/Preferences, which is how a removal
// used to leave a plist behind there. So for every domain but the shared
// ones they go through CFPreferences with the path, as a path suite does.
static NSDictionary *readDomain(NSString *path) {
    CFDictionaryRef values = CFPreferencesCopyMultiple(NULL, (__bridge CFStringRef)path,
                                                       kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
    NSDictionary *domain = CFBridgingRelease(values);
    return domain.count > 0 ? domain : nil;
}

static void writeDomain(NSString *path, NSDictionary *values) {
    CFStringRef app = (__bridge CFStringRef)path;
    NSArray *existing = CFBridgingRelease(CFPreferencesCopyKeyList(app, kCFPreferencesCurrentUser, kCFPreferencesAnyHost));
    NSMutableArray *stale = [existing mutableCopy] ?: [NSMutableArray array];
    [stale removeObjectsInArray:values.allKeys];
    CFPreferencesSetMultiple((__bridge CFDictionaryRef)values, (__bridge CFArrayRef)stale, app,
                             kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
    CFPreferencesAppSynchronize(app);
}

/// Replaces `selector` on `cls` only: an inherited method gets an override
/// on `cls`, so the superclass (for `init`, NSObject) is never touched.
static void replace(Class cls, SEL selector, id block) {
    Method method = class_getInstanceMethod(cls, selector);
    if (method == NULL) return;
    IMP implementation = imp_implementationWithBlock(block);
    if (!class_addMethod(cls, selector, implementation, method_getTypeEncoding(method))) {
        method_setImplementation(method, implementation);
    }
}

static void removeHome(void) {
    if (!ownsHome || testHome == nil) return;
    removefile(testHome.fileSystemRepresentation, NULL, REMOVEFILE_RECURSIVE);
}

__attribute__((constructor)) static void jrbar_isolate_test_home(void) {
    @autoreleasepool {
        const char *fixed = getenv("CFFIXED_USER_HOME");
        if (fixed != NULL && fixed[0] != '\0') {
            testHome = [NSString stringWithUTF8String:fixed];
        } else {
            NSString *name = [NSString stringWithFormat:@"jrbar-test-home-%d-%@", getpid(), NSUUID.UUID.UUIDString];
            testHome = [NSTemporaryDirectory() stringByAppendingPathComponent:name];
            ownsHome = YES;
        }
        testPreferences = [testHome stringByAppendingPathComponent:@"Defaults"];
        NSFileManager *files = NSFileManager.defaultManager;
        for (NSString *folder in @[@"Defaults", @"Library/Application Support", @"Library/Caches"]) {
            [files createDirectoryAtPath:[testHome stringByAppendingPathComponent:folder]
             withIntermediateDirectories:YES attributes:nil error:NULL];
        }
        setenv("CFFIXED_USER_HOME", testHome.fileSystemRepresentation, 1);
        setenv("HOME", testHome.fileSystemRepresentation, 1);
        if (ownsHome) atexit(removeHome);

        Class defaults = NSUserDefaults.class;
        Method suiteInit = class_getInstanceMethod(defaults, @selector(initWithSuiteName:));
        id (*originalSuiteInit)(id, SEL, NSString *) = (void *)method_getImplementation(suiteInit);
        method_setImplementation(suiteInit, imp_implementationWithBlock(^id(id me, NSString *name) {
            return originalSuiteInit(me, @selector(initWithSuiteName:), scratchDomain(name));
        }));

        SEL removeSelector = @selector(removePersistentDomainForName:);
        void (*originalRemove)(id, SEL, NSString *) =
            (void *)method_getImplementation(class_getInstanceMethod(defaults, removeSelector));
        replace(defaults, removeSelector, ^(id me, NSString *name) {
            if (isShared(name)) { originalRemove(me, removeSelector, name); return; }
            writeDomain(scratchDomain(name), @{});
        });

        SEL readSelector = @selector(persistentDomainForName:);
        id (*originalRead)(id, SEL, NSString *) =
            (void *)method_getImplementation(class_getInstanceMethod(defaults, readSelector));
        replace(defaults, readSelector, ^id(id me, NSString *name) {
            if (isShared(name)) return originalRead(me, readSelector, name);
            return readDomain(scratchDomain(name));
        });

        SEL writeSelector = @selector(setPersistentDomain:forName:);
        void (*originalWrite)(id, SEL, NSDictionary *, NSString *) =
            (void *)method_getImplementation(class_getInstanceMethod(defaults, writeSelector));
        replace(defaults, writeSelector, ^(id me, NSDictionary *domain, NSString *name) {
            if (isShared(name)) { originalWrite(me, writeSelector, domain, name); return; }
            writeDomain(scratchDomain(name), domain ?: @{});
        });

        // `UserDefaults()` is the standard domain too.
        NSString *standardPath = scratchDomain(@"standard");
        replace(defaults, @selector(init), ^id(id me) {
            return originalSuiteInit(me, @selector(initWithSuiteName:), standardPath);
        });

        testStandard = [[NSUserDefaults alloc] initWithSuiteName:standardPath];
        Method standard = class_getClassMethod(defaults, @selector(standardUserDefaults));
        method_setImplementation(standard, imp_implementationWithBlock(^NSUserDefaults *(id me) {
            return testStandard;
        }));
    }
}
