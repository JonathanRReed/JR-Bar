import AppKit
import Testing
@testable import JRBarApp

@MainActor
struct PreviewRetentionCacheTests {
    @Test("the byte cap evicts the oldest payload and trim drops the remainder")
    func byteLimitAndTrim() {
        var cache = PreviewRetentionCache<Int, String?>(countLimit: 4, byteLimit: 100)
        cache.insert("a", for: 1, bytes: 60)
        cache.insert(nil, for: 2, bytes: 0)
        cache.insert("b", for: 3, bytes: 50)
        #expect(cache.bytes == 50)
        #expect(cache.count == 2)
        #expect(cache.value(for: 1) == nil)
        let rejected = cache.value(for: 2)
        #expect(rejected != nil)
        cache.trim()
        #expect(cache.bytes == 0 && cache.count == 0)
    }

    @Test("two decoded covers over budget leave one cached copy")
    func artBudget() {
        let artwork = NotchArtworkStore { _ in
            .init(image: NSImage(size: .zero), tint: nil, decodedBytes: 100 << 10)
        }
        for value: UInt8 in [1, 2] { artwork.art(for: Data([value]), inline: true) { _ in } }
        #expect(artwork.decodes == 2)
        #expect(artwork.retainedBytes == 100 << 10)
        artwork.trim()
        #expect(artwork.retainedBytes == 0)
    }

    @Test("a decode in flight can deliver without filling a trimmed cache")
    func lateArtwork() {
        let artwork = NotchArtworkStore { _ in
            .init(image: NSImage(size: .zero), tint: nil, decodedBytes: 128)
        }
        let data = Data([1, 2, 3])
        var delivered = 0
        artwork.art(for: data) { _ in delivered += 1 }
        artwork.trim()
        artwork.flush()
        #expect(delivered == 1)
        #expect(artwork.retainedBytes == 0)
        artwork.art(for: data, inline: true) { _ in delivered += 1 }
        #expect(delivered == 2)
        #expect(artwork.decodes == 2)
        #expect(artwork.retainedBytes == 128)
    }

}
