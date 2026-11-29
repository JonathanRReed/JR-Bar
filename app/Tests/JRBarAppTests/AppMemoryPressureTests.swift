import AppKit
import Testing
@testable import JRBarApp

@MainActor
@Suite
struct AppMemoryPressureTests {
    @Test
    func cacheTrimmersRunBeforeAllocatorRelief() throws {
        let cover = NotchArtworkTests.cover(side: 16, hue: 0.321)
        weak var notch: NSImage?
        weak var thumb: NSImage?
        weak var dock: NSImage?
        autoreleasepool {
            NotchArtworkStore.shared.art(for: cover, inline: true) { notch = $0?.image }
            thumb = ArtworkThumbCache.shared.image(for: cover)
            dock = DockMusicArtwork.cover(for: cover)?.image
        }
        try #require(notch != nil && thumb != nil && dock != nil)
        try #require(LEDPreviewSamplers.sampler(for: SetupScreenBarPrimer.demoProgram, ledCount: 8) != nil)
        #expect(LEDPreviewSamplers.retainedBytes > 0)
        #expect(NotchArtworkStore.shared.retainedBytes > 0)

        var scheduled: [@MainActor () -> Void] = []
        var reliefCalls = 0
        var windowCache = ["derived value"]
        let pressure = AppMemoryPressure(
            scheduleRelief: { scheduled.append($0) },
            relieve: {
                #expect(LEDPreviewSamplers.retainedBytes == 0)
                #expect(NotchArtworkStore.shared.retainedBytes == 0)
                #expect(notch == nil && thumb == nil && dock == nil)
                #expect(windowCache.isEmpty)
                reliefCalls += 1
            })
        pressure.registerCacheTrimmer { windowCache.removeAll() }
        autoreleasepool { pressure.handlePressure() }
        #expect(reliefCalls == 0)
        try #require(scheduled.count == 1)
        pressure.requestRelief()
        #expect(scheduled.count == 1)
        let perform = scheduled.removeFirst()
        withExtendedLifetime(pressure) { perform() }
        #expect(reliefCalls == 1)
        #expect(scheduled.isEmpty)
    }
}
