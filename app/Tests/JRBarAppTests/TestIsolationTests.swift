import Darwin
import Foundation
import JRBarTestSupport
import Testing

/// The test process never reaches the person's home: its home is a
/// temporary folder, and every preferences domain it names lands there
/// (Tests/JRBarTestIsolation/isolation.m).
@Suite("Test process isolation")
struct TestIsolationTests {
    private static var realHome: String {
        guard let entry = getpwuid(getuid()), let directory = entry.pointee.pw_dir else { return "" }
        return String(cString: directory)
    }

    @Test("the home, Application Support and Caches are a temporary folder")
    func homeIsTemporary() throws {
        let home = try #require(TestIsolation.home)
        #expect(home != Self.realHome)
        #expect(home.hasPrefix(NSTemporaryDirectory()) || ProcessInfo.processInfo.environment["CFFIXED_USER_HOME"] == home)
        #expect(NSHomeDirectory() == home)
        #expect(ProcessInfo.processInfo.environment["HOME"] == home)
        let support = try #require(FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first)
        #expect(support.path.hasPrefix(home))
        let caches = try #require(FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first)
        #expect(caches.path.hasPrefix(home))
    }

    @Test("a suite named without a path is a file in the temporary preferences")
    func plainSuiteNamesStayInside() throws {
        let preferences = try #require(TestIsolation.preferences)
        let name = "jrbar-isolation-probe-\(UUID().uuidString)"
        let plain = try #require(UserDefaults(suiteName: name))
        plain.set(42, forKey: "probe")
        plain.synchronize()
        let byPath = try #require(UserDefaults(suiteName: preferences + "/" + name))
        #expect(byPath.integer(forKey: "probe") == 42, "the plain name and the scratch path are one domain")
        #expect(plain.persistentDomain(forName: name)?["probe"] as? Int == 42)
        plain.removePersistentDomain(forName: name)
        #expect(byPath.object(forKey: "probe") == nil)
        let real = Self.realHome + "/Library/Preferences/" + name + ".plist"
        #expect(!FileManager.default.fileExists(atPath: real))
    }

    @Test("UserDefaults.standard is a suite in the temporary preferences")
    func standardStaysInside() throws {
        let preferences = try #require(TestIsolation.preferences)
        let key = "jrbar.isolation.probe"
        UserDefaults.standard.set("inside", forKey: key)
        defer { UserDefaults.standard.removeObject(forKey: key) }
        UserDefaults.standard.synchronize()
        let byPath = try #require(UserDefaults(suiteName: preferences + "/standard"))
        #expect(byPath.string(forKey: key) == "inside")
    }
}
