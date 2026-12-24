import Foundation

/// What the Mac should do about one daemon event: the sound, a
/// notification, a HUD toast, and the escalation side effects. The daemon
/// decides *whether* something happened; this table decides how it lands
/// given the settings document and the focus mode. Pure, so it is tested
/// without AppKit.
public struct EventDelivery: Equatable, Sendable {
    public struct Notification: Equatable, Sendable {
        public enum Category: String, Sendable {
            /// A plain banner; clicking it opens the session.
            case plain
            /// Carries Approve / Deny actions that answer the ask.
            case ask
        }

        public var identifier: String
        public var title: String
        public var body: String
        public var category: Category
        public var session: String?

        public init(identifier: String, title: String, body: String, category: Category = .plain, session: String? = nil) {
            self.identifier = identifier
            self.title = title
            self.body = body
            self.category = category
            self.session = session
        }
    }

    public enum Chime: Equatable, Sendable {
        case unchanged
        /// Start the repeating stage-3 chime (every `interval` seconds).
        case start
        case stop
    }

    /// A system sound name (`Glass`, `Funk`, `Basso`, ...), nil for silence.
    public var sound: String?
    /// How many times `sound` plays back to back (`alert_burst` for asks).
    public var soundRepeats: Int = 1
    public var notification: Notification?
    /// A short HUD line near the notch.
    public var toast: String?
    /// The identifier of a delivered notification to withdraw (an ask that resolved).
    public var withdrawNotification: String?
    /// nil leaves the status item alone; true / false start or stop the amber pulse.
    public var statusPulse: Bool?
    public var chime: Chime = .unchanged
    /// The `takeover` tier's own stage-3 act, over the chime: the notch
    /// island grows into the ask card and holds it until the person
    /// answers, opens or swipes it away. false is "no takeover now" — a
    /// card already up stands down to its capsule, it is not dismissed.
    public var takeover: Bool

    public init(sound: String? = nil, soundRepeats: Int = 1, notification: Notification? = nil, toast: String? = nil,
                withdrawNotification: String? = nil, statusPulse: Bool? = nil, chime: Chime = .unchanged,
                takeover: Bool = false) {
        self.sound = sound
        self.soundRepeats = soundRepeats
        self.notification = notification
        self.toast = toast
        self.withdrawNotification = withdrawNotification
        self.statusPulse = statusPulse
        self.chime = chime
        self.takeover = takeover
    }

    public static let nothing = EventDelivery()

    public var isSilent: Bool { sound == nil && notification == nil && toast == nil && statusPulse == nil && chime == .unchanged && withdrawNotification == nil && !takeover }
}

public enum EventPolicy {
    /// Seconds between stage-3 chimes.
    public static let chimeInterval: TimeInterval = 30
    /// `clear_completed` may be undone for this long.
    public static let undoWindow: TimeInterval = 300

    public static let completionSound = "Glass"
    public static let askSound = "Funk"
    public static let failureSound = "Basso"
    public static let quotaSound = "Pop"
    public static let chimeSound = "Hero"

    /// The system sounds we will play by name; anything else falls back to
    /// the kind's own default so a typo in the daemon never silences an ask.
    public static let knownSounds: Set<String> = ["basso", "blow", "bottle", "frog", "funk", "glass", "hero", "morse", "ping", "pop", "purr", "sosumi", "submarine", "tink"]

    /// Quiet modes the app holds sounds for by their word: what a daemon
    /// that sends no effect axes still says, and the modes the app has
    /// always kept silent (dim, pause) although the daemon's axes leave
    /// their sounds allowed.
    static let soundHoldingModes: Set<String> = ["mute", "dim", "dark", "pause"]
    /// The modes whose banners are held by their word, when the daemon
    /// sends no `banner_allowed`.
    static let bannerHoldingModes: Set<String> = ["mute", "dark"]

    /// Whether the focus holds every sound right now: the daemon's
    /// `audible_allowed` says so (a call's quiet takes only the sounds and
    /// leaves the mode at `off`), or the mode is one the app keeps silent.
    public static func soundsHeld(by focus: CoreFocus?) -> Bool {
        guard let focus else { return false }
        if focus.audibleAllowed == false { return true }
        return soundHoldingModes.contains((focus.mode ?? "").lowercased())
    }

    /// Whether the focus holds banners: the daemon's `banner_allowed` when
    /// it sends one, else the mode word. The axis leads because the mode is
    /// only the first contribution's (a schedule's Dim under a Mute Focus
    /// reads "dim" with banners off).
    public static func bannersHeld(by focus: CoreFocus?) -> Bool {
        guard let focus else { return false }
        if let allowed = focus.bannerAllowed { return !allowed }
        return bannerHoldingModes.contains((focus.mode ?? "").lowercased())
    }

    /// `delivery` with quiet's hold applied: sounds cleared (and a starting
    /// chime turned into a stop) while the focus holds sounds or its
    /// outbound admission leaves this kind of event out, the banner cleared
    /// while it holds banners or leaves the kind out. Asks Only admits the
    /// asks, Pause adds failures, Mute and Dark admit nothing; a courtesy
    /// kind (a finish, a quota crossing) is admitted only under `all`. It
    /// never touches a withdrawal, the status pulse, a stop, the takeover
    /// or a toast: the light and the panel keep telling the truth, and a
    /// banner taken back stays taken back. Pure, so it runs both where the
    /// policy decides and again after a provider rule may have widened the
    /// delivery.
    public static func holdingQuiet(_ delivery: EventDelivery, for event: CoreEvent, focus: CoreFocus?) -> EventDelivery {
        var out = delivery
        let admitted = focus?.admitsOutbound(kind: event.kind) ?? true
        let soundsOff = !admitted || soundsHeld(by: focus)
        let bannersOff = !admitted || bannersHeld(by: focus)
        if soundsOff {
            out.sound = nil
            if out.chime == .start { out.chime = .stop }
        }
        if bannersOff { out.notification = nil }
        return out
    }

    /// `askingFrontmost` is the Agent utility's smart suppression: the
    /// ask's own terminal pane is already in front, so the user can see
    /// it — the banner still lands for the record but the sound burst,
    /// the menu-bar pulse and the chime would only interrupt the very
    /// work being watched. Callers that cannot prove it pass false and
    /// every rung fires as before.
    public static func delivery(for event: CoreEvent, state: CoreState?, settings: SettingsDocument?,
                                askingFrontmost: Bool = false, now: Double = Date().timeIntervalSince1970) -> EventDelivery {
        let decided = decision(for: event, state: state, settings: settings, askingFrontmost: askingFrontmost, now: now)
        return holdingQuiet(decided, for: event, focus: state?.focus)
    }

    public static func isQuietedAskEvent(_ event: CoreEvent, state: CoreState?) -> Bool {
        guard event.kind == "ask_opened" || event.kind == "escalation_stage", let id = event.session else { return false }
        let ask = state?.session(withID: id)?.ask
        return state?.asks.contains {
            $0.isQuieted && $0.session == id && (event.request == nil || $0.request == event.request)
        } == true || (ask?.isQuieted == true && (event.request == nil || ask?.request == event.request))
    }

    private static func decision(for event: CoreEvent, state: CoreState?, settings: SettingsDocument?,
                                 askingFrontmost: Bool, now: Double) -> EventDelivery {
        let focusMode = (state?.focus?.mode ?? "normal").lowercased()
        let soundsSuppressed = soundsHeld(by: state?.focus)
        let chimeSuppressed = focusMode == "pause"
        let notify = event.notify ?? true
        let session = event.session.flatMap { state?.session(withID: $0) }
        let provider = event.provider ?? session?.provider
        let escalationProvider = provider ?? oldestAlertingAskProvider(in: state)
        let effectiveTier = effectiveEscalationTier(settings: settings, provider: escalationProvider)
        let tierCeiling = escalationCeiling(effectiveTier)
        let providerName = provider.map(LightExplainer.providerName) ?? "An agent"
        let quotaProviderName = QuotaAccountCaption.provider(provider, instance: event.instance,
                                                           label: event.instanceLabel, privacyMode: state?.usage?.privacyMode)
        let label = SessionLabel.eventTitle(event, session: session) ?? providerName
        if isQuietedAskEvent(event, state: state) { return .nothing }

        // Quiet's hold on sounds and banners is `holdingQuiet`, applied on
        // the way out; only the chime needs to know about it here.
        func sound(_ fallback: String) -> String? {
            guard notify else { return nil }
            if let named = event.sound?.lowercased(), knownSounds.contains(named) { return named.prefix(1).uppercased() + named.dropFirst() }
            return fallback
        }

        switch event.kind {
        case "completed":
            // The daemon's document always carries the key (it defaults on
            // there). With no document at all the app cannot know the
            // person's choice, so an absent key reads as no.
            let wanted = settings?.bool("completion_notification_enabled") ?? false
            var delivery = EventDelivery(sound: sound(completionSound))
            // The person is already looking at the session's terminal: it
            // finished in front of them, and a banner would only repeat it.
            if notify, wanted, !askingFrontmost {
                delivery.notification = .init(identifier: "completed:\(event.session ?? event.id)",
                                              title: FinishBanner.title(label: label, duration: event.duration),
                                              body: FinishBanner.summary(event.summary) ?? event.detail
                                                  ?? "\(providerName) is done. Click to open the session.",
                                              session: event.session)
            }
            return delivery

        case "ask_opened":
            if session?.isSubagent == true, settings?.bool("subagent_asks_alert") == false { return .nothing }
            guard notify else { return .nothing }
            let burst = max(1, min(5, settings?.int("alert_burst") ?? 1))
            var delivery = EventDelivery(sound: askingFrontmost ? nil : sound(askSound), soundRepeats: burst)
            delivery.notification = .init(identifier: "ask:\(event.session ?? event.id)", title: NeedsYou.sentence(label),
                                          body: event.detail ?? session?.ask?.summary ?? "\(providerName) is waiting for an answer.",
                                          category: .ask, session: event.session)
            return delivery

        case "ask_resolved":
            var delivery = EventDelivery(withdrawNotification: "ask:\(event.session ?? event.id)")
            // The ask that was escalating is gone: stop shouting unless
            // another one is still open.
            let stillOpen = state?.hasAlertingAsks == true
            if !stillOpen {
                delivery.statusPulse = false
                delivery.chime = .stop
            }
            return delivery

        case "failed":
            guard notify, session?.isSubagent != true, session?.unlinkedWorker != true else { return .nothing }
            if session?.supersedesFailure(at: event.at, now: now) == true { return .nothing }
            if let at = event.at, now < at || now >= at + 5 { return .nothing }
            let title = "\(label) failed"
            var delivery = EventDelivery(sound: sound(failureSound))
            delivery.notification = .init(identifier: "failed:\(event.session ?? event.id)", title: title,
                                          body: event.detail ?? "\(providerName) stopped with an error. Click to open the session.",
                                          session: event.session)
            return delivery

        case "quota_crossed":
            guard notify, settings?.bool("quota_alerts_enabled") ?? false else { return .nothing }
            var delivery = EventDelivery(sound: sound(quotaSound))
            let words = QuotaAlertWords.crossed(event, provider: quotaProviderName, usage: state?.usage, now: now)
            delivery.notification = .init(identifier: quotaNotificationID(for: event, provider: provider),
                                          title: words.title, body: words.body, session: nil)
            return delivery

        case "quota_pace":
            // A window the daemon projects to run out before it resets, once
            // per window: its own banner never reached anyone headless.
            guard notify, settings?.bool("quota_alerts_enabled") ?? false else { return .nothing }
            let lane = event.label.flatMap { $0.isEmpty ? nil : $0 }
            let facts = event.detail ?? "At this pace it runs out before the window resets."
            let body = lane.map { "\($0): \(facts)" } ?? facts
            var delivery = EventDelivery(sound: sound(quotaSound))
            delivery.notification = .init(identifier: quotaNotificationID(for: event, provider: provider), title: "\(quotaProviderName) is running low",
                                          body: body, session: nil)
            return delivery

        case "quota_reset":
            guard notify, settings?.bool("quota_alerts_enabled") ?? false else { return .nothing }
            return EventDelivery(notification: .init(identifier: quotaNotificationID(for: event, provider: provider), title: "\(quotaProviderName) quota reset",
                                                     body: event.detail ?? "A fresh window. Off you go.", session: nil))

        case "escalation_stage":
            let stage = min(event.stage ?? state?.escalation?.stageNumber ?? 0, tierCeiling)
            var delivery = EventDelivery()
            delivery.statusPulse = stage >= 2 && !askingFrontmost
            if stage >= 3, !askingFrontmost {
                delivery.chime = (chimeSuppressed || soundsSuppressed) ? .stop : .start
            } else {
                delivery.chime = .stop
            }
            // Take over is the loudest tier, so it keeps the chime and
            // adds the one thing the chime tier never does: the ask
            // itself, grown out of the notch with its buttons. It is a
            // picture, not a sound, so dim/dark leave it standing; a
            // paused Mac and a watched pane do not get it.
            delivery.takeover = stage >= 3 && !askingFrontmost && !chimeSuppressed
                && isTakeoverTier(effectiveTier)
            return delivery

        case "device_connected":
            return EventDelivery(toast: "\(event.label ?? event.detail ?? "Device") connected")
        case "device_disconnected":
            return EventDelivery(toast: "\(event.label ?? event.detail ?? "Device") disconnected")
        case "deck_receipt":
            // A keymap or device receipt. The Control Center shows every
            // one; the HUD only carries the ones that mean the pad cannot
            // be written (a conflict, an interrupted transfer, a change of
            // connection), as a quiet toast.
            guard let receipt = event.receipt, receipt.isProblem else { return .nothing }
            return EventDelivery(toast: receipt.code == "device_conflict" ? DeckDevice.conflictText : receipt.text)
        case "peer_arrived":
            return EventDelivery(toast: "\(event.label ?? "A peer") joined")
        case "peer_departed":
            return EventDelivery(toast: "\(event.label ?? "A peer") left")
        default:
            return .nothing
        }
    }

    /// Scope replacement without putting private account metadata in visible text.
    private static func quotaNotificationID(for event: CoreEvent, provider: String?) -> String {
        let base = "quota:\(provider ?? event.id)"
        let instance = event.instance?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "default"
        return instance.isEmpty || instance == "default" ? base : "\(base):\(instance)"
    }

    /// The effective escalation tier for `provider` (or the global tier when
    /// nil). A per-provider ceiling in `escalation_tier_by_provider` can only
    /// lower the global tier, never raise it.
    public static func effectiveEscalationTier(settings: SettingsDocument?, provider: String?) -> String? {
        let global = settings?.string("escalation_tier")
        guard let provider, !provider.isEmpty,
              let providerTier = settings?.object("escalation_tier_by_provider")?[provider]?.stringValue else {
            return global
        }
        let globalCeiling = escalationCeiling(global)
        let providerCeiling = escalationCeiling(providerTier)
        if providerCeiling < globalCeiling {
            return providerTier
        }
        if providerCeiling == globalCeiling, isTakeoverTier(global), !isTakeoverTier(providerTier) {
            return providerTier
        }
        return global
    }

    /// The provider owning the oldest unquieted open ask in `state`, if known.
    public static func oldestAlertingAskProvider(in state: CoreState?) -> String? {
        guard let state else { return nil }
        let openAsks = state.asks.filter { !$0.isQuieted }
        let oldest = openAsks.min { ($0.openedAt ?? .infinity) < ($1.openedAt ?? .infinity) }
        guard let sessionID = oldest?.session else { return nil }
        return state.session(withID: sessionID)?.provider
    }

    /// The highest stage the user allows (`escalation_tier`): light 1,
    /// menu_bar 2, chime / takeover 3. Missing reads as menu_bar, the
    /// Python default.
    public static func escalationCeiling(_ tier: String?) -> Int {
        switch tier?.lowercased() {
        case "off", "none": return 0
        case "light", "ramp": return 1
        case "menu_bar", "menubar": return 2
        case "chime", "final", "takeover", "all": return 3
        default: return 2
        }
    }

    /// Whether the chosen ceiling is `takeover` — the stage-3 finale
    /// that grows the ask out of the notch, distinct from `chime`, which
    /// only sounds. The daemon counts both as stage 3; the word is what
    /// tells them apart.
    public static func isTakeoverTier(_ tier: String?) -> Bool {
        switch tier?.lowercased() {
        case "takeover", "take_over", "all": return true
        default: return false
        }
    }
}

/// The quota alert's words: which window, how much is used and when it
/// resets. "Claude 5-hour window: 80% used" over "Resets 6:00 PM." The
/// event names the window (`label`, "Claude five-hour") and the threshold
/// (`detail`, "80%"); the reset comes from the same window's live reading.
public enum QuotaAlertWords {
    public static func crossed(_ event: CoreEvent, provider: String, usage: CoreUsage?,
                               now: Double) -> (title: String, body: String) {
        let window = matchingWindow(event, usage: usage)
        let amount = used(event.detail)
        let name = window.map { UsageWindowLabel.long(id: $0.key, name: $0.name) }
        let title: String
        if let name {
            let windowWords = name.lowercased().contains("window") ? name : name + " window"
            title = "\(provider) \(windowWords): \(amount)"
        } else {
            title = "\(provider) usage: \(amount)"
        }
        guard let resetsAt = window?.resetsAt, resetsAt > now else {
            return (title, "The Usage Center shows when it resets.")
        }
        return (title, UsageTime.resetLine(resetsAt, now: now) + ".")
    }

    /// "80% used" from the daemon's "80%"; anything else as sent.
    static func used(_ detail: String?) -> String {
        guard let detail = detail?.trimmingCharacters(in: .whitespaces), !detail.isEmpty else { return "past an alert threshold" }
        let bare = detail.range(of: #"^<?[0-9.]+%$"#, options: .regularExpression) != nil
        return bare ? detail + " used" : detail
    }

    /// The live window the event's label ends with ("Claude five-hour" →
    /// the `five-hour` window), for the event's provider and account.
    static func matchingWindow(_ event: CoreEvent, usage: CoreUsage?) -> CoreUsageWindow? {
        guard let provider = event.provider, let label = event.label?.lowercased(), !label.isEmpty else { return nil }
        let instance = event.instance ?? "default"
        let rows = usage?.providers.filter { $0.id == provider && ($0.instance ?? "default") == instance } ?? []
        for row in rows {
            for window in row.windows {
                guard let key = window.key?.lowercased(), !key.isEmpty else { continue }
                if label.hasSuffix(" " + key) || label == key { return window }
            }
        }
        return nil
    }
}
