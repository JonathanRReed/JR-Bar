import Foundation
import JRBarCore
import JRBarUI

/// Settings › search: one entry per titled row, so "lid closed" or
/// "alert burst" lands on the right page without knowing where it lives.
/// Raycast's ⌘F over every setting, for JR-Bar's pages.
///
/// Pages build their controls when shown. The catalogue home test renders
/// those destinations. Toy, utility and shortcut rows come from their own
/// catalogues at search time.
struct SettingsSearchEntry: Hashable, Identifiable, Sendable {
    /// The chapter the row sits in (the area Settings once listed as a page).
    let chapter: SettingsStore.Chapter
    let group: String
    let title: String
    let subtitle: String?
    let keywords: [String]
    /// The toy or utility card the row lives in (its toy id): picking
    /// the hit opens that card, scrolls to it and lights it.
    let card: String?
    /// When the row is only drawn under a condition: what makes it appear,
    /// said under the hit, so a search never lands on a page where the row
    /// is simply not there.
    let hint: String?
    let deviceID: String?
    private let anchorTitle: String?

    var providerID: String? {
        guard let card, card.hasPrefix("provider:") else { return nil }
        return String(card.dropFirst("provider:".count))
    }

    /// The page that holds the chapter.
    var advancedGroup: SettingsAdvancedGroup? { SettingsAdvancedGroup.holding(self) }

    var page: SettingsStore.Page {
        switch title {
        case SettingsFormRows.showThePanel.title: return .general
        case SettingsFormRows.openTheShelf.title, SettingsFormRows.commandPalette.title: return .notch
        case "Quota alerts", "Alert at thresholds", "Quota alert at": return .alerts
        default: return chapter.page.visiblePage
        }
    }

    var destination: String {
        if let providerID { return page.title + " › " + ProviderPalette.displayName(for: providerID) }
        if let advancedGroup { return "Advanced › " + advancedGroup.rawValue }
        // The Screen Bar has rows named like the other lights' own.
        let place = chapter == .lighting ? SurfaceWords.studio : page.title
        if group == SurfaceWords.screenBar, title != group { return place + " › " + group }
        if chapter == .lighting { return place }
        // "Sound" is a row on two toys: name the one this hit opens.
        if card != nil, !namesPlace { return Self.featureTitle(card, name: group) + " › " + title }
        return place
    }

    /// What a feature is called on its page.
    static func featureTitle(_ card: String?, name: String) -> String {
        switch card {
        case "menuBar": SettingsWords.hideMenuBarItems
        case "dock": SettingsWords.dockPreviews
        case "seasonal": "Holidays"
        default: name
        }
    }

    /// A page, or a feature with a row of its own on one, not a setting inside it.
    var namesPlace: Bool {
        guard card != nil else { return group.isEmpty && title == chapter.title }
        return providerID == nil && title == Self.featureTitle(card, name: group)
    }

    /// Pages and features by name come first, and a toy's own options last.
    fileprivate func tier(titleHoldsQuery: Bool) -> Int {
        if titleHoldsQuery && namesPlace { return 0 }
        return chapter == .toys && card != nil && !namesPlace ? 2 : 1
    }

    var id: String { "\(chapter.rawValue)/\(group)/\(title)/\(deviceID ?? card ?? "")" }
    var rowAnchor: String { SettingsStore.rowAnchor(anchorTitle ?? title) }

    init(_ chapter: SettingsStore.Chapter, _ group: String, _ title: String,
         subtitle: String? = nil, keywords: [String] = [], card: String? = nil, hint: String? = nil,
         deviceID: String? = nil, anchorTitle: String? = nil) {
        self.hint = hint
        self.deviceID = deviceID
        self.anchorTitle = anchorTitle
        self.chapter = chapter
        self.group = group
        self.title = title
        self.subtitle = subtitle
        let mixRow = group == "Mix" || title == "Mix" || title == "Mix mode"
        self.keywords = mixRow && !keywords.contains("blend") ? keywords + ["blend"] : keywords
        self.card = card
    }
}

enum SettingsSearch {
    nonisolated static let rows: [SettingsSearchEntry] = listed.compactMap(currentEntry).map(withHint)

    /// What makes a conditional row appear, by page, group and title.
    /// A row not named here is always drawn.
    nonisolated static let hints: [String: String] = {
        let device = "Shown when the background service has reported hardware device settings."
        var map: [String: String] = [
            "devices/Screen Bar/Corner radius": "Shown when Notch shape is Custom.",
            "devices/Pro & Dot/The Dot sits": "Shown when Look continues the strip into the Dot.",
            "devices/Creator Micro/Details": "Shown once the Creator Micro is connected.",
            "devices/Creator Micro/Layers": "Shown once the Creator Micro is connected.",
            "devices/Devices/Eject guard": "Shown for a SidePulse Pro once it is connected.",
            "devices/Firmware/Firmware": "Shown once a SidePulse is connected.",
            "devices/Firmware/Review update…": "Shown when a connected SidePulse has an available update.",
            "devices/Firmware/Check firmware": "Shown once a SidePulse is connected.",
            "devices/Devices/Travel": "Shown for a Dot once it is connected.",
            "lighting/Auto-dim/Between": "Shown when Auto-dim is set to Schedule.",
            "lighting/Auto-dim/Scheduled brightness": "Shown when Auto-dim is set to Schedule.",
            "lighting/Auto-dim/Display brightness floor": "Shown when Auto-dim follows the display.",
            "lighting/Auto-dim/Room brightness floor": "Shown when Auto-dim follows the room.",
            "lighting/Auto-dim/Dark below": "Shown when Auto-dim follows the room.",
            "lighting/Auto-dim/Bright above": "Shown when Auto-dim follows the room.",
            "lighting/Auto-dim/Marks from room": "Shown when Auto-dim follows the room.",
            "lighting/Auto-dim/Right now": "Shown while Auto-dim is on.",
            "notifications/Quiet hours/Dim to": "Used when quiet hours or Do Not Disturb dims the lights.",
            "lighting/Auto-dim/Learned from you": "Shown when Auto-dim follows the room.",
        ]
        for title in ["Display", "Brightness", "Auto-brightness", "Pin to", "Asks only", "Colour calibration",
                      "Strip direction"] {
            map["devices/Devices/\(title)"] = device
        }
        var normalized: [String: String] = [:]
        for (key, hint) in map {
            let parts = key.split(separator: "/", maxSplits: 2).map(String.init)
            guard let original = listed.first(where: { $0.chapter.rawValue == parts[0] && $0.group == parts[1] && $0.title == parts[2] }),
                  let moved = currentEntry(original) else { continue }
            normalized["\(moved.chapter.rawValue)/\(moved.group)/\(moved.title)"] = hint
        }
        return normalized
    }()

    private nonisolated static func currentEntry(_ entry: SettingsSearchEntry) -> SettingsSearchEntry? {
        if entry.chapter == .lighting, ["Auto-dim", "Dimming"].contains(entry.group), entry.title != "Maximum brightness" {
            let title = entry.title == "Dim when idle" ? "Dim when nothing is running" : entry.title
            let group = title == "Dim when nothing is running" ? "All lights"
                : entry.group == "Auto-dim" ? "Auto-dim details" : entry.group
            return SettingsSearchEntry(.devices, group, title, keywords: entry.keywords + [entry.title], hint: entry.hint)
        }
        let studioDeviceRows: Set<String> = [
            "Display", "Pin to", "Asks only", "Mix", "Role", "Also glow for finished runs",
            "Look", "Mirror hardware strip", "Phase nudge", "Minimum glow", "Hold still on camera",
        ]
        if entry.group == "Calibration profiles" || (entry.chapter == .lighting && entry.title != "Maximum brightness") || (entry.chapter == .devices && studioDeviceRows.contains(entry.title)) {
            return SettingsSearchEntry(.lighting, entry.group, entry.title, subtitle: entry.subtitle,
                                       keywords: entry.keywords, card: entry.card, hint: entry.hint)
        }
        if entry.title == "Maximum brightness" {
            return SettingsSearchEntry(.devices, "All lights", "Brightness", keywords: entry.keywords + [entry.title])
        }
        if ["Providers in the icon", "Show meters for", "Remove Hooks"].contains(entry.title) { return nil }
        var chapter = entry.chapter
        var group = entry.group
        let oldDeviceBrightness = entry.chapter == .devices && entry.group == SettingsFormRows.screenBar.group
            && entry.title == SettingsFormRows.brightness.title
        let title = oldDeviceBrightness ? SettingsFormRows.adjustBrightness.title : newTitles[entry.title] ?? entry.title
        if ["Watch transcripts", "Mic and camera presence", "Provider status pages"].contains(entry.title) { chapter = .privacy }
        if entry.chapter == .general && entry.group == "Setup" { chapter = .advanced }
        if entry.group == "Power" { chapter = .general; group = "While agents work" }
        if entry.title == "T3 Code" { chapter = .integrations; group = "Connections" }
        if entry.title == "Provider status pages" { group = "Network requests" }
        if [SurfaceWords.usageCenter, "Lead with", "Graph range"].contains(entry.title) { group = "Usage" }
        if entry.title == SettingsFormRows.showThePanel.title { chapter = .general; group = "" }
        if entry.title == SettingsFormRows.openTheShelf.title { chapter = .notch; group = "Notch" }
        if entry.title == "Schedule" && entry.group == "Quiet hours" {
            return SettingsSearchEntry(chapter, group, "Quiet hours", keywords: ["schedule"])
        }
        let card = ["Closed-lid grace", "Keep awake on battery"].contains(entry.title) ? nil : entry.card
        let keywords = title == entry.title ? entry.keywords : entry.keywords + [entry.title]
        return SettingsSearchEntry(chapter, group, title, subtitle: entry.subtitle,
                                   keywords: keywords, card: card, hint: entry.hint)
    }

    private nonisolated static let newTitles = [
        "Seasonal touches": "Holidays",
    ]

    private nonisolated static func withHint(_ entry: SettingsSearchEntry) -> SettingsSearchEntry {
        guard entry.hint == nil, let hint = hints["\(entry.chapter.rawValue)/\(entry.group)/\(entry.title)"] else { return entry }
        return SettingsSearchEntry(entry.chapter, entry.group, entry.title, subtitle: entry.subtitle,
                                   keywords: entry.keywords, card: entry.card, hint: hint)
    }

    /// The line under a hit on its page: where the row is, and when it
    /// shows if it only does sometimes.
    nonisolated static func banner(for entry: SettingsSearchEntry) -> String {
        let place = entry.group.isEmpty || entry.group == entry.title
            ? "“\(entry.title)” is on this page."
            : "“\(entry.title)” is under \(entry.group)."
        return entry.hint.map { place + " " + $0 } ?? place
    }

    private nonisolated static let listed: [SettingsSearchEntry] = [
        SettingsFormRows.autoDim,
        SettingsFormRows.whatsNew,
        .init(.agents, "Providers", "Repair Hook", keywords: ["install", "hooks"]),
        .init(.notifications, "Focus", "Focus rules"),
        SettingsFormRows.commandPalette,
        SettingsFormRows.bluetoothDeviceNotices,
        SettingsFormRows.dockAccessibility,
        SettingsFormRows.dockScreenRecording,
        SettingsFormRows.studioShortcut,
        .init(.integrations, "Connections", "SidePulse Pro", keywords: ["connected", "firmware"]),
        .init(.integrations, "Connections", "PulseDot", keywords: ["connected", "firmware"]),
        .init(.integrations, "Connections", "Stream Deck", keywords: ["serving", "endpoint"]),
        .init(.integrations, "Connections", "Creator Micro 2", keywords: ["connected"]),
        .init(.integrations, "Connections", "Provider hooks"),
        .init(.integrations, "Compatible apps", "Alcove", keywords: ["installed", "notch"]),
        .init(.integrations, "Compatible apps", "Boring Notch", keywords: ["installed", "notch"]),
        .init(.integrations, "Compatible apps", "Bartender", keywords: ["installed", "menu bar"]),
        .init(.integrations, "Compatible apps", "Ice", keywords: ["installed", "menu bar"]),
        .init(.integrations, "Compatible apps", "Hidden Bar", keywords: ["installed", "menu bar"]),
        SettingsFormRows.keepRunning,
        SettingsFormRows.watch,
        SettingsFormRows.showInMenuBar,
        SettingsFormRows.showInPanel,
        SettingsFormRows.removeHook,
        SettingsFormRows.keepTokenHistory.search,
        SettingsFormRows.openStudio,
        SettingsFormRows.setup,
        SettingsFormRows.checkNow,
        SettingsFormRows.checkAutomatically,
        SettingsFormRows.updateChannel,
        SettingsFormRows.menuBarIcon,
        .init(.general, "Menu bar", "Providers in the icon",
              keywords: ["provider order", "reorder", "hide provider", "show provider"]),
        SettingsFormRows.watchTranscripts,
        SettingsFormRows.alertMeForSubAgentAsks.search,
        SettingsFormRows.mayBeStaleAfter.search,
        SettingsFormRows.expireUnansweredAfter.search,
        SettingsFormRows.demoAsk,
        .init(.agents, "Providers", "Install Hooks", subtitle: "Each agent's … menu: install, reinstall or remove the hooks that let it report its sessions.",
              keywords: ["repair", "reinstall", "hook", "claude", "codex", "setup"]),
        .init(.agents, "Providers", "Remove Hooks", subtitle: "Takes JR-Bar's hooks out of that agent's config and leaves yours alone.",
              keywords: ["uninstall", "delete", "hook"]),
        SettingsFormRows.openSessionsIn,
        .init(.agents, "Providers", "T3 Code", subtitle: "Found automatically. JR-Bar reads its sessions only while T3 Code runs.",
              keywords: ["t3", "t3 code", "integration", "database"]),
        .init(.usage, "Menu bar meters", "Show meters for", subtitle: "Providers that get a meter in Meters-style menu-bar icons.",
              keywords: ["menu bar meters", "menu bar", "meter", "icon"]),
        SettingsFormRows.leadWith.search,
        SettingsFormRows.graphRange.search,
        SettingsFormRows.runOutTime.search,
        SettingsFormRows.graphProviders,
        SettingsFormRows.usageCenter,
        SettingsFormRows.alertAtThresholds.search,
        SettingsFormRows.thresholds,
        SettingsFormRows.providerStatusPages.search,
        SettingsFormRows.checkForAgentUpdates.search,
        SettingsFormRows.showStatusLine,
        SettingsFormRows.readStatusLine,
        SettingsFormRows.runUsageHooks.search,
        .init(.privacy, "Outcomes", "Track outcomes",
              keywords: ["review", "kept", "reports", "retention", "delete outcomes"]),
        .init(.devices, "Pro & Dot", "Role", subtitle: "What the linked Dot is for: extend the strip, or be a beacon.",
              keywords: ["dot role", "beacon", "extend", "mirror"]),
        .init(.devices, "Pro & Dot", "Also glow for finished runs", subtitle: "The beacon adds a slow green breath for a completion nobody has looked at yet.",
              keywords: ["dot", "beacon", "completion", "finished"]),
        SettingsFormRows.dotFollowsStrip.search,
        SettingsFormRows.dotBrightness.search,
        SettingsFormRows.matchStripBrightness.search,
        .init(.devices, "Pro & Dot", "Look", subtitle: "Light that runs off the end of the strip into the Dot, or the strip's eight LEDs folded into the Dot's two."),
        SettingsFormRows.theDotSits.search,
        SettingsFormRows.timingTrim.search,
        SettingsFormRows.keepInStep.search,
        SettingsFormRows.syncTolerance.search,
        SettingsFormRows.checkSync,
        .init(.devices, "Devices", "Eject guard", subtitle: "Keeps macOS from ejecting the SidePulse when the Mac wakes locked. Protect this SidePulse sets it up for the one plugged in; Stop protecting undoes it."),
        SettingsFormRows.useThisDevice,
        .init(.devices, "Devices", "Display"),
        SettingsFormRows.adjustBrightness,
        SettingsFormRows.autoBrightness,
        .init(.devices, "Devices", "Pin to", subtitle: "Shows only that provider's sessions; rests dark otherwise."),
        .init(.devices, "Devices", "Asks only", subtitle: "Mutes courtesy signals; agent status, asks and low battery still show."),
        SettingsFormRows.colourCalibration,
        SettingsFormRows.stripDirection,
        .init(.devices, "Devices", "Travel", subtitle: "How a moving light plays on the Dot's two LEDs: a wipe or a crossfade.",
              keywords: ["dot", "wipe", "crossfade"]),
        SettingsFormRows.firmware,
        SettingsFormRows.reviewUpdate,
        SettingsFormRows.checkFirmware,
        .init(.devices, SurfaceWords.creatorMicro, "Enable Creator Micro", subtitle: "The background service drives the approved pad's per-key colours and listens to its inputs."),
        .init(.devices, SurfaceWords.creatorMicro, "Session keys", subtitle: "The thirteen keys follow the session board; only the dial, joystick and analog sectors take explicit mappings."),
        .init(.devices, SurfaceWords.creatorMicro, "Analog joystick sectors", subtitle: "Joystick 1–4 (analog) count as inputs and can carry mappings in Creator Micro."),
        .init(.devices, SurfaceWords.creatorMicro, "Details"),
        .init(.devices, SurfaceWords.creatorMicro, "Layers", subtitle: "Who each hardware layer belongs to. Layer 1 is always JR-Bar's; a layer handed to Codex, Claude or other apps is left to that writer instead of fought over."),
        .init(.devices, SurfaceWords.creatorMicro, SurfaceWords.creatorMicro, subtitle: "Pins, banks, the rail, input check and the keymap.",
              keywords: ["creator micro", "keymap", "pad", "window"]),
        .init(.devices, SurfaceWords.screenBar, "Display", keywords: ["screen bar"],
              hint: "Shown when the background service has reported Screen Bar device settings."),
        .init(.devices, SurfaceWords.screenBar, "Brightness", keywords: ["screen bar"],
              hint: "Shown when the background service has reported Screen Bar device settings."),
        .init(.devices, SurfaceWords.screenBar, "Auto-brightness", keywords: ["screen bar"],
              hint: "Shown when the background service has reported Screen Bar device settings."),
        .init(.devices, SurfaceWords.screenBar, "Pin to", keywords: ["screen bar"],
              hint: "Shown when the background service has reported Screen Bar device settings."),
        .init(.devices, SurfaceWords.screenBar, "Asks only", keywords: ["screen bar"],
              hint: "Shown when the background service has reported Screen Bar device settings."),
        .init(.devices, SurfaceWords.screenBar, "Mix", keywords: ["screen bar"],
              hint: "Shown when the background service has reported Screen Bar device settings."),
        .init(.devices, SurfaceWords.screenBar, "Colour calibration", keywords: ["screen bar"],
              hint: "Shown when the background service has reported Screen Bar device settings."),
        SettingsFormRows.screenBar,
        SettingsFormRows.followAlcove.search,
        SettingsFormRows.inFullScreen,
        SettingsFormRows.hideOverTheseApps,
        SettingsFormRows.notchWings.search,
        SettingsFormRows.notchShape.search,
        SettingsFormRows.cornerRadius.search,
        SettingsFormRows.mirrorHardwareStrip.search,
        .init(.devices, SurfaceWords.screenBar, "Advanced", subtitle: "Phase, geometry and the band's dim floor."),
        SettingsFormRows.holdStillOnCamera,
        SettingsFormRows.gapWidth,
        SettingsFormRows.wingLength,
        SettingsFormRows.phaseNudge.search,
        SettingsFormRows.minimumGlow.search,
        .init(.lighting, "Provider colours", "Provider colours", subtitle: "Each provider's colour, beside its working light.",
              keywords: ["accent", "color", "swatch", "hue"]),
        .init(.lighting, "State colours", "State colours", subtitle: "The colour of idle, working, done, ask and error.",
              keywords: ["idle", "working", "done", "ask", "error", "mode colours", "swatch"]),
        .init(.lighting, "Mix", "Mix mode"),
        .init(.lighting, "Mix", "Cycle speed", subtitle: "One cycle, in seconds. An agent given its own motion in \(SurfaceWords.studio) keeps its own tempo."),
        .init(.lighting, "Mix", "Celebrate completions", subtitle: "A flourish when a session settles into Done."),
        .init(.lighting, "Mix", "Celebration preview", subtitle: "The finish the strip plays, once, when a session is done."),
        .init(.lighting, "Mix", "Finish", subtitle: "Bloom, Land or Ripple: how a finished session is celebrated.",
              keywords: ["celebration", "done", "land", "ripple", "bloom"]),
        .init(.lighting, "Mix", "Tint by tool", subtitle: "The working light's head takes the colour of the tool the agent is using.",
              keywords: ["tool", "tint", "shell", "edit"]),
        .init(.lighting, "Pulse range", "Fine-tune pulsing", subtitle: "Floor and ceiling of each pulsing mode's brightness."),
        SettingsFormRows.brightness.search,
        SettingsFormRows.dimWhenNothingIsRunning.search,
        SettingsFormRows.after.search,
        SettingsFormRows.idleBrightness.search,
        SettingsFormRows.dimOnDisplaySleep.search,
        SettingsFormRows.sleepBrightness.search,
        SettingsFormRows.turnOffWhenIdle.search,
        SettingsFormRows.offAfter.search,
        .init(.lighting, "Scene", "Active scene", subtitle: "Which scene's effect assignments are in force."),
        .init(.lighting, "Provider colours and animations", SurfaceWords.studio),
        .init(.lighting, "Ambient cues", "Scene pack", subtitle: "An installed Scene pack whose policy rows override the built-in scene's.",
              keywords: ["pack", "scene", "policy"]),
        .init(.lighting, "Ambient cues", "All quiet, at night too", subtitle: "Keeps the All quiet light stepping at night.",
              keywords: ["rainstick", "night"]),
        .init(.lighting, "Ambient cues", "Milestones", subtitle: "The completion counts that trigger the milestone cue.",
              keywords: ["odometer", "steps", "count"]),
        .init(.lighting, "Ambient cues", "All quiet", subtitle: "One dim grey light steps along the strip every thirty seconds while nothing needs you.",
              keywords: ["rainstick", "idle"]),
        .init(.lighting, "Ambient cues", "A milestone reached", subtitle: "Three rising steps of green when finished sessions reach one of your milestones.",
              keywords: ["odometer", "completion"]),
        SettingsFormRows.between,
        SettingsFormRows.scheduledBrightness,
        SettingsFormRows.displayBrightnessFloor,
        SettingsFormRows.roomBrightnessFloor,
        SettingsFormRows.darkBelow,
        SettingsFormRows.brightAbove,
        SettingsFormRows.marksFromRoom,
        .init(.lighting, "Auto-dim", "Right now"),
        SettingsFormRows.learnedFromYou,
        SettingsFormRows.alertStyle,
        SettingsFormRows.bannerWhenARunFinishes.search,
        SettingsFormRows.notificationAccess,
        SettingsFormRows.lightSweepWhenARunFinishes.search,
        SettingsFormRows.bannerWhenASessionGoesQuiet.search,
        SettingsFormRows.loudestStage.search,
        SettingsFormRows.rampAfter.search,
        SettingsFormRows.menuBarAfter.search,
        SettingsFormRows.finalStageAfter.search,
        .init(.notifications, "Escalation", "Per provider", subtitle: "Hold one agent's asks lower than the stage above.",
              keywords: ["claude", "codex", "tier", "escalation"]),
        SettingsFormRows.alertBurst.search,
        SettingsFormRows.quietHours.search,
        SettingsFormRows.from,
        SettingsFormRows.whileQuiet.search,
        SettingsFormRows.dimTo.search,
        SettingsFormRows.glowBeforeEvents.search,
        SettingsFormRows.leadTime.search,
        SettingsFormRows.glowForDueReminders.search,
        SettingsFormRows.micAndCameraPresence.search,
        SettingsFormRows.followFocus.search,
        SettingsFormRows.namedFocusRules.search,
        SettingsFormRows.namedFocusAccess,
        SettingsFormRows.inDoNotDisturb.search,
        SettingsFormRows.keepTheMacAwake.search,
        SettingsFormRows.withTheLidClosed.search,
        SettingsFormRows.closedLidGrace.search,
        SettingsFormRows.keepAwakeOnBattery.search,
        SettingsFormRows.lowBatteryAlert.search,
        SettingsFormRows.below.search,
        SettingsFormRows.orWithLessLeftThan.search,
        SettingsFormRows.chargingFillWhenIdle.search,
        SettingsFormRows.showPowerChanges.search,
        SettingsFormRows.remotePeers.search,
        SettingsFormRows.requirePostQuantumSSH.search,
        SettingsFormRows.publishThisMac.search,
        SettingsFormRows.mutedMachines,
        SettingsFormRows.unmutedMachines,
        SettingsFormRows.muteRemoteAsks.search,
        SettingsFormRows.shareStatusWithLocalTools.search,
        SettingsFormRows.dashboardPrivacy.search,
        SettingsFormRows.accessKey,
        SettingsFormRows.acceptEventsFromOtherMachines.search,
        SettingsFormRows.accessKeyFile,
        SettingsFormRows.webhookURL.search,
        SettingsFormRows.alsoSend,
        SettingsFormRows.ntfyTopic.search,
        SettingsFormRows.sendPhoneAlerts.search,
        SettingsFormRows.phoneAlertsWhenAway.search,
        SettingsFormRows.test,
        .init(.devices, "Stream Deck", "Endpoint"),
        .init(.devices, "Stream Deck", "Status link", subtitle: "Stream Deck reads redacted agent counts here, using the key.", keywords: ["status url"]),
        SettingsFormRows.jrBarSounds,
        SettingsFormRows.playThroughTheAlertDevice,
        SettingsFormRows.silenceSoundsDuringCalls,
        SettingsFormRows.soundsFolder,
        SettingsFormRows.showThePanel,
        SettingsFormRows.openTheShelf,
        SettingsFormRows.jrbarInTerminal,
        .init(.shortcuts, "Links", "Links you stopped asking about",
              subtitle: "You chose \"Don't ask again\" for some links. Ask again makes them check with you every time.",
              keywords: ["jrbar://", "url", "trusted", "ask again", "raycast", "alfred"],
              hint: "Shown once you have chosen Don't ask again for a link."),
        SettingsFormRows.stateFolder,
        SettingsFormRows.doctor,
        SettingsFormRows.copyDiagnostics,
        SettingsFormRows.exportSettings,
        SettingsFormRows.importSettings,
        .init(.devices, "Calibration profiles", "Calibration profiles", subtitle: "Saved brightness and colour calibrations, one per slot, that a Focus can apply.",
              keywords: ["calibration", "day", "night", "travel", "focus", "profile"]),
        .init(.advanced, "Reset to defaults", "Reset to defaults", subtitle: "Puts one page's settings back."),
        SettingsFormRows.shelfSwitches,
        .init(.toys, "Seasonal touches", "Seasonal touches",
              subtitle: "On a holiday the notch, the tank and the buddy dress for it.",
              keywords: ["holiday", "holidays", "halloween", "christmas", "hanukkah", "kwanzaa", "birthday",
                         "decorations", "pride", "lunar new year", "ramadan", "eid", "seasonal"]),
        // The Keep Awake card on the Utilities page (lane utilities).
        .init(.utilities, "Keep Awake", "Keep Awake", subtitle: "Keeps this Mac awake for a set time or until agents finish.",
              keywords: ["amphetamine", "caffeine", "caffeinate", "sleep", "awake", "keepingyouawake"], card: "keepAwake"),
        .init(.utilities, "Keep Awake", "Keep the display on", subtitle: KeepAwakeReading.displayChoiceHelp,
              keywords: ["screen saver", "lock", "keep display awake", "manual", "agents", "holds the display too", "Display sleep in Keep Awake"], card: "keepAwake"),
        .init(.utilities, "Keep Awake", "Durations", subtitle: "One-time sessions and saved duration presets.",
              keywords: ["presets", "minutes", "hours", "custom", "one-time"], card: "keepAwake"),
        .init(.utilities, "Keep Awake", "Heads-up before it ends", card: "keepAwake"),
        .init(.utilities, "Keep Awake", "Custom duration", keywords: ["add preset"], card: "keepAwake"),
        .init(.utilities, "Keep Awake", "Other apps holding this Mac awake",
              keywords: ["assertions", "amphetamine", "who keeps awake"], card: "keepAwake"),
    ]

    /// Words a person might search that no row title carries, per page —
    /// "sound" finds Notifications, "LED" finds Lighting.
    nonisolated static let pageKeywords: [SettingsStore.Chapter: [String]] = [
        .general: ["login", "startup", "hotkey", "update", "sparkle", "version", "build", "icon", "setup", "permissions",
                   "power", "keep awake", "caffeinate", "lid", "sleep"],
        .agents: ["hooks", "claude", "codex", "providers", "transcripts", "install"],
        .usage: ["quota", "limits", "meters", "graphs", "cost", "tokens", "pace"],
        .devices: ["sidepulse", "strip", "dot", "screen bar", "notch", "calibration", "creator micro", "stream deck", "usb"],
        .lighting: ["colors", "colours", "led", "brightness", "dim", "scene", "effects", "animation"],
        .toys: ["fold", "aquarium", "confetti", "buddy", "fun"],
        .notifications: ["banner", "focus", "do not disturb", "dnd", "quiet", "battery", "escalation",
                         "phone", "ntfy", "webhook", "push"],
        .sounds: ["sound", "chime", "alert", "volume", "airpods", "speaker", "audio", "call", "meeting", "microphone"],
        .shortcuts: ["hotkey", "keyboard", "key", "chord", "links", "url", "jrbar://", "toggles", "raycast", "alfred"],
        .remote: ["peers", "tailscale", "serve", "ingest", "token", "fleet", "other mac", "endpoint"],
        .advanced: ["doctor", "logs", "reset", "diagnostics", "socket", "debug"],
        .notch: ["notch", "shelf", "island", "media", "files"],
        .privacy: ["privacy", "permissions", "transcripts", "history", "consent"],
        .integrations: ["t3", "integration", "compatibility"],
    ]

    /// The same for a feature's row on Notch & Tools or Alerts, by its id.
    nonisolated static let featureKeywords: [String: [String]] = [
        "menuBar": ["hide icons", "bartender", "ice", "hidden bar"],
        "dock": ["switcher"],
        "agents": ["agent overview", "overview"],
    ]

    /// Every page itself, so a page name or one of its keywords lands
    /// on the page. "Utilities" is on no page: its features answer for
    /// themselves, with `featureKeywords`.
    nonisolated static var pages: [SettingsSearchEntry] {
        SettingsStore.Chapter.allCases.filter { $0 != .utilities }.map {
            SettingsSearchEntry($0, "", $0.title, keywords: pageKeywords[$0] ?? [])
        }
    }

    /// The shortcut page's catalogue rows: every app action and quick
    /// toggle, with the chip's own search words — and the Sounds page's
    /// moments, built from the same roles the page draws.
    nonisolated static var shortcutRows: [SettingsSearchEntry] {
        AppShortcutCatalog.actions.map { SettingsSearchEntry(.shortcuts, "Actions", $0.title) }
            + SystemToggle.allCases.map {
                SettingsSearchEntry(.shortcuts, "Quick toggles", $0.longTitle, keywords: $0.keywords)
            }
            + SoundRole.allCases.map {
                SettingsSearchEntry(.sounds, "Event sounds", $0.title, subtitle: $0.subtitle,
                                    keywords: [$0.defaultSound])
            }
    }

    /// Case-, accent- and punctuation-blind words.
    nonisolated static func words(_ text: String) -> [String] {
        text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
            .split { !$0.isLetter && !$0.isNumber && $0 != ":" && $0 != "/" }
            .map(String.init)
    }

    /// An entry with its words folded once. A keystroke scores against
    /// these instead of folding every title, group and keyword again.
    struct Indexed: Sendable {
        let entry: SettingsSearchEntry
        let title: [String]
        let place: [String]
        let rest: [String]
        let joinedTitle: String

        init(_ entry: SettingsSearchEntry) {
            self.entry = entry
            title = SettingsSearch.words(entry.title)
            place = SettingsSearch.words(entry.group) + SettingsSearch.words(entry.chapter.title)
                + SettingsSearch.words(entry.page.title)
            rest = SettingsSearch.words(entry.subtitle ?? "") + entry.keywords.flatMap(SettingsSearch.words)
            joinedTitle = title.joined(separator: " ")
        }
    }

    /// How well `entry` answers `query`: every query word must appear
    /// somewhere in it (a word start, or anywhere for three letters or
    /// more); the title counts most, then the group and page, then the
    /// subtitle and keywords. nil when some word matches nothing.
    nonisolated static func score(_ entry: Indexed, query: [String]) -> Int? {
        guard !query.isEmpty else { return nil }
        var total = 0
        for word in query {
            func hit(_ candidates: [String]) -> Bool {
                candidates.contains { $0.hasPrefix(word) || (word.count >= 3 && $0.contains(word)) }
            }
            if hit(entry.title) {
                total += entry.title.first?.hasPrefix(word) == true ? 30 : 20
            } else if hit(entry.place) {
                total += 8
            } else if hit(entry.rest) {
                total += 4
            } else {
                return nil
            }
        }
        // A title that is the whole query outranks one that merely holds it.
        let phrase = query.joined(separator: " ")
        if entry.joinedTitle == phrase {
            total += 40
        } else if query.count > 1, (" " + entry.joinedTitle).contains(" " + phrase) {
            total += 15
        }
        return total
    }

    /// The best matches for `text`: pages and features by name, then
    /// settings, then toy options. Best first in each; ties keep page order.
    nonisolated static func search(_ text: String, in entries: [SettingsSearchEntry], limit: Int = 30)
        -> [SettingsSearchEntry] {
        search(text, in: entries.map(Indexed.init), limit: limit)
    }

    nonisolated static func search(_ text: String, in index: [Indexed], limit: Int = 30)
        -> [SettingsSearchEntry] {
        let query = words(text)
        guard !query.isEmpty else { return [] }
        let order = Dictionary(uniqueKeysWithValues: SettingsStore.Chapter.allCases.enumerated().map { ($1, $0) })
        var seen = Set<String>()
        return index
            .compactMap { indexed -> (SettingsSearchEntry, score: Int, tier: Int)? in
                guard let score = score(indexed, query: query) else { return nil }
                let named = query.allSatisfy { word in indexed.title.contains { $0.hasPrefix(word) } }
                return (indexed.entry, score, indexed.entry.tier(titleHoldsQuery: named))
            }
            .sorted { lhs, rhs in
                if lhs.tier != rhs.tier { return lhs.tier < rhs.tier }
                if lhs.score != rhs.score { return lhs.score > rhs.score }
                return (order[lhs.0.chapter] ?? 0) < (order[rhs.0.chapter] ?? 0)
            }
            .map(\.0)
            .filter { seen.insert($0.id).inserted }
            .prefix(limit)
            .map { $0 }
    }
}
