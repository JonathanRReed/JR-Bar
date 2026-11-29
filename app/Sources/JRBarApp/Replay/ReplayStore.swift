import Foundation
import JRBarCore
import Observation

/// The Replay surface's store (S7.4/T39): a read-only view over the
/// daemon's retained event journal. `replay_events` returns the journal
/// in wire order (oldest→newest); History sorts by event time, then by journal position.
/// Nothing here mutates — replay is fetch-and-render only, and the
/// journal's own coverage (`retained`/`dropped`) travels with it.
@MainActor @Observable
final class ReplayStore {
    private let core: CoreModel

    var events: [CoreEvent] = []
    var retained = 0
    var dropped = 0
    var stream: String?
    var resyncRequired = false
    var resyncReason: String?
    var loading = false
    var error: String?
    var loadedAt: Date?

    /// Whether the window is up — the controller sets it. Live frames
    /// keep an open window fresh (throttled, below); closed, the next
    /// `show()` loads anyway.
    var isOpen = false {
        didSet {
            guard isOpen != oldValue else { return }
            if isOpen {
                frameObservation.start(read: { [weak self] in _ = self?.core.eventSequence },
                                       changed: { [weak self] in self?.noteFrame() })
            } else {
                reset()
            }
        }
    }

    /// The slowest pace live frames may re-read the journal while the
    /// window watches.
    private static let liveReloadInterval: TimeInterval = 5
    @ObservationIgnored private var lastLoadAt = Date.distantPast
    @ObservationIgnored private var reloadTask: Task<Void, Never>?
    @ObservationIgnored private let frameObservation = LifecycleObservation()
    @ObservationIgnored private var loadGeneration = 0

    init(core: CoreModel) {
        self.core = core
    }

    /// Live attention stays a separate, labeled fact — the replay list
    /// never substitutes for the needs-me count happening right now.
    var liveAttention: Int { core.state?.asks.count ?? 0 }

    func load() async {
        guard !loading else { return }
        let generation = loadGeneration
        loading = true
        defer { if generation == loadGeneration { loading = false } }
        lastLoadAt = Date()
        do {
            // 512 is the journal's own bound; one call gets the whole
            // retained stream.
            let page = try await core.replayEvents(limit: 512)
            guard generation == loadGeneration else { return }
            events = page.events
            retained = page.retained
            dropped = page.dropped
            stream = page.stream
            resyncRequired = page.resyncRequired
            resyncReason = page.reason
            loadedAt = Date()
            error = nil
        } catch {
            guard generation == loadGeneration else { return }
            self.error = error.localizedDescription
        }
    }

    private func reset() {
        frameObservation.stop()
        reloadTask?.cancel()
        reloadTask = nil
        loadGeneration &+= 1
        loading = false
        events = []
        retained = 0
        dropped = 0
        stream = nil
        resyncRequired = false
        resyncReason = nil
        error = nil
        lastLoadAt = .distantPast
        loadedAt = nil
    }

    /// A daemon event landed — the journal the window renders is
    /// already stale. While it's open, reload now when the interval
    /// allows, else once when it opens up; a busy daemon gets one
    /// queued refresh, not one per frame.
    private func noteFrame() {
        guard isOpen, core.isLive, reloadTask == nil else { return }
        let wait = Self.liveReloadInterval - Date().timeIntervalSince(lastLoadAt)
        reloadTask = Task { [weak self] in
            if wait > 0 { try? await Task.sleep(for: .seconds(wait)) }
            guard let self, !Task.isCancelled, self.isOpen else { return }
            self.reloadTask = nil
            await self.load()
        }
    }
}
