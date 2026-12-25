import Foundation
import JRBarCore
import Observation

/// What the Usage Center's Trends page draws: one chart for every provider,
/// for the window's own range and metric. It reads only while the page is
/// on screen.
@MainActor
@Observable
final class UsageTrendsStore {
    let core: CoreModel
    var isLive: Bool { core.isLive }

    init(core: CoreModel) {
        self.core = core
        self.fetchGraph = { [weak core] days, metric, providers in
            guard let core else { throw CoreClientError.notConnected }
            return try await core.usageGraph(days: days, metric: metric, providers: providers)
        }
        self.fetchGraphProviderIDs = { [weak core] in
            guard let core else { throw CoreClientError.notConnected }
            return try await core.listProviders().map(\.id)
        }
    }

    /// The `usage_graph` document — the shared-axis multi-provider
    /// chart the daemon computes from local transcripts.
    private(set) var usagePresentation: UsageGraphView.Presentation?
    var graph: CoreUsageGraphDocument? {
        get { usagePresentation?.source }
        set { usagePresentation = newValue.map(UsageGraphView.Presentation.init) }
    }
    var graphLoading = false
    var graphError: String?
    private(set) var graphHistoryDisabled = false
    var tokenHistoryOff: Bool {
        graphHistoryDisabled || core.settings.map { SettingsDocument($0.document).bool("token_history_enabled") == false } == true
    }

    func enableTokenHistory() {
        Task { [weak self] in
            guard let self else { return }
            do {
                let reply = try await self.core.setSetting("token_history_enabled", value: .bool(true))
                guard reply.ok else {
                    self.graphError = reply.error?.message ?? "Could not turn on token history"
                    return
                }
                self.graphHistoryDisabled = false
                await self.loadGraph()
            } catch { self.graphError = UsageCenterStore.describe(error) }
        }
    }

    /// When the current document was fetched — the page re-asks
    /// once it's stale rather than showing yesterday's chart as fresh.
    var graphLoadedAt: Date?
    /// The doc cache answers an unchanged corpus in well under a second,
    /// so staleness can be cheaply re-checked every time the page opens.
    static let graphStalenessHorizon: TimeInterval = 60
    /// Which request `graph` belongs to — a stale reply cannot
    /// overwrite a newer pick's document (same discipline as
    /// `timelineSessionID`).
    var graphRequestKey: String?
    /// One graph request at a time, followed by the latest changed pick.
    @ObservationIgnored private(set) var graphInFlight = false
    @ObservationIgnored private var graphRead: Task<UsageGraphView.Presentation, Error>?
    @ObservationIgnored private var graphFollowUp = false
    @ObservationIgnored private var graphContinuationGeneration: UInt64 = 0
    @ObservationIgnored private var graphQueuedContinuation: UInt64?
    private(set) var graphNextScanAt: Date?
    @ObservationIgnored var graphClock: @MainActor () -> Date = { Date() }
    static let graphScanRetryInterval: TimeInterval = 2
    /// The `usage_graph` round trip, replaceable in tests.
    @ObservationIgnored var fetchGraph: @MainActor (_ days: Int, _ metric: String, _ providers: [String]?)
        async throws -> CoreUsageGraphDocument
    var graphDays = 30
    /// `tokens` | `cost` | `sessions` | `percent`.
    var graphMetric = "tokens"
    var graphComposition = false
    /// nil = the daemon's stored provider set; once the user toggles,
    /// the explicit set is what gets asked for.
    var graphProviders: [String]?
    /// Chartable provider ids for the picker — the daemon's registry
    /// plus any series-only source (t3code) a reply names.
    var graphProviderOptions: [String] = []
    @ObservationIgnored private var graphRegistryProviderIDs: [String] = []
    @ObservationIgnored var fetchGraphProviderIDs: @MainActor () async throws -> [String]
    var graphProvidersLoaded = false

    /// Whether the page is on screen. Leaving it stops the read.
    var isShown = false {
        didSet { if oldValue, !isShown { cancelGraphLoad() } }
    }

    /// The page opened, or the window's range or metric changed under it.
    func show(days: Int, metric: String) {
        isShown = true
        graphDays = days
        graphMetric = metric
        guard isLive else { return }
        Task { await loadGraphProvidersIfNeeded() }
        let stale = graphLoadedAt.map { graphClock().timeIntervalSince($0) > Self.graphStalenessHorizon } ?? true
        if graph == nil || stale || graphRequestKey != graphPickKey { Task { await loadGraph() } }
    }

    private func invalidateGraphContinuation() {
        graphContinuationGeneration &+= 1
        graphQueuedContinuation = nil
        graphNextScanAt = nil
    }

    private func cancelGraphLoad() {
        invalidateGraphContinuation()
        graphFollowUp = false
        if let graphRead {
            graphLoadedAt = nil
            graphRead.cancel()
        }
    }

    @discardableResult
    func continueGraphScanIfDue(at instant: Date) -> Task<Void, Never>? {
        guard isShown, isLive, !graphInFlight,
              graphQueuedContinuation == nil else { return nil }
        guard let deadline = graphNextScanAt else {
            let reading = graph?.graph.readingFiles ?? 0
            if reading > 0, graphError == nil {
                graphNextScanAt = instant.addingTimeInterval(Self.graphScanRetryInterval)
            }
            return nil
        }
        guard deadline <= instant else { return nil }
        graphNextScanAt = nil
        let generation = graphContinuationGeneration
        graphQueuedContinuation = generation
        return Task { [weak self] in
            guard let self else { return }
            defer {
                if self.graphQueuedContinuation == generation { self.graphQueuedContinuation = nil }
            }
            guard generation == self.graphContinuationGeneration,
                  self.isShown, self.isLive,
                  (self.graph?.graph.readingFiles ?? 0) > 0, self.graphError == nil else { return }
            await self.loadGraph()
        }
    }

    var graphPickKey: String {
        "\(graphDays)|\(graphMetric)|\((graphProviders ?? []).joined(separator: ","))"
    }

    /// Fetch the chart for the current picks. Slow on a cold transcript
    /// cache (~30s) — the view shows its scanning state meanwhile. A call
    /// while one is out returns at once: the running load asks again
    /// with the newest picks when its reply lands, so any number of
    /// picker clicks during a scan cost one more scan, not one each.
    func loadGraph() async {
        invalidateGraphContinuation()
        graphRequestKey = graphPickKey
        graphLoading = true
        guard !graphInFlight else {
            graphFollowUp = true
            return
        }
        graphInFlight = true
        defer {
            graphRead = nil
            graphInFlight = false
            graphLoading = false
        }
        repeat {
            graphFollowUp = false
            let days = graphDays, metric = graphMetric, providers = graphProviders
            let key = graphPickKey
            let continuationGeneration = graphContinuationGeneration
            graphRequestKey = key
            let read = Task {
                let document = try await fetchGraph(days, metric, providers)
                return try await UsageGraphView.Presentation.prepare(document)
            }
            graphRead = read
            let outcome: Result<UsageGraphView.Presentation, Error>
            do {
                outcome = .success(try await withTaskCancellationHandler {
                    try await read.value
                } onCancel: {
                    read.cancel()
                })
            } catch {
                outcome = .failure(error)
            }
            if Task.isCancelled { return }
            // Picks that moved and came back leave this reply current.
            if graphFollowUp, graphPickKey == key, !read.isCancelled { graphFollowUp = false }
            if graphFollowUp { continue }
            guard !read.isCancelled else { return }
            switch outcome {
            case .success(let presentation):
                let document = presentation.source
                graphHistoryDisabled = false
                usagePresentation = presentation
                graphLoadedAt = document.graph.readingFiles > 0 || document.graph.previous ? nil : graphClock()
                if document.graph.readingFiles > 0,
                   continuationGeneration == graphContinuationGeneration, isShown {
                    graphNextScanAt = graphClock().addingTimeInterval(Self.graphScanRetryInterval)
                }
                graphError = document.graph.previous ? UsageSourceReading.previousChartLine : nil
                refreshGraphProviderOptions()
            case .failure(let error):
                if error is CancellationError { return }
                if (error as? CoreReplyError)?.isTokenHistoryDisabled == true {
                    graphHistoryDisabled = true
                    graph = nil
                }
                graphNextScanAt = nil
                graphError = UsageSourceReading.graphFailureLine(error)
            }
        } while graphFollowUp
    }

    /// The provider picker's option set — the daemon's registry, so an
    /// unchecked-but-chartable provider is still offered.
    func loadGraphProvidersIfNeeded() async {
        guard !graphProvidersLoaded else { return }
        do {
            graphRegistryProviderIDs = try await fetchGraphProviderIDs()
            refreshGraphProviderOptions()
            graphProvidersLoaded = true
        } catch {
            // The picker falls back to the ids the graph itself names.
            // Keep the stale options on failure — wiping them on a
            // transient error discards ids (t3code) no registry lists.
            graphProvidersLoaded = false
        }
    }

    private func refreshGraphProviderOptions() {
        let currentSources = graph.map { $0.graph.providers + $0.graph.series.map(\.providerId) } ?? []
        var seen = Set<String>()
        graphProviderOptions = (graphRegistryProviderIDs + currentSources)
            .filter { $0 != "t3code" && seen.insert($0).inserted }
    }

    /// The provider set the checkmarks show: the explicit pick, else
    /// the resolved set the last reply charted, else every option.
    var graphCheckedProviders: Set<String> {
        if let graphProviders { return Set(graphProviders) }
        if let graph, !graph.graph.providers.isEmpty { return Set(graph.graph.providers) }
        return Set(graphProviderOptions)
    }

    /// Toggling the first time pins the effective set explicitly — the
    /// stored default stays untouched daemon-side.
    func toggleGraphProvider(_ id: String) {
        var checked = graphCheckedProviders
        if checked.contains(id) {
            // An empty set is not a request the daemon will honour —
            // keep the last provider checked rather than chart nothing.
            guard checked.count > 1 else { return }
            checked.remove(id)
        } else {
            checked.insert(id)
        }
        // Registry order so the picker's chips and the request agree.
        let ordered = graphProviderOptions.filter { checked.contains($0) }
            + checked.subtracting(graphProviderOptions).sorted()
        graphProviders = ordered
        Task { await loadGraph() }
    }
}
