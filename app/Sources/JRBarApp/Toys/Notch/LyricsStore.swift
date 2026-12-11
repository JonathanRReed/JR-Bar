import Foundation
import JRBarCore

/// Synced lyrics from LRCLIB — the free, keyless service boring.notch,
/// Atoll and Notchy all draw on. The store watches the media feed: a
/// new track keys one lookup (cache first, network on a miss), and the
/// card reads `lyrics.line(at: playhead)` on its own timeline tick —
/// nothing here blocks the UI or the media push.
///
/// Honesty rules (T48):
/// * A track with no artist/title never reaches the network, and until
///   the Lyrics switch is on and agreed to no track does. Both are off
///   out of the box: nothing leaves the Mac without opt-in.
/// * A genuine miss is cached too — a song with no lyrics doesn't
///   re-fetch every time it comes on — and both hits and misses persist
///   across launches (`LyricsDiskCache`), so the regular rotation asks
///   once. A lookup that could not be answered (offline, a timeout, a
///   429 or a 5xx) is not a miss: nothing is remembered, and it asks
///   again after a short cool-down.
/// * Instrumental tracks (`instrumental: true`) land as a cached nil
///   the same way: silence, not a spinner.
/// * Only title/artist/album/duration leave the machine — the same
///   fields the player itself broadcasts.
/// What one lookup came to: the words, a real "LRCLIB has none", or no
/// answer at all. Only the first two are remembered.
enum LyricsLookup: Equatable, Sendable {
    case found(SyncedLyrics)
    case absent
    case unavailable
}

/// One request's answer before it is read as lyrics: a body, LRCLIB's
/// own 404, or anything that says nothing about the track (an error, a
/// timeout, any other status).
enum LyricsResponse {
    case body(Data)
    case notFound
    case failed
}

@MainActor
@Observable
final class LyricsStore {
    /// The lyrics for the current track — nil while fetching, when
    /// the track has none, or when no track plays. The card hides
    /// its lyric line on nil; it never shows a stale track's words.
    private(set) var lyrics: SyncedLyrics?

    /// Up to 64 answers by track key. Misses keep their expiry when
    /// loaded from disk. The oldest answer leaves when the cache is full.
    private var cache: [String: LyricsDiskCache.Entry] = [:]
    private var cacheOrder: [String] = []
    private static let cacheCap = 64

    /// The key this `lyrics` value answers — a stale fetch landing
    /// after the track changed publishes nothing.
    private var currentKey: String?
    /// In-flight keys — a second observer of the same track doesn't
    /// double the request. Read by tests: a key here is a lookup on
    /// its way to LRCLIB.
    private(set) var inFlight: Set<String> = []
    @ObservationIgnored private(set) var lookupTasks: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var lookupOwners: [String: UUID] = [:]
    @ObservationIgnored var lookupOverride: (@MainActor (LyricsQuery) async -> LyricsLookup)?

    /// Keys whose lookup could not be answered, and when each may ask
    /// again. In memory only, never on disk, and pruned with the cache's
    /// cap: it bounds a skip loop from track A to B and back, not a
    /// cached answer.
    @ObservationIgnored private var retryAfter: [String: Date] = [:]
    static let retryCooldown: TimeInterval = 120

    private let session: URLSession
    private let now: () -> Date
    /// Lookups that outlive the launch — hits and misses both, so the
    /// regular rotation never re-asks LRCLIB. nil keeps memory only.
    private let disk: LyricsDiskCache?

    /// The Lyrics switch and its consent (`NotchSettings.lyricsAllowed`).
    /// Off, as it starts, nothing about the track leaves the machine
    /// and the line stays down.
    var enabled: () -> Bool = { false }
    /// Whether the card offers its one-line chip: the switch is on in
    /// Settings but LRCLIB was never agreed to. Never while it is off.
    var offersConsent: () -> Bool = { false }
    /// The chip's click — records the yes; the caller re-notes the track.
    var consent: () -> Void = {}

    init(session: URLSession = .shared, diskURL: URL? = nil,
         now: @escaping () -> Date = { Date() }) {
        self.session = session
        self.now = now
        disk = diskURL.map(LyricsDiskCache.init(url:))
    }

    /// The media feed's push — nil media clears the line; a new track
    /// swaps lyrics (cached — memory, then disk) or fetches (missed).
    func note(media: AlcoveMedia?) {
        guard enabled(), let media,
              let query = LyricsQuery(media: media) else {
            reset()
            return
        }
        let key = query.cacheKey
        let date = now()
        let expired = cache[key]?.missExpiry.map { $0 <= date } ?? false
        if expired {
            cache.removeValue(forKey: key)
            cacheOrder.removeAll { $0 == key }
        }
        guard key != currentKey || expired || retryDue(key) else { return }
        currentKey = key
        if let hit = cache[key] {
            lyrics = hit.lyrics
            return
        }
        if let stored = disk?.lookupEntry(key, now: date) {
            remember(stored, for: key)
            lyrics = stored.lyrics
            return
        }
        lyrics = nil
        // A lookup that could not be answered waits out its cool-down.
        guard (retryAfter[key] ?? .distantPast) <= now() else { return }
        fetch(query, key: key)
    }

    /// The playing track's lookup went unanswered and its cool-down has
    /// passed: the next media push (a play, a pause, a seek) asks again,
    /// with no timer to do it.
    private func retryDue(_ key: String) -> Bool {
        guard let due = retryAfter[key], due <= now() else { return false }
        return !inFlight.contains(key) && cache[key] == nil
    }

    private func remember(_ found: LyricsDiskCache.Entry, for key: String) {
        guard cache[key] == nil else { return }
        cache[key] = found
        cacheOrder.append(key)
        if cacheOrder.count > Self.cacheCap {
            for stale in cacheOrder.prefix(cacheOrder.count - Self.cacheCap) {
                cache.removeValue(forKey: stale)
            }
            cacheOrder.removeFirst(cacheOrder.count - Self.cacheCap)
        }
    }

    /// The shelf stops — the line goes down with the row.
    func reset() {
        lyrics = nil
        currentKey = nil
        for task in lookupTasks.values { task.cancel() }
        lookupTasks.removeAll()
        lookupOwners.removeAll()
        inFlight.removeAll()
    }

    /// One ask per key, guarded against stale landing: whatever comes
    /// back caches under its key but publishes only if that key is
    /// still the playing track. A lookup with no answer caches nothing.
    private func fetch(_ query: LyricsQuery, key: String) {
        guard inFlight.insert(key).inserted else { return }
        let owner = UUID()
        lookupOwners[key] = owner
        lookupTasks[key] = Task {
            defer {
                if lookupOwners[key] == owner {
                    lookupOwners[key] = nil
                    lookupTasks[key] = nil
                    inFlight.remove(key)
                }
            }
            guard !Task.isCancelled, enabled(), lookupOwners[key] == owner else { return }
            let outcome: LyricsLookup
            if let lookupOverride { outcome = await lookupOverride(query) }
            else { outcome = await Self.lookup(query, session: session, allowed: { self.enabled() }) }
            guard !Task.isCancelled, enabled(), lookupOwners[key] == owner else { return }
            switch outcome {
            case .found(let found):
                settle(found, for: key)
            case .absent:
                settle(nil, for: key)
            case .unavailable:
                coolDown(key)
            }
        }
    }

    /// A real answer: remembered in memory and on disk, published if it
    /// is still the playing track's.
    private func settle(_ found: SyncedLyrics?, for key: String) {
        retryAfter[key] = nil
        let date = now()
        let expiry = found == nil ? date.addingTimeInterval(LyricsDiskCache.missLife) : nil
        remember(LyricsDiskCache.Entry(lyrics: found, missExpiry: expiry), for: key)
        disk?.store(found, for: key, now: date)
        if currentKey == key { lyrics = found }
    }

    /// No answer: nothing is remembered, and the key may ask again once
    /// the cool-down has passed.
    private func coolDown(_ key: String) {
        retryAfter[key] = now().addingTimeInterval(Self.retryCooldown)
        guard retryAfter.count > Self.cacheCap else { return }
        let newest = retryAfter.sorted { $0.value > $1.value }.prefix(Self.cacheCap)
        retryAfter = Dictionary(uniqueKeysWithValues: newest.map { ($0.key, $0.value) })
    }

    /// The network half: `/api/get` with the best fields first — it's
    /// the exact-match endpoint; a miss falls to `/api/search` whose
    /// nearest-duration candidate still must carry synced lyrics.
    /// Found wins. "None" is `.absent` only when both endpoints
    /// answered that there are none; if either could not be asked or
    /// gave nothing readable, the lookup is `.unavailable` — never a
    /// remembered "no lyrics".
    static func lookup(_ query: LyricsQuery,
                       session: URLSession,
                       allowed: @MainActor () -> Bool = { true }) async -> LyricsLookup {
        guard !Task.isCancelled, allowed() else { return .unavailable }
        let exact = await get(query, session: session, allowed: allowed)
        guard !Task.isCancelled, allowed() else { return .unavailable }
        if case .found = exact { return exact }
        let nearest = await search(query, session: session, allowed: allowed)
        guard !Task.isCancelled, allowed() else { return .unavailable }
        if case .found = nearest { return nearest }
        let bothAnswered = exact == .absent && nearest == .absent
        return bothAnswered ? .absent : .unavailable
    }

    private static func get(_ query: LyricsQuery,
                            session: URLSession, allowed: @MainActor () -> Bool) async -> LyricsLookup {
        var items = [
            URLQueryItem(name: "track_name", value: query.title),
            URLQueryItem(name: "artist_name", value: query.artist),
        ]
        if let album = query.album, !album.isEmpty {
            items.append(URLQueryItem(name: "album_name", value: album))
        }
        if let duration = query.duration {
            items.append(URLQueryItem(name: "duration", value: String(duration)))
        }
        guard let url = url(path: "/api/get", items: items) else { return .unavailable }
        switch await data(for: url, session: session, allowed: allowed) {
        case .failed:
            return .unavailable
        case .notFound:
            return .absent
        case .body(let data):
            // A 200 that is not a record (a captive portal's page, an
            // empty body) says nothing about the track.
            guard let record = try? JSONDecoder().decode(LRCLIBRecord.self, from: data)
            else { return .unavailable }
            guard let synced = record.synced else { return .absent }
            return .found(synced)
        }
    }

    private static func search(_ query: LyricsQuery,
                               session: URLSession, allowed: @MainActor () -> Bool) async -> LyricsLookup {
        let items = [
            URLQueryItem(name: "track_name", value: query.title),
            URLQueryItem(name: "artist_name", value: query.artist),
        ]
        guard let url = url(path: "/api/search", items: items) else { return .unavailable }
        switch await data(for: url, session: session, allowed: allowed) {
        case .failed:
            return .unavailable
        case .notFound:
            return .absent
        case .body(let data):
            guard let records = try? JSONDecoder().decode([LRCLIBRecord].self, from: data)
            else { return .unavailable }
            // The best synced candidate: nearest duration to what plays,
            // within a sloppy-mastering window; un-durated queries take
            // the first synced hit.
            let synced = records.filter { $0.synced != nil }
            guard !synced.isEmpty else { return .absent }
            let best: SyncedLyrics?
            if let target = query.duration {
                let inWindow = synced.filter { $0.durationSeconds.map { abs($0 - target) <= 6 } ?? false }
                let nearest = inWindow.min { abs(($0.durationSeconds ?? 0) - target)
                                            < abs(($1.durationSeconds ?? 0) - target) }
                best = nearest?.synced
            } else {
                best = synced[0].synced
            }
            guard let best else { return .absent }
            return .found(best)
        }
    }

    private static func url(path: String, items: [URLQueryItem]) -> URL? {
        var components = URLComponents()
        components.scheme = "https"
        components.host = "lrclib.net"
        components.path = path
        components.queryItems = items
        return components.url
    }

    private static let maxResponseBytes = 512 * 1024

    private static func data(for url: URL,
                             session: URLSession, allowed: @MainActor () -> Bool) async -> LyricsResponse {
        guard !Task.isCancelled, allowed() else { return .failed }
        var request = URLRequest(url: url)
        request.timeoutInterval = 10
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "dev"
        request.setValue("JR-Bar/\(version) (https://github.com/jonathanreed/jr-bar)",
                         forHTTPHeaderField: "User-Agent")
        guard let (data, response) = try? await session.data(for: request),
              !Task.isCancelled, allowed(),
              let http = response as? HTTPURLResponse
        else { return .failed }
        if http.statusCode == 404 { return .notFound }
        guard (200..<300).contains(http.statusCode), data.count <= Self.maxResponseBytes else { return .failed }
        return .body(data)
    }
}

/// The lyrics lookups kept across launches, one small JSON file under
/// Application Support/JR-Bar. A hit is kept for good; a miss for a
/// week (lyrics do get added), and the file holds at most `cap` tracks,
/// oldest out first. Loaded on first use, so a surface that never plays
/// a track never reads it.
@MainActor
final class LyricsDiskCache {
    struct Entry {
        let lyrics: SyncedLyrics?
        let missExpiry: Date?
    }

    struct Stored: Codable {
        struct Line: Codable {
            var t: Double
            var s: String
        }
        /// nil: LRCLIB had nothing synced for this track.
        var lines: [Line]?
        var at: Date

        var isValid: Bool {
            guard at.timeIntervalSince1970.isFinite else { return false }
            guard let lines else { return true }
            guard lines.count <= LyricsDiskCache.maxEntryLines else { return false }
            var totalBytes = 0
            for line in lines {
                guard line.t.isFinite, line.t >= 0 else { return false }
                let bytes = line.s.utf8.count
                guard bytes <= LyricsDiskCache.maxLineTextBytes else { return false }
                totalBytes += bytes
                guard totalBytes <= LyricsDiskCache.maxEntryTextBytes else { return false }
            }
            return true
        }
    }

    static let cap = 400
    static let missLife: TimeInterval = 7 * 24 * 3600
    nonisolated static let maxFileBytes = 4 * 1024 * 1024
    nonisolated static let maxKeyBytes = 1024
    nonisolated static let maxEntryLines = SyncedLyrics.maxLines
    nonisolated static let maxLineTextBytes = SyncedLyrics.maxLineBytes
    nonisolated static let maxEntryTextBytes = SyncedLyrics.maxTotalTextBytes

    static func defaultURL() -> URL {
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return support.appendingPathComponent("JR-Bar", isDirectory: true)
            .appendingPathComponent("lyrics-cache.json")
    }

    let url: URL
    private var entries: [String: Stored]?

    init(url: URL) {
        self.url = url
    }

    /// `.some(nil)` is a remembered miss; nil is "never looked up".
    func lookup(_ key: String, now: Date = Date()) -> SyncedLyrics?? {
        guard let entry = lookupEntry(key, now: now) else { return nil }
        return .some(entry.lyrics)
    }

    func lookupEntry(_ key: String, now: Date) -> Entry? {
        guard let stored = load()[key] else { return nil }
        guard let lines = stored.lines else {
            let expiry = stored.at.addingTimeInterval(Self.missLife)
            return now < expiry ? Entry(lyrics: nil, missExpiry: expiry) : nil
        }
        let lyrics = SyncedLyrics(lines: lines.map { SyncedLyrics.Line(time: $0.t, text: $0.s) })
        return Entry(lyrics: lyrics, missExpiry: nil)
    }

    func store(_ lyrics: SyncedLyrics?, for key: String, now: Date = Date()) {
        guard key.utf8.count <= Self.maxKeyBytes else { return }
        let stored = Stored(lines: lyrics?.lines.map { Stored.Line(t: $0.time, s: $0.text) }, at: now)
        guard stored.isValid else { return }
        var all = load()
        all[key] = stored
        if all.count > Self.cap {
            let oldest = all.sorted { $0.value.at < $1.value.at }.prefix(all.count - Self.cap)
            for (stale, _) in oldest { all.removeValue(forKey: stale) }
        }
        let encoder = JSONEncoder()
        var encoded = try? encoder.encode(all)
        while let current = encoded, current.count > Self.maxFileBytes, all.count > 1 {
            let oldestKey = all
                .filter { $0.key != key }
                .min { $0.value.at < $1.value.at }?
                .key
            guard let oldestKey else { break }
            all.removeValue(forKey: oldestKey)
            encoded = try? encoder.encode(all)
        }
        guard let data = encoded, data.count <= Self.maxFileBytes else { return }
        entries = all
        try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                 withIntermediateDirectories: true)
        try? data.write(to: url, options: .atomic)
    }

    private func load() -> [String: Stored] {
        if let entries { return entries }
        if let size = (try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? NSNumber)?.intValue,
           size < 0 || size > Self.maxFileBytes {
            entries = [:]
            return [:]
        }
        let decoded = (try? Data(contentsOf: url))
            .flatMap { data -> LenientEntries<Stored>? in
                guard data.count <= Self.maxFileBytes else { return nil }
                return try? JSONDecoder().decode(LenientEntries<Stored>.self, from: data)
            }
            .map { loaded in
                loaded.values.filter { $0.key.utf8.count <= Self.maxKeyBytes && $0.value.isValid }
            } ?? [:]
        var read = decoded
        if read.count > Self.cap {
            let oldest = read.sorted { $0.value.at < $1.value.at }.prefix(read.count - Self.cap)
            for (stale, _) in oldest { read.removeValue(forKey: stale) }
        }
        entries = read
        return read
    }
}

/// One LRCLIB record — both lyric fields can be null (instrumentals),
/// and plain text alone doesn't count: the row syncs or stays silent.
/// `duration` decodes leniently: a record that omits it (or serves a
/// string) yields nil rather than sinking the whole `/api/search`
/// array with one `keyNotFound`.
struct LRCLIBRecord: Decodable {
    let duration: Double?
    let syncedLyrics: String?

    private enum CodingKeys: String, CodingKey {
        case duration, syncedLyrics
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        duration = try? c.decodeIfPresent(Double.self, forKey: .duration)
        syncedLyrics = try c.decodeIfPresent(String.self, forKey: .syncedLyrics)
    }

    /// Whole seconds for the nearest-match window — a non-finite or
    /// absurd server value is "un-durated", never a trap in `Int()`.
    var durationSeconds: Int? {
        duration.flatMap { Int(clampingFinite: $0.rounded(), to: 0...86_400) }
    }

    var synced: SyncedLyrics? {
        guard let syncedLyrics else { return nil }
        let parsed = SyncedLyrics.parse(syncedLyrics).applyingOffset(in: syncedLyrics)
        return parsed.lines.isEmpty ? nil : parsed
    }
}

extension SyncedLyrics {
    /// The LRC `[offset:±ms]` tag, applied: a positive offset makes the
    /// words arrive sooner (every stamp moves earlier by that many
    /// milliseconds), a negative one later. The parser drops the tag
    /// with the other metadata; without it a file mastered with an
    /// offset runs a beat off the music for its whole length.
    func applyingOffset(in lrc: String) -> SyncedLyrics {
        guard let offset = Self.offsetMilliseconds(in: lrc), offset != 0 else { return self }
        let shift = Double(offset) / 1000
        return SyncedLyrics(lines: lines.map { Line(time: max(0, $0.time - shift), text: $0.text) })
    }

    /// `[offset:+250]` → 250; nil when the file carries none.
    static func offsetMilliseconds(in lrc: String) -> Int? {
        for raw in lrc.components(separatedBy: .newlines) {
            let line = raw.trimmingCharacters(in: .whitespaces).lowercased()
            guard line.hasPrefix("[offset:"), line.hasSuffix("]") else { continue }
            let value = line.dropFirst("[offset:".count).dropLast()
                .trimmingCharacters(in: .whitespaces)
            return Int(value.hasPrefix("+") ? String(value.dropFirst()) : value)
        }
        return nil
    }

    /// The lyric after the one at `seconds` — the row's faint second
    /// line — and how far through the current line the playhead is
    /// (0…1), for the sweep. nil progress before the first stamp.
    func position(at seconds: Double) -> (next: String?, progress: Double?) {
        var lo = 0, hi = lines.count
        while lo < hi {
            let mid = (lo + hi) / 2
            if lines[mid].time <= seconds { lo = mid + 1 } else { hi = mid }
        }
        // `lo` is the first line still to come.
        let next = lines[lo...].first { !$0.text.isEmpty }?.text
        guard lo > 0 else { return (next, nil) }
        let start = lines[lo - 1].time
        let end = lo < lines.count ? lines[lo].time : start + 4
        let span = max(0.1, end - start)
        return (next, min(1, max(0, (seconds - start) / span)))
    }
}
