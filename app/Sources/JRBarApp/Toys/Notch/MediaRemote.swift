import AppKit
import JRBarCore

enum MediaTransportSubmission: Equatable {
    case unavailable
    case submitted
    /// A write failed after it began; some bytes may have reached the helper.
    case uncertain
}

/// The private MediaRemote.framework — what every notch app (Alcove,
/// boring.notch) reads Now Playing through — loaded with dlopen and
/// every symbol resolved through dlsym. There is no framework link and
/// nothing is assumed: on a system where MediaRemote is absent or a
/// symbol went away the bridge just isn't built, and the island simply
/// never shows media. No errors, no crashes.
final class MediaRemoteBridge: @unchecked Sendable {
    /// `MRMediaRemoteCommand` values the island sends. The enum is
    /// NSUInteger-width; the values are stable across releases.
    enum Command: Int {
        case togglePlayPause = 2
        case nextTrack = 4
        case previousTrack = 5
    }

    private typealias InfoFunc = @convention(c) (DispatchQueue, @escaping ([String: Any]) -> Void) -> Void
    private typealias BoolFunc = @convention(c) (DispatchQueue, @escaping (Bool) -> Void) -> Void
    private typealias SendFunc = @convention(c) (Int, AnyObject?) -> Bool
    private typealias RegisterFunc = @convention(c) (DispatchQueue) -> Void
    private typealias SeekFunc = @convention(c) (Double) -> Bool

    private let getNowPlayingInfo: InfoFunc?
    private let getIsPlaying: BoolFunc?
    private let sendCommand: SendFunc?
    private let registerForNowPlayingNotifications: RegisterFunc?
    private let setElapsedTime: SeekFunc?

    /// nil when the framework or its entry points can't be resolved —
    /// a perfectly ordinary outcome, handled by never building one.
    init?() {
        guard let handle = dlopen("/System/Library/PrivateFrameworks/MediaRemote.framework/MediaRemote", RTLD_LAZY)
            ?? dlopen("/System/Library/PrivateFrameworks/MediaRemote.framework", RTLD_LAZY) else {
            return nil
        }
        func symbol<T>(_ name: String, as type: T.Type) -> T? {
            guard let pointer = dlsym(handle, name) else { return nil }
            return unsafeBitCast(pointer, to: T.self)
        }
        getNowPlayingInfo = symbol("MRMediaRemoteGetNowPlayingInfo", as: InfoFunc.self)
        getIsPlaying = symbol("MRMediaRemoteGetNowPlayingApplicationIsPlaying", as: BoolFunc.self)
        sendCommand = symbol("MRMediaRemoteSendCommand", as: SendFunc.self)
        registerForNowPlayingNotifications = symbol("MRMediaRemoteRegisterForNowPlayingNotifications",
                                                    as: RegisterFunc.self)
        setElapsedTime = symbol("MRMediaRemoteSetElapsedTime", as: SeekFunc.self)
        // Info alone is the feature; everything else is decoration on
        // top. On the way out, hand the framework back.
        guard getNowPlayingInfo != nil else { dlclose(handle); return nil }
    }

    /// Ask MediaRemote to deliver now-playing notifications to this
    /// process; a missing symbol just means we poll on our own schedule.
    func registerNotifications(on queue: DispatchQueue) {
        registerForNowPlayingNotifications?(queue)
    }

    /// The now-playing info dictionary, delivered on `queue`. A nil
    /// dictionary arrives as an empty one — callers read "no title".
    func nowPlayingInfo(on queue: DispatchQueue,
                        then handler: @escaping @Sendable ([String: Any]) -> Void) {
        guard let getNowPlayingInfo else { queue.async { handler([:]) }; return }
        getNowPlayingInfo(queue) { handler($0) }
    }

    /// Whether the now-playing app reports itself playing; nil-capable —
    /// a missing symbol leaves the playback-rate fallback inside
    /// `AlcoveMedia.summarize` to answer instead.
    func isPlaying(on queue: DispatchQueue, then handler: @escaping @Sendable (Bool?) -> Void) {
        guard let getIsPlaying else { queue.async { handler(nil) }; return }
        getIsPlaying(queue) { handler($0) }
    }

    /// A transport command. The return is MediaRemote's own "was it
    /// handled" — false when no app is listening, which is a shrug.
    @discardableResult
    func send(_ command: Command) -> Bool {
        sendCommand?(command.rawValue, nil) ?? false
    }

    /// A scrub: the playhead to `seconds` — `MRMediaRemoteSetElapsedTime`
    /// is a command the same entitlement-free surface `send` rides, so
    /// it answers where reads are gated.
    @discardableResult
    func seek(to seconds: Double) -> Bool {
        setElapsedTime?(seconds) ?? false
    }
}

/// The restart pace for the Now Playing helper after it dies: a few tries
/// spaced further apart, then it stops trying. Pure, so the pace can be
/// pinned. The count only resets for a helper that stayed up: a first
/// line alone proves nothing, since one that prints `null` and then
/// crashes would otherwise be respawned every few seconds forever.
struct AlcoveAdapterRetryPolicy: Equatable {
    var delays: [TimeInterval] = [5, 30, 120]
    /// How long after its first line a helper must live to count as
    /// having worked, which gives the next failure a fresh budget.
    var stableAfter: TimeInterval = 60
    private(set) var attempts = 0

    /// The wait before the next restart, or nil once the tries are used
    /// up. `liveFor` is how long the helper lived after its first line
    /// (nil if it never printed one).
    mutating func nextDelay(liveFor: TimeInterval?) -> TimeInterval? {
        if let liveFor, liveFor >= stableAfter { attempts = 0 }
        guard attempts < delays.count else { return nil }
        let delay = delays[attempts]
        attempts += 1
        return delay
    }

    mutating func reset() { attempts = 0 }
}

/// The island's Now Playing source, two readers under one switch:
///
/// * `AlcoveMediaAdapter` — `/usr/bin/perl` (an entitled platform
///   binary) running the embedded `jrbar_mediaremote` dylib, which
///   calls MediaRemote inside that process and streams JSON lines.
///   The only path that works on macOS 15.4+, where `mediaremoted`
///   refuses unentitled readers — which is this machine.
/// * `MediaRemoteBridge` — the in-process dlopen path, kept as the
///   fallback for releases where reads were never gated (and for the
///   `send` transport, which mediaremoted never gated). Plus Music's
///   own `com.apple.Music.playerInfo` payload, which Music posts to
///   every process regardless — parsed directly when the bridge reads
///   come back empty.
///
/// Started while the island is ours and visible with `mediaEnabled`
/// on; stopped otherwise — a parked island holds no listener, no child
/// process, and asks for nothing.
@MainActor
class AlcoveMediaMonitor {
    /// MediaRemote's distributed notification names — the constants'
    /// string values are their own names, so no symbol lookup is needed.
    /// They only fire for registered readers; on gated releases they
    /// simply never arrive, which the fallback ordering already covers.
    static let notificationNames = [
        "kMRMediaRemoteNowPlayingInfoDidChangeNotification",
        "kMRMediaRemoteNowPlayingApplicationIsPlayingDidChangeNotification",
        "kMRMediaRemoteNowPlayingApplicationDidChangeNotification",
        "com.apple.Music.playerInfo",
    ]

    /// The queue MediaRemote answers on; the hop to main is ours.
    private let answerQueue = DispatchQueue(label: "jrbar.alcove.mediaremote", qos: .utility)
    private var bridge: MediaRemoteBridge?
    private var adapter: AlcoveMediaAdapter?
    private var observers: [NSObjectProtocol] = []
    private var refreshWork: DispatchWorkItem?
    /// The last media Music's `playerInfo` named — held so a bridge
    /// refresh that comes back empty (gated) can still report what the
    /// distributed note itself announced. Stale past `musicPayloadLife`.
    private var musicMedia: (media: AlcoveMedia, at: Date)?
    /// A `playerInfo` payload speaks for this long; a Music that quit
    /// mid-song stops claiming the strip once it ages out.
    private static let musicPayloadLife: TimeInterval = 10
    /// The bridge path's own cadence while it is the only reader. On
    /// 15.4+ the distributed notes never arrive, so nothing else
    /// re-arms a refresh: without this poll a dead adapter means
    /// Spotify, browsers — everything but Music's own note — stay
    /// dark until a transport press. Cheap: one is-playing + info
    /// read on `answerQueue`. A `var` so tests poll on their own clock.
    var pollInterval: TimeInterval = 3
    /// The bridge path only runs reads while the adapter is dead —
    /// otherwise a gated empty read would overwrite the helper's truth.
    private(set) var adapterLive = false
    private(set) var running = false
    /// A test double's write to `adapterLive` — the real paths flip it
    /// in `startAdapter` and `adapterDidFail`.
    func markAdapterLive(_ value: Bool) { adapterLive = value }

    /// How a dead helper is restarted: the tries left, the pending
    /// restart, when this helper first spoke, and a run counter that
    /// retires a restart armed before a `stop`. Reset by `stop`, so
    /// every `start` begins with a fresh budget.
    private(set) var retryPolicy = AlcoveAdapterRetryPolicy()
    private var retryWork: DispatchWorkItem?
    private var adapterFirstLineAt: Date?
    private var runGeneration = 0
    private var bridgeReadGeneration = 0
    /// The clock the helper's life is measured on; a test moves it.
    var now: () -> Date = { Date() }

    /// The toy's hook: the freshly reduced media (or nil when nothing
    /// plays / no path produced one).
    var onChange: (@MainActor (AlcoveMedia?) -> Void)?

    /// A test double's write to `running` — the real paths flip it in
    /// `start`/`stop`.
    func markRunning(_ value: Bool) { running = value }

    func start() {
        guard !running else { return }
        running = true
        // Keep the bridge ready for helper failure. Reads run while the
        // adapter is dead; commands use it only when the helper is unavailable.
        bridge = MediaRemoteBridge()
        bridge?.registerNotifications(on: .main)
        let center = DistributedNotificationCenter.default()
        for name in Self.notificationNames {
            observers.append(center.addObserver(forName: Notification.Name(name), object: nil, queue: .main) { [weak self] note in
                // Music's payload is data in its own right — parse it in
                // the block so only Sendable values cross to main.
                var musicMedia: AlcoveMedia?
                var musicStopped = false
                if name == "com.apple.Music.playerInfo" {
                    let payload = note.userInfo as? [String: Any] ?? [:]
                    musicMedia = AlcoveMedia.summarize(musicPlayerInfo: payload)
                    musicStopped = (payload["Player State"] as? String) == "Stopped"
                }
                MainActor.assumeIsolated {
                    self?.noteDistributed(name: name, musicMedia: musicMedia, musicStopped: musicStopped)
                }
            })
        }
        startAdapter()
        refresh()
    }

    /// Spawn the entitled reader; a dead path (no perl, no dylib, an
    /// early exit) flips `adapterLive` off and leaves the bridge's
    /// refresh cycle in charge until the restart pace (see
    /// `adapterDidFail`) brings the helper back. Internal so a test
    /// double can stand the adapter down without spawning perl.
    func startAdapter() {
        bridgeReadGeneration &+= 1
        let adapter = AlcoveMediaAdapter()
        adapterFirstLineAt = nil
        adapter.onChange = { [weak self] media in self?.adapterDidReport(media) }
        adapter.onFailure = { [weak self] in self?.adapterDidFail() }
        self.adapter = adapter
        adapterLive = true
        adapter.start()
        // The adapter reports its own death through onFailure — but a
        // `start` that silently couldn't run still needs the flag down.
        if !adapter.running { adapterLive = false }
    }

    /// A line from the helper. The first one marks when it began to
    /// live, which the restart pace weighs against a later death.
    func adapterDidReport(_ media: AlcoveMedia?) {
        bridgeReadGeneration &+= 1
        if adapterFirstLineAt == nil { adapterFirstLineAt = now() }
        noteMedia(media)
    }

    /// The helper died (or never spoke): the in-process bridge takes the
    /// reads now, and a restart is armed. Internal so a test drives it.
    func adapterDidFail() {
        adapterLive = false
        adapter = nil
        refresh()
        scheduleAdapterRetry()
    }

    /// Bring the helper back after a wait, a few times: a slow first
    /// launch at login or one crash must not leave Spotify, browsers and
    /// everything but Music dark for the rest of the run. The tries are
    /// bounded, so a helper that can never run (no perl, an entitlement
    /// dropped) stops costing a spawn, and the give-up is logged once;
    /// the next `start` has a fresh budget. A `stop` cancels the wait,
    /// which keeps a parked island free of any child process.
    private func scheduleAdapterRetry() {
        guard running else { return }
        let firstLineAt = adapterFirstLineAt
        adapterFirstLineAt = nil
        let liveFor = firstLineAt.map { now().timeIntervalSince($0) }
        guard let delay = retryPolicy.nextDelay(liveFor: liveFor) else {
            let tries = retryPolicy.delays.count
            AlcoveMediaAdapter.log.error("Now Playing: gave up after \(tries, privacy: .public) restarts; in-process MediaRemote only until Media is toggled or the island is re-shown")
            return
        }
        AlcoveMediaAdapter.log.info("Now Playing: restarting the helper in \(Int(delay), privacy: .public) s")
        let generation = runGeneration
        armAdapterRetry(after: delay) { [weak self] in
            guard let self, self.running, self.adapter == nil,
                  generation == self.runGeneration else { return }
            self.startAdapter()
        }
    }

    /// Run `work` after `delay`, replacing any restart still waiting.
    /// A test double captures the delay and the closure and fires it by
    /// hand.
    func armAdapterRetry(after delay: TimeInterval, _ work: @escaping @MainActor () -> Void) {
        retryWork?.cancel()
        let item = DispatchWorkItem { MainActor.assumeIsolated { work() } }
        retryWork = item
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: item)
    }

    private func noteMedia(_ media: AlcoveMedia?) {
        guard running else { return }
        onChange?(media)
    }

    /// A distributed note landed: Music's payload is data in its own
    /// right (and the only ungated source on 15.4+); the MediaRemote
    /// names are refresh triggers for the bridge path.
    private func noteDistributed(name: String, musicMedia media: AlcoveMedia?,
                                 musicStopped: Bool = false) {
        if name == "com.apple.Music.playerInfo" {
            if let media {
                musicMedia = (media, Date())
                if !adapterLive { noteMedia(media) }
            } else if musicStopped {
                // "Stopped" is a fact, not a gap — drop the held track.
                musicMedia = nil
                if !adapterLive { noteMedia(nil) }
            }
            return
        }
        scheduleRefresh()
    }

    func stop() {
        running = false
        runGeneration &+= 1
        retryWork?.cancel()
        retryWork = nil
        retryPolicy.reset()
        adapterFirstLineAt = nil
        refreshWork?.cancel()
        refreshWork = nil
        adapter?.stop()
        adapter = nil
        adapterLive = false
        for observer in observers { DistributedNotificationCenter.default().removeObserver(observer) }
        observers = []
        bridge = nil
        musicMedia = nil
        onChange?(nil)
    }

    /// A transport command plus a follow-up refresh: the notification
    /// usually arrives on its own, but the re-read keeps the capsule
    /// honest on a player that never posts one.
    func send(_ command: MediaRemoteBridge.Command) {
        Self.routeCommand(adapter: {
            guard adapterLive, let adapter else { return .unavailable }
            return adapter.send(command)
        }, fallback: { bridge?.send(command) })
        scheduleRefresh(after: 0.5)
    }

    /// Only definite non-delivery permits another transport. Retrying an
    /// uncertain toggle or skip could execute it twice.
    static func routeCommand(adapter: () -> MediaTransportSubmission, fallback: () -> Void) {
        if adapter() == .unavailable { fallback() }
    }

    /// A scrub uses one transport; the follow-up reports its landed playhead.
    func seek(to seconds: Double) {
        Self.routeCommand(adapter: {
            guard adapterLive, let adapter else { return .unavailable }
            return adapter.seek(to: seconds)
        }, fallback: { bridge?.seek(to: seconds) })
        scheduleRefresh(after: 0.4)
    }

    /// Notifications arrive in bursts (info + is-playing + app-change
    /// for one track change); one refresh 0.2 s out answers them all.
    private func scheduleRefresh(after delay: TimeInterval = 0.2) {
        guard !adapterLive else { return }
        refreshWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.refresh() }
        }
        refreshWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    /// One read: the is-playing flag, then the info dictionary, reduced
    /// by `AlcoveMedia.summarize` and handed to the toy on the main
    /// actor. The flag is fetched first so the dictionary — not Sendable
    /// — only ever arrives as a closure parameter, never a capture.
    /// Skipped while the adapter is alive: on gated releases the read
    /// answers empty, and empty would erase the helper's real track.
    private func refresh() {
        guard running, !adapterLive else { return }
        // While the bridge is the reader it is also the only clock —
        // re-arm the next read here so the strip keeps tracking a
        // player that never posts a note we can hear. A distributed
        // note or a transport's faster `scheduleRefresh` simply
        // replaces this deadline; the moment the adapter reports live
        // the guard stops the chain.
        scheduleRefresh(after: pollInterval)
        guard let bridge else {
            noteMedia(musicMedia.flatMap { Date().timeIntervalSince($0.at) < Self.musicPayloadLife ? $0.media : nil })
            return
        }
        let queue = answerQueue
        let publish = beginBridgeRead()
        bridge.isPlaying(on: queue) { playing in
            bridge.nowPlayingInfo(on: queue) { info in
                let media = AlcoveMedia.summarize(info, isPlaying: playing)
                Task { @MainActor in publish(media) }
            }
        }
    }

    /// A deferred bridge answer belongs to this run and this read only.
    /// Internal so tests can complete a read without loading MediaRemote.
    func beginBridgeRead() -> @MainActor (AlcoveMedia?) -> Void {
        bridgeReadGeneration &+= 1
        let read = bridgeReadGeneration
        let run = runGeneration
        return { [weak self] media in
            guard let self, self.running, !self.adapterLive,
                  self.runGeneration == run, self.bridgeReadGeneration == read else { return }
            if let media {
                self.noteMedia(media)
            } else if let held = self.musicMedia,
                      Date().timeIntervalSince(held.at) < Self.musicPayloadLife {
                self.noteMedia(held.media)
            } else {
                self.noteMedia(nil)
            }
        }
    }
}

/// The one Now Playing source every surface reads. `AlcoveMediaMonitor`
/// spawns a perl helper and registers distributed observers; two of
/// them running (the island's and the pinned card's) meant two helpers,
/// two dylib maps, and two surfaces that could disagree about the
/// track. The feed owns exactly one monitor, starts it when the first
/// reader subscribes and stops it when the last leaves, and hands
/// every reader the same `media`.
@MainActor
final class MediaFeed {
    static let shared = MediaFeed()

    private let monitor: AlcoveMediaMonitor
    private var readers: [UUID: @MainActor (AlcoveMedia?) -> Void] = [:]
    private var deliveryGeneration = 0
    /// The latest reduce — a new reader gets it on subscribe.
    private(set) var media: AlcoveMedia?
    /// Distinguishes an empty reading from a stream that has not answered yet.
    private(set) var hasSnapshot = false

    init(monitor: AlcoveMediaMonitor? = nil) {
        self.monitor = monitor ?? AlcoveMediaMonitor()
        self.monitor.onChange = { [weak self] media in
            guard let self else { return }
            self.media = media
            self.hasSnapshot = true
            self.deliveryGeneration &+= 1
            let generation = self.deliveryGeneration
            for (token, reader) in self.readers {
                guard generation == self.deliveryGeneration else { break }
                if self.readers[token] != nil { reader(media) }
            }
        }
    }

    var isRunning: Bool { monitor.running }
    var readerCount: Int { readers.count }

    /// Subscribe; the background service starts with the first reader. The current
    /// media is delivered immediately so a late reader is never blank
    /// until the next change.
    @discardableResult
    func subscribe(_ reader: @escaping @MainActor (AlcoveMedia?) -> Void) -> UUID {
        let token = UUID()
        readers[token] = reader
        if readers.count == 1 { monitor.start() }
        reader(media)
        return token
    }

    /// Unsubscribe; the background service stops with the last reader and the held
    /// media clears — nothing plays for nobody.
    func unsubscribe(_ token: UUID) {
        guard readers.removeValue(forKey: token) != nil else { return }
        if readers.isEmpty {
            monitor.stop()
            media = nil
            hasSnapshot = false
        }
    }

    /// A transport command on the live path — a no-op with no source.
    func send(_ command: MediaRemoteBridge.Command) {
        guard media != nil else { return }
        monitor.send(command)
    }

    /// A scrub — same live-path rule as `send`.
    func seek(to seconds: Double) {
        guard media != nil else { return }
        monitor.seek(to: seconds)
    }
}
