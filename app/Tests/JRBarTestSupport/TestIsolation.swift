import Foundation
import JRBarTestIsolation

/// The temporary home the test process runs in (`Tests/JRBarTestIsolation`).
/// Preferences domains with plain names, and `UserDefaults.standard`, are
/// files in `preferences`; nothing a test does reaches the person's
/// `~/Library/Preferences`.
public enum TestIsolation {
    public static var home: String? { jrbar_test_home().map { String(cString: $0) } }
    public static var preferences: String? { jrbar_test_preferences().map { String(cString: $0) } }
}
