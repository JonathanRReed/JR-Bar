import Foundation
import Testing
@testable import JRBarCore
@testable import JRBarApp

@MainActor
struct LyricsCachePoisoningTests {
    @Test func invalidTrackDoesNotBlockLaterWrites() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let url = directory.appendingPathComponent("lyrics-cache.json")
        let cache = LyricsDiskCache(url: url)
        cache.store(SyncedLyrics(lines: [.init(time: .infinity, text: "Invalid")]), for: "bad")
        let good = SyncedLyrics(lines: [.init(time: 12.5, text: "Valid")])
        cache.store(good, for: "good")
        let reloaded = LyricsDiskCache(url: url)
        #expect(reloaded.lookupEntry("good", now: Date())?.lyrics == good)
        #expect(reloaded.lookupEntry("bad", now: Date()) == nil)
    }
}
