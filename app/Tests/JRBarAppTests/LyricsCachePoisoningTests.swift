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

    @Test func oversizedEntriesAndFilesAreRejectedWithoutLoading() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let url = directory.appendingPathComponent("lyrics-cache.json")
        let cache = LyricsDiskCache(url: url)

        let hugeText = String(repeating: "x", count: LyricsDiskCache.maxLineTextBytes + 64)
        let oversizedLines = (0..<20).map { SyncedLyrics.Line(time: Double($0), text: hugeText) }
        cache.store(SyncedLyrics(lines: oversizedLines), for: "huge")
        let valid = SyncedLyrics(lines: [.init(time: 3.0, text: "Short line")])
        cache.store(valid, for: "valid")

        let reloaded = LyricsDiskCache(url: url)
        #expect(reloaded.lookupEntry("huge", now: Date()) == nil)
        #expect(reloaded.lookupEntry("valid", now: Date())?.lyrics == valid)

        // Pre-existing oversized cache files are skipped before allocating the full buffer.
        let oversizedURL = directory.appendingPathComponent("oversized-cache.json")
        let bigData = Data(repeating: 0x20, count: LyricsDiskCache.maxFileBytes + 128)
        try bigData.write(to: oversizedURL)
        let skipped = LyricsDiskCache(url: oversizedURL)
        #expect(skipped.lookupEntry("valid", now: Date()) == nil)
    }
}
