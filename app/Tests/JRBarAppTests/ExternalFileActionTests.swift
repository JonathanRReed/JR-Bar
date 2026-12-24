import AppKit
import JRBarTestSupport
import Testing
import SwiftUI
@testable import JRBarApp

extension ExternalFileMetadata {
    /// The two-second lookup limit measures the Mac, not the code under test,
    /// so these lookups have none. `slowIcon` fires the limit by hand.
    static func withoutDeadline(
        home: String = NSHomeDirectory(),
        reader: @escaping @Sendable (Request) -> ExternalFileSnapshot? = ExternalFileMetadata.read,
        iconReader: (@Sendable (Request) -> ExternalFileSnapshot?)? = nil
    ) -> ExternalFileMetadata {
        guard let iconReader else {
            return ExternalFileMetadata(home: home, reader: reader, scheduleDeadline: { _, _ in })
        }
        return ExternalFileMetadata(home: home, reader: reader, iconReader: iconReader, scheduleDeadline: { _, _ in })
    }
}

@MainActor
@Suite("Fresh external file actions", .temporaryDirectory, .serialized)
struct ExternalFileActionTests {
    @Test("loaded files deleted before an action are refused")
    func deletedShelfAction() async throws {
        let root = TestTemporaryDirectory.currentURL.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let url = root.appendingPathComponent("file.txt")
        try Data("synthetic".utf8).write(to: url)
        let suite = "jrbar-fresh-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let validations = TestLocked(0)
        let metadata = ExternalFileMetadata.withoutDeadline(reader: { request in
            if request.validation != nil { validations.withLock { $0 += 1 } }
            return ExternalFileMetadata.read(request)
        })
        let tray = ShelfTrayModel(defaults: defaults, metadata: metadata)
        tray.add([url])
        await tray.refreshMetadata()
        let entry = try #require(tray.entries.first)
        #expect(!entry.missing)
        try FileManager.default.removeItem(at: url)
        #expect(await tray.presentURLs(of: [entry]).isEmpty, "drag and share receive no stale URLs")
        #expect(tray.actionNotice?.contains("deleted") == true)
        tray.beginKeyboardSelection()
        var opened = false
        tray.openURL = { _ in opened = true; return true }
        #expect(await tray.openKeyboardSelection() == "The selected files moved or were deleted.")
        #expect(!opened)
        await tray.quickLook(entry)
        #expect(tray.actionNotice?.contains("deleted") == true)
        #expect(await tray.sendViaAirDrop([entry]) == false)
        #expect(validations.withLock { $0 } == 4)
    }

    @Test("a file whose check gets no answer is not called deleted", .hangGuard)
    func unansweredCheck() async throws {
        let root = TestTemporaryDirectory.currentURL.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let url = root.appendingPathComponent("file.txt")
        try Data("synthetic".utf8).write(to: url)
        let suite = "jrbar-slow-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let metadata = ExternalFileMetadata.withoutDeadline(reader: { request in
            request.validation == nil ? ExternalFileMetadata.read(request) : nil
        })
        let tray = ShelfTrayModel(defaults: defaults, metadata: metadata)
        tray.add([url])
        await tray.refreshMetadata()
        tray.beginKeyboardSelection()
        #expect(await tray.openKeyboardSelection() == ShelfTrayModel.unansweredNotice)
        #expect(tray.actionNotice == ShelfTrayModel.unansweredNotice)
        #expect(tray.entries.first?.missing == false, "the Shelf keeps showing the file")
    }

    @Test("attachment requests read replacements and reject deletions without waiting for preview expiry", .hangGuard)
    func currentAttachment() async throws {
        let root = TestTemporaryDirectory.currentURL.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let url = root.appendingPathComponent("image.png")
        func write(_ red: CGFloat) throws {
            let bitmap = try #require(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 2, pixelsHigh: 2,
                bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                colorSpaceName: .deviceRGB, bytesPerRow: 8, bitsPerPixel: 32))
            for x in 0..<2 { for y in 0..<2 {
                bitmap.setColor(NSColor(deviceRed: red, green: 0, blue: 0, alpha: 1), atX: x, y: y)
            } }
            try #require(bitmap.representation(using: .png, properties: [:])).write(to: url, options: .atomic)
        }
        let metadata = ExternalFileMetadata.withoutDeadline()
        try write(1)
        let first = try #require(await metadata.attachment(url))
        try write(0)
        let second = try #require(await metadata.attachment(url))
        #expect(first.tiffRepresentation != second.tiffRepresentation)
        try FileManager.default.removeItem(at: url)
        #expect(await metadata.attachment(url) == nil)
    }

    @Test("an explicit local symlink resolves but an automatic probe does not follow it", .hangGuard)
    func explicitSymlink() async throws {
        let root = TestTemporaryDirectory.currentURL.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let target = root.appendingPathComponent("target.txt")
        try Data("synthetic".utf8).write(to: target)
        let link = root.appendingPathComponent("link.txt")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: target)
        let metadata = ExternalFileMetadata.withoutDeadline()
        #expect(await metadata.validate(link)?.available != true)
        metadata.setShelfPaths([link.path])
        #expect(await metadata.validate(link)?.available == true)
        let protected = URL(fileURLWithPath: "/Users/synthetic/Documents/never-probe")
        try FileManager.default.removeItem(at: link)
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: protected)
        #expect(ExternalFilePolicy(home: "/Users/synthetic", shelfPaths: [link.path]).resolvedURL(link) == nil)
    }

    @Test("a configured Dock folder authorizes only its listing")
    func dockFolderGrant() {
        let root = URL(fileURLWithPath: "/Users/synthetic/Downloads")
        let policy = ExternalFilePolicy(home: "/Users/synthetic", dockFolders: [root.path])
        #expect(policy.allows(root))
        #expect(policy.allows(root.appendingPathComponent("file.txt")))
        #expect(!policy.allows(root.appendingPathComponent("child/grandchild.txt")))
        #expect(!ExternalFilePolicy(home: "/Users/synthetic").allows(root))
    }

    @Test("completed icons replace a Shelf placeholder even when no thumbnail exists", .hangGuard)
    func shelfIconCompletion() async throws {
        let entered = TestSignal(), gate = TestGate()
        let metadata = ExternalFileMetadata.withoutDeadline(reader: { _ in ExternalFileSnapshot(available: true) }, iconReader: { _ in
            #expect(!Thread.isMainThread)
            entered.signal()
            gate.wait()
            return ExternalFileSnapshot(icon: NSImage(size: NSSize(width: 12, height: 12)))
        })
        defer { gate.signal() }
        let suite = "jrbar-icons-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let tray = ShelfTrayModel(defaults: defaults, metadata: metadata)
        tray.loadThumbnail = { _, done in done(nil) }
        let url = URL(fileURLWithPath: "/tmp/synthetic-icon.txt")
        tray.add([url])
        await tray.refreshMetadata()
        let item = try #require(tray.items.first)
        let placeholder = tray.icon(for: item)
        #expect(await entered.wait())
        gate.signal()
        _ = await metadata.resolveIcon(url)
        let completed = tray.icon(for: item)
        #expect(completed !== placeholder)
        #expect(tray.icon(for: item) === completed)
    }

    @Test("an icon that takes longer than the lookup limit still replaces the placeholder", .hangGuard)
    func slowIcon() async throws {
        let entered = TestSignal(), gate = TestGate(), reads = TestLocked(0)
        let deadlines = TestLocked<[@Sendable () -> Void]>([])
        let real = ExternalFileSnapshot(icon: NSImage(size: NSSize(width: 12, height: 12)))
        let metadata = ExternalFileMetadata(
            iconReader: { _ in
                reads.withLock { $0 += 1 }
                entered.signal()
                gate.wait()
                return real
            },
            scheduleDeadline: { _, expire in deadlines.withLock { $0.append(expire) } })
        defer { gate.signal() }
        let url = URL(fileURLWithPath: "/tmp/synthetic-slow-icon.txt")
        #expect(metadata.cachedIcon(url) == nil)
        try #require(await entered.wait())
        for expire in deadlines.withLock({ $0 }) { expire() }
        #expect(await metadata.resolveIcon(url) == nil, "the limit answers without waiting for the read")
        gate.signal()
        #expect(await waitForObservedState { metadata.cachedIcon(url) === real.icon })
        // Throwing the late icon away also ends here, but only once the placeholder expires and it is read again.
        #expect(reads.withLock { $0 } == 1, "the late icon was thrown away and read a second time")
    }
}
