import Foundation

/// "Why is the light doing that": one line built from `lights.surfaces.*.why`
/// and `why_detail`, with the session that explains it, plus the detail
/// lines the hover popover shows (each surface's program and the settings
/// that shape brightness). Pure and testable; the panel and the Screen Bar
/// tooltip both read it.
public struct LightExplanation: Hashable, Sendable {
    public struct Detail: Hashable, Sendable, Identifiable {
        public var label: String
        public var value: String
        public var id: String { label }

        public init(label: String, value: String) {
            self.label = label
            self.value = value
        }
    }

    /// The daemon's `why`, normalised (`completed_unseen` → `completed`).
    public var why: String
    /// The documented case the `why` maps to; `.unknown` for anything else.
    public var kind: LightWhy
    /// "Amber pulse", "Breathing orange", "Dim ember".
    public var motion: String
    /// "Codex sidepulse-core is waiting on you (permission, 45 s)".
    public var reason: String
    /// The session the light is about, when there is one.
    public var session: String?
    public var details: [Detail]

    public init(why: String, kind: LightWhy = .unknown, motion: String, reason: String, session: String? = nil, details: [Detail] = []) {
        self.why = why
        self.kind = kind
        self.motion = motion
        self.reason = reason
        self.session = session
        self.details = details
    }

    /// "Amber pulse: Codex sidepulse-core is waiting on you (permission, 45 s)".
    public var headline: String { "\(motion): \(reason)" }
}

/// The documented `why` vocabulary (`docs/CORE-PROTOCOL.md`, lights).
public enum LightWhy: String, CaseIterable, Sendable {
    case idle, working, waiting, completed, failed, capacity, quiet
    case sleepDim = "sleep_dim"
    case idleDim = "idle_dim"
    case battery, calendar, reminder, escalation, preview, studio, unknown

    public var displayName: String {
        switch self {
        case .idle: "Idle"
        case .working: "Working"
        case .waiting: "Waiting on you"
        case .completed: "Completed"
        case .failed: "Failed"
        case .capacity: "Usage limit"
        case .quiet: "Quiet"
        case .sleepDim: "Display asleep"
        case .idleDim: "Dimmed while idle"
        case .battery: "On battery"
        case .calendar: "Calendar"
        case .reminder: "Reminder"
        case .escalation: "Escalation"
        case .preview: "Preview"
        case .studio: "Studio"
        case .unknown: "Light status"
        }
    }

    /// The documented word, or the older spellings the daemon and the
    /// Python attention model used for the same thing; nil for anything else.
    public static func parse(_ raw: String?) -> LightWhy? {
        guard let raw else { return nil }
        let key = LightExplainer.normalise(raw)
        if let exact = LightWhy(rawValue: key) { return exact }
        switch key {
        case "needs_you", "ask", "permission", "waiting_for_input", "input_required": return .waiting
        case "completed_unseen", "done", "completed_recently", "ready": return .completed
        case "error", "failure": return .failed
        case "quota", "quota_crossed", "quota_ember", "quota_warning", "limited": return .capacity
        case "dnd", "dim", "dark", "schedule", "focus", "pause", "quiet_hours": return .quiet
        case "sleep", "display_sleep", "asleep": return .sleepDim
        case "low_battery", "on_battery": return .battery
        case "meeting", "event": return .calendar
        case "effect", "effect_studio": return .studio
        default:
            if key.hasPrefix("escalation") { return .escalation }
            return nil
        }
    }
}

public enum LightExplainer {
    /// Everything a reason line may mention.
    public struct Context: Sendable {
        public var state: CoreState?
        public var settings: SettingsDocument?
        public var surface: CoreLightSurface?
        public var now: Date

        public init(state: CoreState? = nil, settings: SettingsDocument? = nil, surface: CoreLightSurface? = nil, now: Date = Date()) {
            self.state = state
            self.settings = settings
            self.surface = surface
            self.now = now
        }

        var detail: CoreWhyDetail? { surface?.whyDetail }
    }

    // MARK: Entry point

    /// Nil when there are no lights to explain.
    public static func explain(lights: CoreLights?, state: CoreState?, settings: SettingsDocument?, now: Date = Date()) -> LightExplanation? {
        guard let lights, !lights.surfaces.isEmpty else { return nil }
        let surface = lights.screenBar ?? lights.hardware ?? lights.surfaces.values.first
        let rawWhy = surface?.why ?? lights.hardware?.why ?? lights.surfaces.values.compactMap(\.why).first ?? "unknown"
        let why = normalise(rawWhy)
        let kind = LightWhy.parse(rawWhy) ?? .unknown
        let context = Context(state: state, settings: settings, surface: surface, now: now)
        let (motion, reason, session) = line(kind: kind, reasonReported: !why.isEmpty && why != "unknown", context: context)
        return LightExplanation(why: why, kind: kind, motion: motion, reason: reason, session: session,
                                details: details(lights: lights, context: context, kind: kind))
    }

    public static func normalise(_ why: String) -> String {
        why.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            .replacingOccurrences(of: "-", with: "_").replacingOccurrences(of: " ", with: "_")
    }

    // MARK: The sentence

    /// Motion word, reason and the session for one `why`.
    static func line(kind: LightWhy, reasonReported: Bool, context: Context) -> (String, String, String?) {
        let derived = derivedMotion(surface: context.surface, kind: kind)
        let subject = context.subject(for: kind)
        switch kind {
        case .working:
            let working = context.workingSessions
            let who = subject ?? working.first.map(context.who)
            guard let who else { return (derived, "An agent is working", nil) }
            let others = working.filter { $0.id != (context.detail?.session ?? working.first?.id) }.count
            let more = others > 0 ? " and \(others) more" : ""
            return (derived, "\(who.name) is working\(more)", who.id)
        case .waiting:
            guard let who = subject ?? context.openAsk.map({ context.who($0.0) }) else { return ("Amber pulse", "An agent is waiting on you", nil) }
            var qualifiers: [String] = []
            let ask = context.openAsk?.1 ?? context.state?.session(withID: who.id ?? "")?.ask
            if let kind = ask?.kind, !kind.isEmpty { qualifiers.append(AskKindWords.title(kind).lowercased()) }
            let waited = ask?.openedAt.map { context.now.timeIntervalSince1970 - $0 } ?? context.detail?.secondsInState
            if let waited, let elapsed = elapsed(seconds: waited) { qualifiers.append(elapsed) }
            let suffix = qualifiers.isEmpty ? "" : " (\(qualifiers.joined(separator: ", ")))"
            return ("Amber pulse", "\(who.name) is waiting on you\(suffix)", who.id)
        case .completed:
            guard let who = subject ?? context.completedSession.map(context.who) else { return ("Green sweep", "An agent finished", nil) }
            let ago = context.agoText(for: who.id, fallback: context.detail?.secondsInState)
            return ("Green sweep", "\(who.name) finished\(ago.map { " \($0)" } ?? "")", who.id)
        case .failed:
            guard let who = subject ?? context.failedSession.map(context.who) else { return ("Red flash", "An agent failed", nil) }
            let ago = context.agoText(for: who.id, fallback: context.detail?.secondsInState)
            return ("Red flash", "\(who.name) failed\(ago.map { " \($0)" } ?? "")", who.id)
        case .idle:
            let count = context.state?.mainSessions.count ?? 0
            let reason = count == 0 ? "Nothing is running" : (count == 1 ? "1 session, nothing to do" : "\(count) sessions, nothing to do")
            let colour = context.surface?.staticFallback.flatMap(dominantColourName)
            return (colour == nil || colour == "dim" ? "Idle breath" : derived, reason, nil)
        case .capacity:
            return ("Amber ember", capacityReason(context), nil)
        case .quiet:
            return ("Dim ember", quietReason(context), nil)
        case .sleepDim:
            return ("Dimmed", "Display asleep, keeping a faint glow", nil)
        case .idleDim:
            let after = context.settings?.double("idle_dim_after_minutes").flatMap { Int(clampingFinite: $0) } ?? 10
            let fraction = context.detail?.brightnessFactor ?? context.settings?.double("idle_dim_fraction") ?? 0.3
            return ("Dimmed", "Idle for \(UsageTime.duration(Double(after) * 60)), dimmed to \(percent(fraction))", nil)
        case .battery:
            let dimmed = context.detail?.brightnessFactor.map { ", dimmed to \(percent($0))" } ?? ""
            return ("Dimmed", "On battery\(dimmed)", nil)
        case .calendar:
            let dimmed = context.detail?.brightnessFactor.map { $0 < 0.999 ? ", dimmed to \(percent($0))" : "" } ?? ""
            return (derived, "In a calendar event\(dimmed)", nil)
        case .reminder:
            return (derived, "A reminder is due", nil)
        case .escalation:
            let stage = context.state?.escalation?.stageNumber ?? 0
            let since = context.state?.escalation?.since ?? context.openAsk?.1.openedAt
            let waited = since.map { context.now.timeIntervalSince1970 - $0 } ?? context.detail?.secondsInState
            let who = subject ?? context.openAsk.map { context.who($0.0) }
            let name = who?.name ?? "An ask"
            let waitedText = waited.flatMap { elapsed(seconds: $0) }.map { " \($0)" } ?? ""
            let stageText = stage > 0 ? " · escalation stage \(stage)" : " · escalating"
            return ("Bright amber pulse", "\(name) has waited\(waitedText)\(stageText)", who?.id)
        case .preview:
            return ("Preview", "Previewing a program", nil)
        case .studio:
            return ("Preview", "Studio is previewing", nil)
        case .unknown:
            // Today's daemon may send a word the table has no line for: say
            // what the light looks like and who is on top, never a UUID.
            let who = subject ?? context.topSession.map(context.who)
            if let who {
                return (derived, "\(who.name) \(context.activityWord(for: who.id))", who.id)
            }
            return (derived, reasonReported ? "Light status unavailable" : "No reason given", nil)
        }
    }

    /// The capacity light's reason, naming the window the daemon used: a
    /// window that is bindable, measured, and not past its reset
    /// (docs/CORE-PROTOCOL.md, the `constrained` bullet). Each provider's own
    /// pick is the daemon's `constrained` window while it still stands; the
    /// same rule run here stands in where the daemon named none, or named
    /// one whose reset has since passed on the app's clock. Across providers
    /// the fullest wins, as the runway light has it. A window whose reset has
    /// passed describes a window that no longer exists, so it is never the
    /// reason however full it last read, and when every measured window has
    /// lapsed the line says so instead of naming one. A window nobody
    /// measured has nothing to put in the sentence and is never read as an
    /// empty one.
    static func capacityReason(_ context: Context) -> String {
        let now = context.now.timeIntervalSince1970
        let providers = context.state?.usage?.providers ?? []
        var top: CapacityWindow?
        for provider in providers {
            guard let candidate = provider.capacityWindow(at: now) else { continue }
            if top.map({ candidate.outranks($0) }) ?? true { top = candidate }
        }
        if let top {
            let name = SessionLabel.providerName(top.provider.id)
            return "\(name) \(top.window.shortName) window at \(UsageWindowLabel.wholeUsed(top.pct))%"
        }
        let measured = providers.contains { provider in
            provider.windows.contains { window in window.bindable && window.usedPct != nil }
        }
        return measured ? "Every usage window has reset since its last reading" : "A usage window is nearly spent"
    }

    static func quietReason(_ context: Context) -> String {
        let focus = context.state?.focus
        let mode = focus?.mode ?? "quiet"
        let source = focus?.source ?? ""
        let word: String
        switch source {
        case "schedule": word = "quiet hours"
        case "manual", "override": word = "quiet (\(mode))"
        case "focus": word = "Focus is on"
        default: word = mode == "dnd" ? "Do Not Disturb" : "quiet mode (\(mode))"
        }
        let capitalised = word.prefix(1).uppercased() + word.dropFirst()
        if let until = focus?.until, until > context.now.timeIntervalSince1970 {
            return "\(capitalised) until \(clock(until))"
        }
        return capitalised
    }

    // MARK: Motion words

    /// "Breathing orange" / "Orange sweep" / "Steady green" from the
    /// surface's motion word (`static`, `finite`, `continuous`, or the
    /// older `breathe` / `chase` / `beat` / `sweep`) and its fallback colour.
    static func derivedMotion(surface: CoreLightSurface?, kind: LightWhy) -> String {
        let colour = surface?.staticFallback.flatMap(dominantColourName)
        let cap = colour.map { $0.prefix(1).uppercased() + $0.dropFirst() }
        if colour == "off" { return "Off" }
        switch surface?.motion?.lowercased() {
        case "breathe", "breathing", "continuous", "loop":
            return colour.map { "Breathing \($0)" } ?? "Breathing"
        case "chase", "relay", "roll":
            return cap.map { "\($0) relay" } ?? "Relay"
        case "beat", "pulse", "blink":
            return cap.map { "\($0) pulse" } ?? "Pulse"
        case "sweep", "finite":
            return cap.map { "\($0) sweep" } ?? "Sweep"
        case "static", "steady", "solid", "hold":
            return colour.map { "Steady \($0)" } ?? "Steady light"
        case "off":
            return "Off"
        case nil, "":
            if kind == .working { return colour.map { "Breathing \($0)" } ?? "Breathing" }
            return cap.map { "\($0) light" } ?? "Light"
        default:
            return cap.map { "\($0) light" } ?? "Light"
        }
    }

    /// The brightest colour named in a fallback: a bare `#RRGGBB`, or the
    /// brightest hex code in a whole static program (`0:#0B0604; 3:#8D4D39; …`).
    public static func dominantColourName(_ fallback: String) -> String? {
        let trimmed = fallback.trimmingCharacters(in: .whitespacesAndNewlines)
        if let single = colourName(trimmed) { return single }
        var best: (value: UInt32, brightness: Int)?
        var index = trimmed.startIndex
        while let hash = trimmed[index...].firstIndex(of: "#") {
            let start = trimmed.index(after: hash)
            let end = trimmed.index(start, offsetBy: 6, limitedBy: trimmed.endIndex) ?? trimmed.endIndex
            if let value = UInt32(trimmed[start..<end], radix: 16), trimmed.distance(from: start, to: end) == 6 {
                let r = Int((value >> 16) & 0xFF), g = Int((value >> 8) & 0xFF), b = Int(value & 0xFF)
                let brightness = max(r, g, b)
                if best == nil || brightness > best!.brightness { best = (value, brightness) }
            }
            index = end
        }
        guard let best else { return nil }
        return colourName(String(format: "#%06X", best.value))
    }

    /// A plain-English colour for a `#RRGGBB` (the eight words a person
    /// would use looking at the strip).
    public static func colourName(_ hex: String) -> String? {
        var text = hex.trimmingCharacters(in: .whitespaces)
        if text.hasPrefix("#") { text.removeFirst() }
        guard text.count == 6, let value = UInt32(text, radix: 16) else {
            return text.lowercased() == "off" ? "off" : nil
        }
        let r = Double((value >> 16) & 0xFF) / 255, g = Double((value >> 8) & 0xFF) / 255, b = Double(value & 0xFF) / 255
        let maxC = max(r, g, b), minC = min(r, g, b)
        let delta = maxC - minC
        if maxC < 0.08 { return "dim" }
        if delta < 0.10 { return maxC > 0.7 ? "white" : "grey" }
        var hue: Double
        if maxC == r { hue = (g - b) / delta }
        else if maxC == g { hue = 2 + (b - r) / delta }
        else { hue = 4 + (r - g) / delta }
        hue *= 60
        if hue < 0 { hue += 360 }
        // A fully saturated red-orange (#FF3A00) reads red; the same hue at
        // lower saturation (terracotta, #D97757) reads orange.
        let redEnd: Double = delta / maxC > 0.85 ? 15 : 10
        switch hue {
        case ..<redEnd, 345...: return "red"
        case redEnd..<40: return "orange"
        case 40..<65: return "amber"
        case 65..<160: return "green"
        case 160..<200: return "cyan"
        case 200..<260: return "blue"
        case 260..<300: return "purple"
        default: return "pink"
        }
    }

    // MARK: Details

    static func details(lights: CoreLights, context: Context, kind: LightWhy) -> [LightExplanation.Detail] {
        var result: [LightExplanation.Detail] = []
        for (key, label) in [("hardware", "Hardware"), ("screen_bar", SurfaceWords.screenBar), ("dot", "Dot")] {
            guard let surface = lights.surfaces[key] else { continue }
            var parts: [String] = []
            if let leds = surface.ledCount { parts.append("\(leds) LEDs") }
            if let motion = surface.motion, !motion.isEmpty { parts.append(motion) }
            if let colour = surface.staticFallback.flatMap(dominantColourName) { parts.append(colour) }
            if let brightness = surface.brightness, let value = Int(clampingFinite: (brightness * 100).rounded()) {
                parts.append("\(value)% bright")
            }
            if let anchor = surface.anchor, elapsed(seconds: context.now.timeIntervalSince1970 - anchor) != nil { parts.append("started \(UsageTime.ago(context.now.timeIntervalSince1970 - anchor))") }
            if parts.isEmpty { parts.append(surface.program.isEmpty ? "no program" : "\(surface.program.split(separator: "\n").count) lines") }
            result.append(.init(label: label, value: parts.joined(separator: " · ")))
            // The Dot's role decides its program and its `why`, so the
            // popover says which one is driving it — or that nothing is
            // (`role` absent means the Dot renders its own display).
            if key == "dot" {
                let role = surface.role.map(DotRole.parse)
                result.append(.init(label: "Dot role", value: role.map(\.label) ?? "On its own · its own display"))
            }
        }
        // Two different mechanisms share the word "linked": the Screen
        // Bar mirroring the strip (`lights.linked`, the
        // `link_screen_bar_to_hardware` setting — claimed only when both
        // surfaces are actually in the frame) and the Pro + Dot pair
        // written as one unit (`dot_link.state == "linked"`).
        if lights.linked == true, lights.screenBar != nil, lights.hardware != nil {
            result.append(.init(label: "Screen Bar link", value: "plays the strip's program"))
        }
        if lights.dotLink?.state == "linked" {
            result.append(.init(label: "Pro + Dot link", value: "written as one unit"))
        }
        if let detail = context.detail {
            if let seconds = context.secondsInState(kind: kind), let text = elapsed(seconds: seconds) {
                result.append(.init(label: "In this state", value: text))
            }
            if !detail.dimming.isEmpty {
                let factor = detail.brightnessFactor.map { " · \(percent($0))" } ?? ""
                result.append(.init(label: "Dimming", value: detail.dimming.map { dimmingWord($0, lights: lights) }.joined(separator: ", ") + factor))
            }
        }
        if let settings = context.settings {
            let global = settings.double("global_brightness_scale") ?? 1
            if let value = Int(clampingFinite: (global * 100).rounded()) {
                result.append(.init(label: "Maximum brightness", value: "\(value)%"))
            }
            if settings.bool("idle_dim_enabled") == true {
                let after = settings.double("idle_dim_after_minutes") ?? 10
                let fraction = (settings.double("idle_dim_fraction") ?? 0.3) * 100
                if let whole = Int(clampingFinite: after), let percent = Int(clampingFinite: fraction.rounded()) {
                    result.append(.init(label: "Idle dim", value: "to \(percent)% after \(UsageTime.settingMinutes(Double(whole)))"))
                }
            } else {
                result.append(.init(label: "Idle dim", value: "off"))
            }
            if AutoDimSettings.isProvided(in: settings) {
                let autoDim = AutoDimSettings(document: settings)
                var value = autoDim.summary
                if autoDim.mode != .off, let line = AutoDimReadout.line(lights.autoDim, settings: autoDim) { value += " · \(line)" }
                result.append(.init(label: "Auto-dim", value: value))
            }
            if settings.bool("dnd_schedule_enabled") == true {
                let start = settings.double("dnd_schedule_start_minutes") ?? 1320
                let end = settings.double("dnd_schedule_end_minutes") ?? 420
                let mode = settings.string("dnd_schedule_mode") ?? "dark"
                result.append(.init(label: "Quiet hours", value: "\(mode) \(minutes(start))–\(minutes(end))"))
            } else {
                result.append(.init(label: "Quiet hours", value: "off"))
            }
        }
        if let focus = context.state?.focus, let mode = focus.mode, mode != "normal" {
            var value = mode
            if let source = focus.source { value += " (\(source))" }
            if let until = focus.until, until > context.now.timeIntervalSince1970 { value += " until \(clock(until))" }
            result.append(.init(label: "Focus", value: value))
        }
        return result
    }

    /// The `why_detail.dimming` words as the popover shows them: `idle_dim`
    /// → "idle dim", `quiet` → "quiet", `sleep` → "sleep", `auto_dim` →
    /// "Auto-dim (schedule)" from `lights.auto_dim`.
    static func dimmingWord(_ word: String, lights: CoreLights) -> String {
        switch word {
        case "auto_dim", "night_dim": return AutoDimReadout.dimmingWord(lights.autoDim)
        case "idle_dim": return "idle dim"
        case "quiet": return "quiet"
        case "sleep": return "sleep"
        case "battery": return "battery"
        default: return "dimmed"
        }
    }

    // MARK: Formatting

    /// No light state has held for more than a year, so anything past that
    /// is not a duration. The daemon has been seen sending an epoch in
    /// `why_detail.seconds_in_state` (1.79e9 on 2026-09-10, which would
    /// have read "20704 d"); saying nothing beats saying that.
    static let longestPlausibleState: Double = 400 * 24 * 60 * 60

    static func elapsed(seconds: Double) -> String? {
        guard seconds.isFinite, seconds >= 0, seconds < longestPlausibleState else { return nil }
        return UsageTime.duration(seconds)
    }

    static func ago(_ epoch: Double?, now: Date) -> String? {
        guard let epoch, elapsed(seconds: now.timeIntervalSince1970 - epoch) != nil else { return nil }
        return UsageTime.ago(now.timeIntervalSince1970 - epoch)
    }

    static func percent(_ fraction: Double) -> String {
        UsageNumber.percent(fraction * 100)
    }

    /// The time of day in the reader's own 12- or 24-hour clock.
    static func clock(_ epoch: Double, locale: Locale = .autoupdatingCurrent) -> String {
        UsageTime.clock(epoch, locale: locale)
    }

    static func minutes(_ total: Double) -> String {
        UsageTime.clock(minutes: Int(saturating: total))
    }

    static func providerName(_ id: String) -> String { SessionLabel.providerName(id) }
}

extension LightExplainer.Context {
    /// "Claude jr-bar-67" and the session id it names.
    struct Subject {
        var name: String
        var id: String?
    }

    var mains: [CoreSession] { state?.mainSessions ?? [] }

    /// How long the light has been in this state, counted on the app's
    /// clock. The daemon's `seconds_in_state` is as of the frame's build,
    /// and a frame that differs only in it is never sent, so a light that
    /// holds steady would keep printing an old number. The moments it was
    /// counted from are in the state document, which does refresh: the
    /// ask's opening for a waiting or escalating light, else the session's
    /// `since`, the way the daemon picks them. With no session to count
    /// from, or a moment that makes no sensible duration, the daemon's own
    /// number stands.
    func secondsInState(kind: LightWhy) -> Double? {
        let frozen = detail?.secondsInState
        guard let id = detail?.session, let session = state?.session(withID: id),
              let anchor = stateAnchor(of: session, kind: kind) else { return frozen }
        let aged = now.timeIntervalSince1970 - anchor
        return LightExplainer.elapsed(seconds: aged) == nil ? frozen : aged
    }

    /// The moment the session's state began: its ask's opening while a
    /// light waits on it, else the session's own `since`.
    private func stateAnchor(of session: CoreSession, kind: LightWhy) -> Double? {
        guard kind == .waiting || kind == .escalation else { return session.since }
        let pinned = state?.asks.filter { $0.session == session.id }.compactMap(\.openedAt).min()
        return session.ask?.openedAt ?? pinned ?? session.since
    }

    func who(_ session: CoreSession) -> Subject {
        Subject(name: session.displayLabel.hasPrefix(session.providerName + " ") ? session.displayLabel
                : "\(session.providerName) \(session.displayLabel)", id: session.id)
    }

    /// The subject `why_detail` names, when the daemon sent one: its
    /// session (looked up for the full record), else its label and provider.
    func subject(for kind: LightWhy) -> Subject? {
        guard let detail else { return nil }
        if let id = detail.session, let session = state?.session(withID: id) { return who(session) }
        let provider = detail.provider ?? state?.session(withID: detail.session ?? "")?.provider ?? ""
        let hasName = (detail.label?.isEmpty == false) || (detail.session?.isEmpty == false)
        guard hasName else { return nil }
        let label = SessionLabel.display(label: detail.label, shortId: nil, id: detail.session ?? "", provider: provider)
        let prefix = SessionLabel.providerName(provider) + " "
        let name = provider.isEmpty || label.hasPrefix(prefix) ? label : prefix + label
        return Subject(name: name, id: detail.session)
    }

    /// The live sessions the light's "working" why can be about. Reduced
    /// through `SessionActivity` so the explainer and the panel read a
    /// mode the same way — a `long_task_progress` row is work here too,
    /// not a silent gap the reason line can't name.
    var workingSessions: [CoreSession] {
        mains.filter { ($0.lifecycle ?? "active") == "active" && SessionActivity.reduce($0) == .working }
            .sorted { TimestampOrder.newest($0.since, $1.since) }
    }

    /// The oldest open ask with its session (asks pinned in `state.asks`
    /// first, then embedded ones).
    var openAsk: (CoreSession, CoreAsk)? {
        var candidates: [(CoreSession, CoreAsk)] = []
        for ask in state?.asks ?? [] {
            if let id = ask.session, let session = state?.session(withID: id) { candidates.append((session, ask)) }
        }
        for session in mains where session.ask != nil && !candidates.contains(where: { $0.0.id == session.id }) {
            candidates.append((session, session.ask!))
        }
        return candidates.min { ($0.1.openedAt ?? 0) < ($1.1.openedAt ?? 0) }
    }

    var completedSession: CoreSession? {
        mains.filter { ["completed", "done"].contains(($0.lifecycle ?? "").lowercased()) || ($0.mode ?? "") == "completed" }
            .max { ($0.updatedAt ?? $0.since ?? 0) < ($1.updatedAt ?? $1.since ?? 0) }
    }

    var failedSession: CoreSession? {
        mains.filter { ($0.lifecycle ?? "").lowercased() == "failed" || ["failed", "error"].contains(($0.mode ?? "").lowercased()) }
            .max { ($0.updatedAt ?? $0.since ?? 0) < ($1.updatedAt ?? $1.since ?? 0) }
    }

    /// The session the panel lists first: an ask, then waiting, failed,
    /// working, done, idle; ties by the most recent change.
    /// An ask embedded in the session or pinned in `state.asks`.
    func hasAsk(_ session: CoreSession) -> Bool {
        session.ask != nil || (state?.asks ?? []).contains { $0.session == session.id }
    }

    var topSession: CoreSession? {
        // The panel's own precedence: `SessionActivity.reduce` reads the
        // mode/lifecycle pairs, `sortRank` orders them, and a pinned ask
        // (which reduce cannot see on the session) still leads.
        func rank(_ session: CoreSession) -> Int {
            if hasAsk(session) { return 0 }
            return SessionActivity.reduce(session).sortRank
        }
        return mains.min { a, b in
            let ra = rank(a), rb = rank(b)
            if ra != rb { return ra < rb }
            return (a.since ?? 0) > (b.since ?? 0)
        }
    }

    /// "is working" / "is waiting on you" / "finished" / "failed" / "is idle" for a session id.
    func activityWord(for id: String?) -> String {
        guard let id, let session = state?.session(withID: id) else { return "is on top" }
        if hasAsk(session) { return "is waiting on you" }
        switch SessionActivity.reduce(session) {
        case .waiting: return "is waiting on you"
        case .failed: return "failed"
        case .done: return "finished"
        case .working: return "is working"
        case .ended: return "went away without finishing"
        case .idle: return "is idle"
        }
    }

    /// "12 s ago" from the session's last change, else from `seconds_in_state`.
    func agoText(for id: String?, fallback seconds: Double?) -> String? {
        if let id, let session = state?.session(withID: id), let text = LightExplainer.ago(session.updatedAt ?? session.since, now: now) { return text }
        if let seconds, LightExplainer.elapsed(seconds: seconds) != nil { return UsageTime.ago(seconds) }
        return nil
    }
}

/// A provider's window as the capacity light names it.
struct CapacityWindow {
    var provider: CoreProviderUsage
    var window: CoreUsageWindow
    var pct: Double

    /// Whether this window leaves less headroom than `other`, with the
    /// runway light's tie-break: the provider that sorts first, then its
    /// account, then the window.
    func outranks(_ other: CapacityWindow) -> Bool {
        if pct != other.pct { return pct > other.pct }
        if provider.id != other.provider.id { return provider.id < other.provider.id }
        let mine = provider.instance ?? "default", theirs = other.provider.instance ?? "default"
        if mine != theirs { return mine < theirs }
        return window.id < other.window.id
    }
}

extension CoreProviderUsage {
    /// The window worth naming for this provider at `now` (epoch seconds):
    /// the daemon's `constrained` pick while it is still a bindable,
    /// measured window that has not reset, else the fullest such window.
    /// nil when the provider has none.
    func capacityWindow(at now: Double) -> CapacityWindow? {
        let standing = windows.filter { window in
            guard window.bindable, window.usedPct != nil else { return false }
            return window.resetsAt.map { $0 > now } ?? true
        }
        if let pick = constrained,
           let named = windows.first(where: { $0.id == pick.id }) ?? windows.first(where: { $0.name == pick.name }),
           standing.contains(named), let pct = named.usedPct {
            return CapacityWindow(provider: self, window: named, pct: pct)
        }
        let fullest = standing.max { ($0.usedPct ?? 0) < ($1.usedPct ?? 0) }
        guard let fullest, let pct = fullest.usedPct else { return nil }
        return CapacityWindow(provider: self, window: fullest, pct: pct)
    }
}

extension CoreSession {
    /// The label the panel shows: no provider prefix, no UUID (see `SessionLabel`).
    public var displayLabel: String {
        SessionLabel.display(label: label, shortId: shortId, id: id, provider: provider, cwd: cwd, project: project)
    }

    public var providerName: String { SessionLabel.providerName(provider) }

    /// A worker or sub-agent rather than a main session.
    public var isSubagent: Bool { kind != "main" || parent != nil }
}

extension CoreSession {
    public var projectName: String? { project ?? AgentProject.name(of: cwd) }
}
