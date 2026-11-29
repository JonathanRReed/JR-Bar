import Darwin
import Dispatch

/// Drop app caches on the main actor, then return unused allocator pages on a utility queue.
@MainActor
final class AppMemoryPressure {
    static let shared = AppMemoryPressure()
    typealias ReliefSchedule = @MainActor (@escaping @MainActor () -> Void) -> Void

    private var source: DispatchSourceMemoryPressure?
    private var trimmers: [@MainActor () -> Void] = [
        LEDPreviewSamplers.trim,
        { NotchArtworkStore.shared.trim() },
        { ArtworkThumbCache.shared.trim() },
        DockMusicArtwork.trim,
    ]
    private var pendingRelief = false
    private let scheduleRelief: ReliefSchedule
    private let relieve: @MainActor () -> Void
    private static let allocatorQueue = DispatchQueue(label: "jrbar.allocator-relief", qos: .utility)

    init(scheduleRelief: @escaping ReliefSchedule = { action in DispatchQueue.main.async { action() } },
         relieve: @escaping @MainActor () -> Void = AppMemoryPressure.relieveAllocator) {
        self.scheduleRelief = scheduleRelief
        self.relieve = relieve
    }

    private static func relieveAllocator() {
        allocatorQueue.async { _ = malloc_zone_pressure_relief(nil, 0) }
    }

    func registerCacheTrimmer(_ trim: @escaping @MainActor () -> Void) {
        trimmers.append(trim)
    }

    func start() {
        guard source == nil else { return }
        let events = DispatchSource.makeMemoryPressureSource(eventMask: [.warning, .critical], queue: .main)
        events.setEventHandler { [weak self] in
            MainActor.assumeIsolated { self?.handlePressure() }
        }
        source = events
        events.resume()
    }

    func handlePressure() {
        for trim in trimmers { trim() }
        requestRelief()
    }

    func requestRelief() {
        guard !pendingRelief else { return }
        pendingRelief = true
        // Give AppKit's close and SwiftUI's detach a turn to release their views.
        scheduleRelief { [weak self] in
            guard let self else { return }
            self.pendingRelief = false
            self.relieve()
        }
    }
}
