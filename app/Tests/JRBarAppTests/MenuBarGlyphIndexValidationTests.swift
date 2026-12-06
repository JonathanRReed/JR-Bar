import Foundation
import Testing
@testable import JRBarApp

@MainActor
struct MenuBarGlyphIndexValidationTests {
    @Test func indexIgnoresInvalidDimensions() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let entry = MenuBarGlyphCache.Entry(file: "glyph.png", width: -1, height: 18,
                                            template: true, capturedAt: 1_700_000_000, fingerprint: 1)
        try JSONEncoder().encode(["item": entry]).write(to: directory.appendingPathComponent("index.json"))
        #expect(MenuBarGlyphCache(directory: directory).index.isEmpty)
    }

    @Test func onlyFlatPNGNamesAreIndexed() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }

        func glyph(_ file: String) -> MenuBarGlyphCache.Entry {
            .init(file: file, width: 18, height: 18, template: true, capturedAt: 1_700_000_000, fingerprint: 1)
        }
        let entries = ["valid": glyph("glyph.png"), "nested": glyph("other/glyph.png"),
                       "invalid": glyph("index.json")]
        try JSONEncoder().encode(entries).write(to: directory.appendingPathComponent("index.json"))
        #expect(Set(MenuBarGlyphCache(directory: directory).index.keys) == ["valid"])
    }

    /// A wide entry is dropped, file and all, on open. A name that climbs
    /// out of the folder must not take a file outside it with it.
    @Test func aClimbingNameNeverRemovesAFileOutsideTheCache() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let directory = root.appendingPathComponent("glyphs", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let outsidePNG = root.appendingPathComponent("outside.png")
        let outsideState = root.appendingPathComponent("state.json")
        try Data("keep".utf8).write(to: outsidePNG)
        try Data("keep".utf8).write(to: outsideState)
        func wide(_ file: String) -> MenuBarGlyphCache.Entry {
            .init(file: file, width: 999, height: 18, template: true, capturedAt: 1_700_000_000, fingerprint: 1)
        }
        let entries = ["png": wide("../outside.png"), "state": wide("../state.json"), "dots": wide("..")]
        try JSONEncoder().encode(entries).write(to: directory.appendingPathComponent("index.json"))
        let cache = MenuBarGlyphCache(directory: directory)
        #expect(cache.index.isEmpty)
        #expect(FileManager.default.fileExists(atPath: outsidePNG.path))
        #expect(FileManager.default.fileExists(atPath: outsideState.path))
    }
}
