import Darwin
import Dispatch

/// Drop app caches on the main actor, then return unused allocator pages on a utility queue.
@MainActor
final class AppMemoryPressure {
    static let shared = AppMemoryPressure()

    private var source: DispatchSourceMemoryPressure?
    private var trimmers: [@MainActor () -> Void] = []
    private var pendingRelief = false
    private let relieve: @Sendable () -> Void
    private let allocatorQueue = DispatchQueue(label: "jrbar.allocator-relief", qos: .utility)

    init(relieve: @escaping @Sendable () -> Void = { _ = malloc_zone_pressure_relief(nil, 0) }) {
        self.relieve = relieve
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
        events.activate()
    }

    func handlePressure() {
        for trim in trimmers { trim() }
        requestRelief()
    }

    func requestRelief() {
        guard !pendingRelief else { return }
        pendingRelief = true
        // Give AppKit's close and SwiftUI's detach a turn to release their views.
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.pendingRelief = false
            self.allocatorQueue.async(execute: self.relieve)
        }
    }
}
