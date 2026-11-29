import JRBarUI
import AppKit
import JRBarCore

/// The palette's rows for everything past the menu bar. Each builder is
/// pure over plain values plus a struct of verbs, so what a row says
/// and which verbs it offers are tests; the wiring (`PaletteWiring`)
/// binds the verbs to the stores that already own each write — the
/// panel's answer path, the daemon's quiet, the Studio's scene,
/// the notch card's Control Center strip.

// MARK: - Agents: open asks and sessions

/// The session verbs, bound to `PanelStore` — the same guarded paths
/// the panel's own rows use, so the palette can never answer an ask
/// the panel would refuse.
struct AgentPaletteVerbs {
    var open: @MainActor (SessionRow) -> Void
    var approve: @MainActor (CoreAsk) -> Void
    var deny: @MainActor (CoreAsk) -> Void
    var snooze: @MainActor (SessionRow, Int) -> Void
    var copyPath: @MainActor (SessionRow) -> Void
    var reveal: @MainActor (SessionRow) -> Void
    var dismiss: @MainActor (SessionRow) -> Void
    var clear: @MainActor (SessionRow) -> Void
    /// A reply-kind ask's words, through the panel's `reply` — the same
    /// `answer_ask` with `reply_text`, pinned to the request.
    var reply: @MainActor (CoreAsk, String) -> Void = { _, _ in }
    /// The panel's half-typed reply for the ask, both ways, so a line
    /// started in the panel finishes here and the other way round.
    var replyDraft: @MainActor (CoreAsk) -> String = { _ in "" }
    var setReplyDraft: @MainActor (CoreAsk, String) -> Void = { _, _ in }
    /// Always allow, through the panel's `alwaysAllow` — offered only
    /// while the hook holds an ask that has a rule to remember.
    var alwaysAllow: @MainActor (CoreAsk) -> Void = { _ in }
    /// A held question's option: the answer itself for one single-pick
    /// question, one more pick otherwise (`PanelStore.pick`).
    var pick: @MainActor (String, CoreAskChoice, CoreAsk) -> Void = { _, _, _ in }
    /// The picks so far — shared with the panel, the notch and the Dock.
    var picks: @MainActor (CoreAsk) -> AskChoicePicks = { _ in AskChoicePicks() }
    /// Send Answers for a question with several parts.
    var sendPicks: @MainActor (CoreAsk) -> Void = { _ in }
}

enum AgentPaletteRows {
    static let approveChord = PaletteShortcut.secondary
    static let denyChord = PaletteShortcut.command("d")
    static let copyPathChord = PaletteShortcut.commandShift("c")
    static let revealChord = PaletteShortcut.commandShift("f")
    static let clearChord = PaletteShortcut(.delete, .command)

    /// Asks become urgent rows (Needs you); every other session is a
    /// row under Sessions. `rows` arrive in the panel's order — asks
    /// longest-waiting first — and keep it.
    @MainActor
    static func items(rows: [SessionRow], now: Date, verbs: AgentPaletteVerbs) -> [PaletteItem] {
        rows.map { row in
            if let ask = row.ask { return askItem(row: row, ask: ask, now: now, verbs: verbs) }
            return sessionItem(row: row, now: now, verbs: verbs)
        }
    }

    /// An open ask. Return opens the session — the one verb that is
    /// safe to fire without reading — and ⌘↩ answers: Approve (with
    /// Deny on ⌘D, the panel's own chords), or for an ask that wants
    /// words, Reply…, which opens the palette's field for them. Either
    /// appears only where the desk would send it (`AskVerbs`): not for a
    /// peer's row, not where the daemon says no answer can land, and not
    /// for an ask JR-Bar already answered, whose row says so instead.
    ///
    /// Where the agent's hook holds the ask, Always Allow joins them —
    /// in the action panel only, never on a chord — and a held question
    /// lists its options instead of Approve: one click answers a
    /// single-pick question; several parts pick with the palette up and
    /// then Send Answers. The row says what would run and marks a
    /// destructive command.
    @MainActor
    static func askItem(row: SessionRow, ask: CoreAsk, now: Date, verbs: AgentPaletteVerbs) -> PaletteItem {
        var actions = [PaletteAction(id: "open", title: "Open session", symbol: "macwindow") {
            verbs.open(row)
            return nil
        }]
        if !row.isRemote, ask.session?.isEmpty == false, AskVerbs.chooses(ask) {
            actions += choiceActions(ask: ask, verbs: verbs)
            actions += pathActions(row: row, verbs: verbs)
            actions.append(PaletteAction(id: "snooze", title: "Snooze 1 hour", symbol: "moon.zzz") {
                verbs.snooze(row, 3600)
                return nil
            })
            actions.append(snoozeFor(row: row, verbs: verbs))
            return askRow(row: row, ask: ask, now: now, actions: actions)
        }
        let approves = !row.isRemote && AskVerbs.approves(ask)
        let denies = !row.isRemote && AskVerbs.denies(ask, at: now)
        // A field is only worth opening where the words can land: the
        // panel's own reply row asks the same of the ask.
        if !row.isRemote, AskVerbs.replies(ask), ask.session?.isEmpty == false {
            actions.append(PaletteAction(
                id: "reply", title: "Reply…", symbol: "text.bubble", shortcut: approveChord,
                input: PaletteInput(
                    prompt: "Reply to \(row.label)…", submitTitle: "Send reply",
                    initial: { verbs.replyDraft(ask) },
                    onChange: { verbs.setReplyDraft(ask, $0) },
                    submit: { words in
                        verbs.reply(ask, words)
                        return nil
                    })))
        }
        if approves {
            actions.append(PaletteAction(id: "approve", title: "Approve", symbol: "checkmark.circle",
                                         shortcut: approveChord) {
                verbs.approve(ask)
                return nil
            })
        }
        if denies {
            actions.append(PaletteAction(id: "deny", title: "Deny", symbol: "xmark.circle",
                                         shortcut: denyChord, isDestructive: true) {
                verbs.deny(ask)
                return nil
            })
        }
        if approves, AskVerbs.alwaysAllows(ask, at: now) {
            // Its own verb, never a chord and never Return: remembering
            // a rule is a choice made by reading it in the action
            // panel, so "allow fix" finds the row but Return still
            // opens it.
            actions.append(PaletteAction(id: "always", title: "Always Allow", symbol: "checkmark.seal",
                                         promotable: false) {
                verbs.alwaysAllow(ask)
                return nil
            })
        }
        actions += pathActions(row: row, verbs: verbs)
        if !row.isRemote {
            actions.append(PaletteAction(id: "snooze", title: "Snooze 1 hour", symbol: "moon.zzz") {
                verbs.snooze(row, 3600)
                return nil
            })
            actions.append(snoozeFor(row: row, verbs: verbs))
        }
        return askRow(row: row, ask: ask, now: now, actions: actions)
    }

    /// The ask row around its verbs: who asks, what, what it would run,
    /// how long it has waited, and the destructive mark.
    @MainActor
    private static func askRow(row: SessionRow, ask: CoreAsk, now: Date, actions: [PaletteAction]) -> PaletteItem {
        // An ask JR-Bar already answered is not asking the person for
        // anything: the tag says so (it stays in the Needs you section,
        // which is the panel's own count and is not changed here).
        let decided = !row.isRemote ? ask.decidedLine : nil
        let first = decided == nil ? PaletteTag(text: "Needs you", tone: .attention) : PaletteTag(text: "Answered")
        var tags = [first]
        if ask.isDestructive { tags.append(PaletteTag(text: "Destructive", tone: .alert)) }
        if let age = PanelStore.elapsed(since: ask.openedAt.map { Date(timeIntervalSince1970: $0) } ?? row.since,
                                        now: now) {
            tags.append(PaletteTag(text: age))
        }
        let note: String?
        if row.isRemote {
            note = "Runs on \(row.remoteMachine ?? "another Mac") — answer it there"
        } else if let decided {
            note = decided
        } else if !ask.canAnswer, !AskVerbs.chooses(ask) {
            note = "Answer it in the session's own window"
        } else {
            note = ask.isDestructive ? AskRiskMark.help : nil
        }
        var summary = ask.summary ?? (ask.wantsTextReply ? "Wants a typed reply" : "Needs your answer")
        // A long-unanswered ask is still listed, with its age in words.
        if let stale = ask.staleLine(now: now) { summary = "\(stale) · \(summary)" }
        let preview = ask.previewLine
        return PaletteItem(
            id: "ask.\(row.id)", title: row.label,
            subtitle: askSubtitle(summary: summary, preview: preview),
            keywords: ["answer", "ask", row.style.name] + (ask.wantsTextReply ? ["reply"] : [])
                + (row.cwdTail.map { [$0] } ?? []) + (preview.map { [$0] } ?? []),
            icon: .provider(row.style.id), tags: tags, kind: "Ask", section: .needsYou,
            actions: actions, urgent: true, accessibilityNote: note)
    }

    /// The row's second line: what is asked, then what it would run. A
    /// single-line row cuts its tail, and the end of a command is the part
    /// that says what it does ("… && rm -rf ~"), so the summary gives way
    /// first and the command is cut in its middle, both ends kept.
    nonisolated static func askSubtitle(summary: String, preview: String?) -> String {
        guard let preview else { return summary }
        let said = summary.count > 40 ? String(summary.prefix(39)) + "…" : summary
        return "\(said) — \(middleClipped(preview, to: 72))"
    }

    nonisolated static func middleClipped(_ text: String, to limit: Int) -> String {
        guard text.count > limit, limit > 2 else { return text }
        let head = (limit - 1) / 2
        let tail = limit - 1 - head
        return String(text.prefix(head)) + "…" + String(text.suffix(tail))
    }

    /// A held question's verbs. Deny comes first so ⌘↩ lands on no
    /// option: an answer is always picked by name. One single-pick
    /// question: each option is its answer. Several parts, or a
    /// multi-select: each option is a pick made with the palette up,
    /// then Send Answers once every question has one.
    @MainActor
    static func choiceActions(ask: CoreAsk, verbs: AgentPaletteVerbs) -> [PaletteAction] {
        let choices = ask.decision?.choices ?? []
        var actions = [PaletteAction(id: "deny", title: "Deny", symbol: "xmark.circle",
                                     shortcut: denyChord, isDestructive: true) {
            verbs.deny(ask)
            return nil
        }]
        if choices.count == 1, let choice = choices.first, !choice.multi {
            for (index, label) in choice.options.enumerated() {
                actions.append(PaletteAction(id: "answer.\(index)", title: "Answer “\(label)”",
                                             symbol: "checkmark.bubble") {
                    verbs.pick(label, choice, ask)
                    return nil
                })
            }
            return actions
        }
        let picks = verbs.picks(ask)
        for (questionIndex, choice) in choices.enumerated() {
            let part = choice.header ?? choice.question
            for (index, label) in choice.options.enumerated() {
                let picked = picks.isPicked(label, in: choice)
                actions.append(PaletteAction(
                    id: "pick.\(questionIndex).\(index)",
                    title: "\(picked ? "Unpick" : "Pick") “\(label)” · \(part)",
                    symbol: picked ? "checkmark.circle.fill" : "circle", keepsOpen: true) {
                    verbs.pick(label, choice, ask)
                    return nil
                })
            }
        }
        if picks.isComplete(choices) {
            actions.append(PaletteAction(id: "sendAnswers", title: "Send Answers", symbol: "paperplane") {
                verbs.sendPicks(ask)
                return nil
            })
        }
        return actions
    }

    /// A session. Return opens it; the rest are the panel row's menu.
    @MainActor
    static func sessionItem(row: SessionRow, now: Date, verbs: AgentPaletteVerbs) -> PaletteItem {
        var actions = [PaletteAction(id: "open", title: "Open session", symbol: "macwindow") {
            verbs.open(row)
            return nil
        }]
        actions += pathActions(row: row, verbs: verbs)
        if !row.isRemote {
            if row.isSnoozed(now: now) {
                actions.append(PaletteAction(id: "unsnooze", title: "Unsnooze", symbol: "bell") {
                    verbs.snooze(row, 0)
                    return nil
                })
            } else {
                actions.append(PaletteAction(id: "snooze", title: "Snooze 1 hour", symbol: "moon.zzz") {
                    verbs.snooze(row, 3600)
                    return nil
                })
                actions.append(PaletteAction(id: "snoozeMorning", title: "Snooze Until Morning",
                                             symbol: "sunrise") {
                    verbs.snooze(row, PanelStore.secondsUntilMorning(from: now))
                    return nil
                })
                actions.append(snoozeFor(row: row, verbs: verbs))
            }
        }
        if row.activity.isClearable || row.stale {
            actions.append(PaletteAction(id: "clear", title: "Clear", symbol: "checkmark.circle.badge.xmark",
                                         shortcut: clearChord, isDestructive: true) {
                verbs.clear(row)
                return nil
            })
        }
        if row.isDismissible {
            let clearTaken = actions.contains { $0.shortcut == clearChord }
            actions.append(PaletteAction(id: "dismiss", title: "Dismiss Until It Speaks",
                                         symbol: "eye.slash",
                                         shortcut: clearTaken ? nil : clearChord, isDestructive: true) {
                verbs.dismiss(row)
                return nil
            })
        }
        var tags = [PaletteTag(text: row.activity == .waiting ? "Waiting" : row.activity.word,
                               tone: tone(for: row.activity))]
        if row.isSnoozed(now: now) { tags.append(PaletteTag(text: "Snoozed")) }
        if row.stale { tags.append(PaletteTag(text: "Stale")) }
        if let elapsed = row.elapsedText(now: now) { tags.append(PaletteTag(text: elapsed)) }
        var subtitle = row.activityFact ?? row.cwdTail
        if row.isRemote, let machine = row.remoteMachine { subtitle = "on \(machine)" }
        return PaletteItem(
            id: "session.\(row.id)", title: row.label, subtitle: subtitle,
            keywords: [row.style.name] + (row.cwdTail.map { [$0] } ?? []),
            icon: .provider(row.style.id), tags: tags, kind: "Session", section: .sessions,
            actions: actions)
    }

    /// Snooze for a length you type — "45m", "2h", "1:30" — past the
    /// hour and the morning the menu offers. The panel's own snooze
    /// runs it, and its toast is the HUD.
    @MainActor
    static func snoozeFor(row: SessionRow, verbs: AgentPaletteVerbs) -> PaletteAction {
        PaletteAction(id: "snoozeFor", title: "Snooze for…", symbol: "timer",
                      input: PaletteInput(
                        prompt: "Snooze \(row.label) for… 45m, 2h, 1:30", submitTitle: "Snooze",
                        accepts: { PaletteArguments.duration($0) != nil },
                        submit: { words in
                            if let seconds = PaletteArguments.duration(words) { verbs.snooze(row, seconds) }
                            return nil
                        }))
    }

    @MainActor
    private static func pathActions(row: SessionRow, verbs: AgentPaletteVerbs) -> [PaletteAction] {
        guard row.cwd?.isEmpty == false else { return [] }
        return [
            PaletteAction(id: "copyPath", title: "Copy path", symbol: "doc.on.doc",
                          shortcut: copyPathChord) {
                verbs.copyPath(row)
                return nil
            },
            PaletteAction(id: "reveal", title: "Reveal in Finder", symbol: "folder",
                          shortcut: revealChord) {
                verbs.reveal(row)
                return nil
            },
        ]
    }

    /// The roster-wide verbs the panel's footer holds, offered only when
    /// they would do something — and, while the daemon is away, one
    /// honest row saying so instead of an empty Sessions section.
    struct Commands {
        var live: Bool
        /// The panel header's connection line.
        var connection: String
        /// The app supervises the daemon, so a restart is ours to make.
        var canRestart: Bool
        var completed: Int
        /// Rows the standing undo would put back, while it stands.
        var undoable: Int?
    }

    struct CommandVerbs {
        var restart: @MainActor () -> Void
        var openPanel: @MainActor () -> Void
        var clearFinished: @MainActor () -> Void
        var undoClear: @MainActor () -> Void
    }

    @MainActor
    static func commandItems(_ state: Commands, verbs: CommandVerbs) -> [PaletteItem] {
        guard state.live else {
            var actions: [PaletteAction] = []
            if state.canRestart {
                actions.append(PaletteAction(id: "restart", title: "Restart Background service",
                                             symbol: "arrow.clockwise") {
                    verbs.restart()
                    return nil
                })
            }
            actions.append(PaletteAction(id: "panel", title: "Open JR-Bar Panel", symbol: "menubar.dock.rectangle") {
                verbs.openPanel()
                return nil
            })
            return [PaletteItem(
                id: "agents.offline", title: MonitorWords.label, subtitle: state.connection,
                keywords: ["daemon", "core", "restart", "sessions"],
                icon: .symbol("bolt.horizontal.circle.fill", .semantic(.failure)), kind: "JR-Bar", section: .sessions,
                actions: actions)]
        }
        var items: [PaletteItem] = []
        if state.completed > 0 {
            items.append(PaletteItem(
                id: "agents.clearFinished", title: "Clear Finished Sessions",
                subtitle: "\(state.completed) done, ended or stale",
                keywords: ["acknowledge", "tidy", "completed"],
                icon: .symbol("checkmark.circle.fill", .semantic(.done)), kind: "Command", section: .sessions,
                actions: [PaletteAction(id: "clear", title: "Clear Finished", symbol: "checkmark.circle") {
                    verbs.clearFinished()
                    return nil
                }]))
        }
        if let undoable = state.undoable {
            items.append(PaletteItem(
                id: "agents.undoClear", title: "Undo Clear",
                subtitle: undoable == 1 ? "Puts back the session just cleared"
                    : "Puts back the \(undoable) sessions just cleared",
                keywords: ["restore", "uncleared"],
                icon: .symbol("arrow.uturn.backward.circle.fill", .blue), kind: "Command", section: .sessions,
                actions: [PaletteAction(id: "undo", title: "Undo Clear", symbol: "arrow.uturn.backward") {
                    verbs.undoClear()
                    return nil
                }]))
        }
        return items
    }

    static func tone(for activity: SessionActivity) -> PaletteTag.Tone {
        switch activity {
        case .waiting: return .attention
        case .failed: return .alert
        case .done: return .positive
        case .working: return .accent
        case .ended, .idle: return .neutral
        }
    }
}

// MARK: - Quiet

struct QuietPaletteVerbs {
    /// `quiet {mode, seconds}` — the panel's preset, which remembers
    /// the mode for next time.
    var quiet: @MainActor (_ mode: String, _ seconds: Int) -> Void
    var end: @MainActor () -> Void
}

enum QuietPaletteRows {
    /// What each mode does, in the words the footer's help uses.
    static let modeLines: [String: String] = [
        "pause": "hides everything",
        "dim": "stills the lights",
        "mute": "stills the sounds",
        "asks_only": "lets only asks through",
        "dark": "turns the hardware off",
    ]

    /// The panel's presets — 30 minutes, an hour, four, until 08:00 —
    /// each running the remembered mode on Return, with every other
    /// mode one ⌘K away; plus End quiet while a quiet this palette or
    /// the panel set is running (a schedule's or Focus's is not ours to
    /// end).
    @MainActor
    static func items(mode: String, quietLabel: String?, quietIsOurs: Bool, now: Date,
                      verbs: QuietPaletteVerbs) -> [PaletteItem] {
        let toMorning = PanelStore.secondsUntilMorning(from: now)
        // Whole seconds toward 08:00 land a fraction short of it; the
        // label names the minute the quiet actually ends on.
        let morning = Date(timeIntervalSince1970:
            ((now.timeIntervalSince1970 + Double(toMorning)) / 60).rounded() * 60)
        let presets: [(id: String, label: String, seconds: Int)] =
            fixedPresets.map { ($0.id, PaletteArguments.durationLabel($0.seconds), $0.seconds) }
            + [("morning", PanelStore.morningLabel(verb: "Until", target: morning), toMorning)]
        let current = PanelStore.quietModes.first { $0.id == mode } ?? PanelStore.quietModes[0]
        var items: [PaletteItem] = []
        if let quietLabel, quietIsOurs {
            items.append(PaletteItem(
                id: "quiet.end", title: "End quiet", subtitle: quietLabel,
                keywords: ["resume", "unmute", "wake"],
                icon: .symbol("sun.max.fill", .yellow),
                tags: [PaletteTag(text: PanelStore.quietWord(mode), tone: .accent)],
                kind: "Quiet", section: .quiet,
                actions: [PaletteAction(id: "end", title: "End quiet", symbol: "sun.max") {
                    verbs.end()
                    return nil
                }]))
        }
        for preset in presets {
            let phrase = preset.id == "morning" ? preset.label : "for \(preset.label)"
            let title = preset.id == "morning" ? "Quiet \(preset.label)" : "Quiet for \(preset.label)"
            items.append(PaletteItem(
                id: "quiet.\(preset.id)", title: title,
                subtitle: "\(current.label) — \(modeLines[current.id] ?? "quiet")",
                keywords: ["dnd", "do not disturb", "pause", "mute", "silence", "snooze"],
                icon: .symbol("moon.zzz.fill", .purple), kind: "Quiet", section: .quiet,
                actions: modeActions(leading: current.id, phrase: phrase, seconds: preset.seconds, verbs: verbs)))
        }
        return items
    }

    /// The presets with a fixed length — their ids are what a typed
    /// length of the same size answers to.
    static let fixedPresets: [(id: String, seconds: Int)] = [
        ("30m", 30 * 60), ("1h", 60 * 60), ("4h", 4 * 60 * 60),
    ]

    /// Every mode for one length: `leading` first (Return), the rest one
    /// ⌘K away.
    @MainActor
    static func modeActions(leading: String, phrase: String, seconds: Int,
                            verbs: QuietPaletteVerbs) -> [PaletteAction] {
        let lead = PanelStore.quietModes.first { $0.id == leading } ?? PanelStore.quietModes[0]
        return ([lead] + PanelStore.quietModes.filter { $0.id != lead.id })
            .map { mode in
                PaletteAction(id: mode.id, title: "\(mode.label) \(phrase)", symbol: symbol(for: mode.id)) {
                    verbs.quiet(mode.id, seconds)
                    return nil
                }
            }
    }

    /// A quiet of a typed length — "quiet 45m", "dim for 2h", "mute
    /// 1:30". The named mode leads (the remembered one for "quiet"),
    /// the subtitle names the minute it ends, and a length a preset
    /// already has takes that preset's row and its habit.
    @MainActor
    static func typedItems(query: String, mode remembered: String, now: Date,
                           verbs: QuietPaletteVerbs) -> [PaletteItem] {
        guard let asked = PaletteArguments.quiet(query) else { return [] }
        let lead = PanelStore.quietModes.first { $0.id == (asked.mode ?? remembered) }
            ?? PanelStore.quietModes[0]
        let label = PaletteArguments.durationLabel(asked.seconds)
        let ends = PanelStore.clockTime(now.addingTimeInterval(TimeInterval(asked.seconds)))
        let preset = fixedPresets.first { $0.seconds == asked.seconds }
        return [PaletteItem(
            id: "quiet.\(preset?.id ?? "typed")", title: "Quiet for \(label)",
            subtitle: "\(lead.label) — \(modeLines[lead.id] ?? "quiet"), until \(ends)",
            icon: .symbol("moon.zzz.fill", .purple), kind: "Quiet", section: .quiet,
            actions: modeActions(leading: lead.id, phrase: "for \(label)", seconds: asked.seconds, verbs: verbs))]
    }

    static func symbol(for mode: String) -> String {
        switch mode {
        case "pause": return "pause.circle"
        case "dim": return "sun.min"
        case "mute": return "speaker.slash"
        case "asks_only": return "questionmark.bubble"
        case "dark": return "lightbulb.slash"
        default: return "moon"
        }
    }
}

// MARK: - Lights

struct LightsPaletteVerbs {
    var setScene: @MainActor (String) -> Void
    var setBrightness: @MainActor (Double) -> Void
    var setScreenBar: @MainActor (Bool) -> Void
}

enum LightsPaletteRows {
    /// The brightness steps the Brightness row offers.
    static let brightnessSteps: [Double] = [0.1, 0.25, 0.5, 0.75, 1]

    /// A row per scene (the live one tagged Current), a Brightness row
    /// that is only a menu of steps, and the Screen Bar's switch. Scene
    /// switches report in the HUD; the scene list is Lighting's own.
    @MainActor
    static func items(activeScene: String, brightness: Double?, screenBarShown: Bool,
                      verbs: LightsPaletteVerbs) -> [PaletteItem] {
        var items: [PaletteItem] = LightingPage.scenes.map { scene in
            let current = scene.value == activeScene
            return PaletteItem(
                id: "scene.\(scene.value)", title: "\(scene.label) Scene",
                subtitle: current ? "The lights' live scene" : nil,
                keywords: ["scene", "lights", "led", "strip"],
                icon: .symbol(symbol(forScene: scene.value), tint(forScene: scene.value)),
                tags: current ? [PaletteTag(text: "Current", tone: .accent)] : [],
                kind: "Scene", section: .lights,
                actions: [PaletteAction(id: "switch", title: "Switch Scene", symbol: "lightbulb") {
                    verbs.setScene(scene.value)
                    return "Scene: \(scene.label)"
                }])
        }
        if let brightness {
            items.append(PaletteItem(
                id: "lights.brightness", title: "LED Brightness",
                subtitle: "Now \(percent(brightness))",
                keywords: ["dim", "bright", "lights", "led"],
                icon: .symbol("sun.max.fill", .semantic(.neutral)), kind: "Lights", section: .lights,
                actions: brightnessSteps.map { step in
                    PaletteAction(id: "b\(Int(step * 100))", title: percent(step),
                                  symbol: step >= 0.75 ? "sun.max" : "sun.min") {
                        verbs.setBrightness(step)
                        return "Brightness \(percent(step))"
                    }
                },
                opensActions: true))
        }
        items.append(PaletteItem(
            id: "lights.screenBar", title: "Screen Bar",
            subtitle: "The light under the notch",
            keywords: ["band", "notch", "light"],
            icon: .symbol("rectangle.topthird.inset.filled", .blue),
            tags: [PaletteTag(text: screenBarShown ? "On" : "Off",
                              tone: screenBarShown ? .positive : .neutral)],
            kind: "Lights", section: .lights,
            actions: [PaletteAction(id: "toggle", title: screenBarShown ? "Hide Screen Bar" : "Show Screen Bar",
                                    symbol: screenBarShown ? "eye.slash" : "eye") {
                verbs.setScreenBar(!screenBarShown)
                return screenBarShown ? "Screen Bar hidden" : "Screen Bar shown"
            }]))
        return items
    }

    /// "brightness 40", "led 40%" — one row that sets exactly that,
    /// standing in for the Brightness menu while a strip or Dot is
    /// attached (`brightness` nil means none is, and nothing is offered).
    @MainActor
    static func typedItems(query: String, brightness: Double?, verbs: LightsPaletteVerbs) -> [PaletteItem] {
        guard let now = brightness, let asked = PaletteArguments.brightness(query) else { return [] }
        return [PaletteItem(
            id: "lights.brightness", title: "Set LED Brightness to \(percent(asked))",
            subtitle: "Now \(percent(now))",
            icon: .symbol(asked >= 0.75 ? "sun.max.fill" : "sun.min.fill", .semantic(.neutral)),
            kind: "Lights", section: .lights,
            actions: [PaletteAction(id: "set", title: "Set Brightness", symbol: "sun.max") {
                verbs.setBrightness(asked)
                return "Brightness \(percent(asked))"
            }])]
    }

    static func percent(_ value: Double) -> String { "\(Int((value * 100).rounded()))%" }

    static func symbol(forScene scene: String) -> String {
        switch scene {
        case "calm": return "leaf.fill"
        case "focus": return "scope"
        case "night": return "moon.stars.fill"
        case "demo": return "sparkles"
        case "travel": return "airplane"
        case "dnd": return "moon.fill"
        default: return "lightbulb.fill"
        }
    }

    static func tint(forScene scene: String) -> PaletteTint {
        switch scene {
        case "calm": return .teal
        case "focus": return .indigo
        case "night": return .purple
        case "demo": return .pink
        case "travel": return .blue
        default: return .gray
        }
    }
}

// MARK: - Why this light

struct WhyLightPaletteVerbs {
    /// The session the light is about, through the session rows' own
    /// open path.
    var openSession: @MainActor (String) -> Void
    var copy: @MainActor (String) -> Void
}

enum WhyLightPaletteRows {
    /// The panel's "Why this light" as a row: the headline says what the
    /// strip, the Dot and the Screen Bar are showing and for whom;
    /// Return raises that session when there is one; the explanation
    /// with its details copies as plain lines. Nothing to explain — no
    /// light on any surface — no row.
    @MainActor
    static func items(explanation: LightExplanation?, verbs: WhyLightPaletteVerbs) -> [PaletteItem] {
        guard let explanation else { return [] }
        var actions: [PaletteAction] = []
        if let session = explanation.session, !session.isEmpty {
            actions.append(PaletteAction(id: "open", title: "Open session", symbol: "macwindow") {
                verbs.openSession(session)
                return nil
            })
        }
        actions.append(PaletteAction(id: "copy", title: "Copy explanation", symbol: "doc.on.doc",
                                     shortcut: .commandShift("c")) {
            verbs.copy(text(of: explanation))
            return "Copied why this light"
        })
        return [PaletteItem(
            id: "lights.why", title: "Why this light", subtitle: explanation.headline,
            keywords: ["why", "explain", "led", "colour", "color", "strip", explanation.motion],
            icon: .symbol("questionmark.bubble.fill", tint(for: explanation.kind)),
            kind: "Lights", section: .lights, actions: actions)]
    }

    /// The headline, then a "label: value" line per detail.
    static func text(of explanation: LightExplanation) -> String {
        ([explanation.headline] + explanation.details.map { "\($0.label): \($0.value)" })
            .joined(separator: "\n")
    }

    static func tint(for kind: LightWhy) -> PaletteTint {
        switch kind {
        case .waiting, .escalation: return .semantic(.ask)
        case .failed: return .semantic(.failure)
        case .working: return .blue
        case .completed: return .semantic(.done)
        case .capacity, .battery: return .yellow
        case .quiet, .sleepDim, .idleDim: return .indigo
        case .calendar, .reminder: return .teal
        case .preview, .studio: return .pink
        case .idle, .unknown: return .gray
        }
    }
}

// MARK: - Control Center strip

enum ControlCenterPaletteRows {
    /// The strip's toggles as rows: live state as the tag (read back
    /// from the system, never the intent), the flip or the verb on
    /// Return, and the restart it causes said out loud.
    @MainActor
    static func items(isOn: [SystemToggle: Bool], applying: Set<SystemToggle>,
                      apply: @escaping @MainActor (SystemToggle) -> Void) -> [PaletteItem] {
        SystemToggle.allCases.map { toggle in
            let on = isOn[toggle]
            var tags: [PaletteTag] = []
            if applying.contains(toggle) {
                tags.append(PaletteTag(text: "Applying…"))
            } else if !toggle.isMomentary, let on {
                tags.append(PaletteTag(text: on ? "On" : "Off", tone: on ? .positive : .neutral))
            }
            let verb: String
            if toggle.isMomentary {
                verb = toggle == .lock ? "Lock" : "Start"
            } else if let on {
                verb = on ? "Turn Off" : "Turn On"
            } else {
                verb = "Toggle"
            }
            return PaletteItem(
                id: "system.\(toggle.rawValue)", title: title(of: toggle), subtitle: subtitle(of: toggle),
                keywords: keywords(of: toggle),
                icon: .symbol(toggle.symbol, tint(of: toggle)), tags: tags,
                kind: SurfaceWords.creatorMicro, section: .controlCenter,
                actions: [PaletteAction(id: "apply", title: verb, symbol: toggle.symbol) {
                    apply(toggle)
                    return confirmation(for: toggle, wasOn: on)
                }])
        }
    }

    /// Keep Awake for a typed length or until a typed time: "awake 45m",
    /// "keep awake for 2h", "awake until 6pm". The row says when it ends
    /// and that only the Mac is held: the display still sleeps unless
    /// Keep the display on is set.
    @MainActor
    static func typedItems(query: String, now: Date, calendar: Calendar = .current,
                           hold: @escaping @MainActor (Int) -> Void) -> [PaletteItem] {
        guard let asked = PaletteArguments.awake(query, now: now, calendar: calendar) else { return [] }
        let ends = PanelStore.clockTime(now.addingTimeInterval(TimeInterval(asked.seconds)))
        let title = asked.until == nil
            ? "Keep Awake for \(PaletteArguments.durationLabel(asked.seconds))"
            : "Keep Awake until \(ends)"
        let subtitle = asked.until == nil
            ? "The Mac stays awake until \(ends)"
            : "The Mac stays awake for \(PaletteArguments.durationLabel(asked.seconds / 60 * 60))"
        return [PaletteItem(
            id: "system.keepAwake.typed", title: title, subtitle: subtitle,
            icon: .symbol(SystemToggle.keepAwake.symbol, tint(of: .keepAwake)),
            kind: "Keep Awake", section: .controlCenter,
            actions: [PaletteAction(id: "hold", title: "Start", symbol: SystemToggle.keepAwake.symbol) {
                hold(asked.seconds)
                return "Awake until \(ends)"
            }])]
    }

    /// The HUD's line. In-process flips (keep awake, mute) are true the
    /// moment they return; a shell-backed one is still settling, so it
    /// says so rather than claiming the result.
    static func confirmation(for toggle: SystemToggle, wasOn: Bool?) -> String? {
        let name = title(of: toggle)
        switch toggle {
        case .lock, .screenSaver:
            return nil
        case .keepAwake, .mute:
            guard let wasOn else { return nil }
            return "\(name) \(wasOn ? "off" : "on")"
        default:
            guard let wasOn else { return "Switching \(name)" }
            return "Turning \(name) \(wasOn ? "off" : "on")"
        }
    }

    static func title(of toggle: SystemToggle) -> String {
        switch toggle {
        case .keepAwake: return "Keep Awake"
        case .darkMode: return "Dark mode"
        case .desktopIcons: return "Desktop icons"
        case .hiddenFiles: return "Hidden files"
        case .mute: return "Mute sound"
        case .screenSaver: return "Start screen saver"
        case .lock: return "Lock screen"
        case .dockAutoHide: return "Dock auto-hide"
        case .micMute: return "Mute microphone"
        case .eject: return "Eject disks"
        case .sleep: return "Sleep now"
        }
    }

    static func subtitle(of toggle: SystemToggle) -> String? {
        if toggle == .lock { return "Sleeps the display — it locks where a password is set" }
        return toggle.restarts.map { "Restarts \($0)" }
    }

    static func keywords(of toggle: SystemToggle) -> [String] {
        switch toggle {
        case .keepAwake: return ["caffeinate", "amphetamine", "no sleep", "awake"]
        case .darkMode: return ["appearance", "theme", "light mode"]
        case .desktopIcons: return ["finder", "clean desktop"]
        case .hiddenFiles: return ["dotfiles", "finder", "show hidden files"]
        case .mute: return ["sound", "volume", "audio", "silence"]
        case .screenSaver: return ["saver"]
        case .lock: return ["sleep", "display", "away"]
        case .dockAutoHide: return ["dock", "autohide", "hide dock"]
        case .micMute: return ["microphone", "mic", "input", "call", "meeting"]
        case .eject: return ["disks", "volumes", "drive", "usb", "unmount"]
        case .sleep: return ["sleep", "suspend", "rest", "night"]
        }
    }

    static func tint(of toggle: SystemToggle) -> PaletteTint {
        switch toggle {
        case .keepAwake: return .brown
        case .darkMode: return .indigo
        case .desktopIcons: return .teal
        case .hiddenFiles: return .gray
        case .mute: return .semantic(.failure)
        case .screenSaver: return .purple
        case .lock: return .gray
        case .dockAutoHide: return .blue
        case .micMute: return .semantic(.neutral)
        case .eject: return .gray
        case .sleep: return .indigo
        }
    }
}

// MARK: - Usage

enum UsagePaletteRows {
    /// One row per metered provider: the headline window's percent as
    /// the tag (amber from 75 %, red from 90 %), the window and reset
    /// as the subtitle (a broken source's fix once the reset is past), a
    /// live vendor incident said out loud. Return opens the Usage Center
    /// on that provider's card.
    @MainActor
    static func items(usage: [CoreProviderUsage], now: Date,
                      open: @escaping @MainActor (String) -> Void) -> [PaletteItem] {
        usage.compactMap { provider in
            guard let window = provider.headlineWindow else { return nil }
            let style = ProviderStyle.style(for: provider.id)
            var subtitle = window.shortName
            if let countdown = UsageCenterStore.resetText(window, of: provider, now: now) {
                subtitle += " · \(countdown)"
            }
            if let account = provider.instance, !account.isEmpty { subtitle += " · \(account)" }
            var tags: [PaletteTag] = []
            if let pct = window.usedPct {
                tags.append(PaletteTag(text: UsageNumber.used(pct),
                                       tone: pct >= 99.95 ? .alert : pct >= 75 ? .warning : .neutral))
            }
            if provider.incident?.isEmpty == false {
                tags.append(PaletteTag(text: "Incident", tone: .attention))
            }
            return PaletteItem(
                id: "usage.\(provider.identity)", title: "\(style.name) Usage", subtitle: subtitle,
                keywords: ["quota", "limit", "usage", provider.id],
                icon: .provider(provider.id), tags: tags, kind: "Usage", section: .usage,
                actions: [PaletteAction(id: "open", title: "Open in Usage Center", symbol: "chart.bar") {
                    open(provider.id)
                    return nil
                }])
        }
    }
}

// MARK: - Aquarium

struct AquariumPaletteVerbs {
    /// A pellet round for every fish; the line the HUD shows.
    var feed: @MainActor () -> String?
    var setOpen: @MainActor (Bool) -> Void
}

enum AquariumPaletteRows {
    /// Feed the tank while there is a fish to feed — the game's own
    /// daily cap still decides what counts — and the tank's switch.
    @MainActor
    static func items(fishCount: Int, isOn: Bool, verbs: AquariumPaletteVerbs) -> [PaletteItem] {
        var items: [PaletteItem] = []
        if fishCount > 0 {
            items.append(PaletteItem(
                id: "aquarium.feed", title: "Feed the tank",
                subtitle: "A pellet for \(fishCount == 1 ? "the one fish" : "each of \(fishCount) fish")",
                keywords: ["aquarium", "fish", "food", "pellet"],
                icon: .symbol("fish.fill", .teal), kind: "Aquarium", section: .toys,
                actions: [PaletteAction(id: "feed", title: "Feed", symbol: "drop.fill") {
                    verbs.feed()
                }]))
        }
        var windowActions: [PaletteAction] = []
        if isOn {
            windowActions.append(PaletteAction(id: "show", title: "Show Aquarium", symbol: "macwindow") {
                verbs.setOpen(true)
                return nil
            })
        }
        windowActions.append(PaletteAction(id: "toggle", title: isOn ? "Turn Aquarium off" : "Show Aquarium",
                                           symbol: isOn ? "xmark.circle" : "macwindow") {
            verbs.setOpen(!isOn)
            return nil
        })
        items.append(PaletteItem(
            id: "aquarium.window", title: "Aquarium",
            subtitle: "Every session is a fish",
            keywords: ["tank", "fish"],
            icon: .symbol("water.waves", .blue),
            tags: [PaletteTag(text: isOn ? "On" : "Off", tone: isOn ? .positive : .neutral)],
            kind: "Toy", section: .toys,
            actions: windowActions))
        return items
    }
}

// MARK: - Confetti

struct ConfettiPaletteVerbs {
    /// One burst now — the Toys card's Test burst, an explicit ask, so
    /// it fires whether or not the automatic bursts are on.
    var fire: @MainActor () -> Void
    /// The toy's own switch: bursts on JR-Bar's triggers.
    var setAutomatic: @MainActor (Bool) -> Void
}

enum ConfettiPaletteRows {
    /// Raycast's Confetti command: Return fires a burst on every screen;
    /// ⌘↩ flips the automatic bursts, which the row names rather than
    /// tagging, so an Off never reads as "this row does nothing".
    @MainActor
    static func items(automatic: Bool, verbs: ConfettiPaletteVerbs) -> [PaletteItem] {
        [PaletteItem(
            id: "toys.confetti", title: "Confetti", subtitle: "A burst on every screen",
            keywords: ["celebrate", "party", "tada", "burst", "popper"],
            icon: .symbol("party.popper.fill", .pink), kind: "Toy", section: .toys,
            actions: [
                PaletteAction(id: "fire", title: "Fire confetti", symbol: "party.popper") {
                    verbs.fire()
                    return nil
                },
                PaletteAction(id: "automatic",
                              title: automatic ? "Turn Off Automatic Bursts" : "Turn On Automatic Bursts",
                              symbol: automatic ? "pause.circle" : "sparkles") {
                    verbs.setAutomatic(!automatic)
                    return automatic ? "Automatic confetti off" : "Automatic confetti on"
                },
            ])]
    }
}

// MARK: - Notch Buddy and Fold

struct BuddyPaletteVerbs {
    var pet: @MainActor () -> Void
    var floatFree: @MainActor () -> Void
    var dock: @MainActor () -> Void
    var setOn: @MainActor (Bool) -> Void
}

enum ToyPaletteRows {
    /// The buddy: pet it, let it float or send it back under the notch,
    /// and its switch. A buddy that is off offers only the switch.
    @MainActor
    static func buddy(isOn: Bool, isFree: Bool, verbs: BuddyPaletteVerbs) -> [PaletteItem] {
        var actions: [PaletteAction] = []
        if isOn {
            actions.append(PaletteAction(id: "pet", title: "Pet the Buddy", symbol: "hand.tap") {
                verbs.pet()
                return nil
            })
            actions.append(isFree
                ? PaletteAction(id: "dock", title: "Dock at the Notch", symbol: "arrow.up.to.line") {
                    verbs.dock()
                    return "Buddy docked at the notch"
                }
                : PaletteAction(id: "float", title: "Let It Float", symbol: "arrow.up.and.down.and.arrow.left.and.right") {
                    verbs.floatFree()
                    return "Buddy is floating: drag it anywhere"
                })
        }
        actions.append(PaletteAction(id: "toggle", title: isOn ? "Turn Notch Buddy Off" : "Turn Notch Buddy On",
                                     symbol: isOn ? "xmark.circle" : "face.smiling") {
            verbs.setOn(!isOn)
            return isOn ? "Notch Buddy off" : "Notch Buddy on"
        })
        return [PaletteItem(
            id: "toys.buddy", title: "Notch Buddy",
            subtitle: isOn ? (isFree ? "Floating on the desktop" : "Under the notch") : "A creature that lives by your agents",
            keywords: ["pet", "creature", "companion", "tamagotchi", "float", "dock"],
            icon: .symbol("face.smiling.inverse", .yellow),
            tags: [PaletteTag(text: isOn ? "On" : "Off", tone: isOn ? .positive : .neutral)],
            kind: "Toy", section: .toys, actions: actions)]
    }

    /// Fold's demo: the scripted close and reopen, the card's Try it.
    /// Only while the toy is on, since the demo needs its capture.
    @MainActor
    static func fold(isOn: Bool, tryIt: @escaping @MainActor () -> Void) -> [PaletteItem] {
        guard isOn else { return [] }
        return [PaletteItem(
            id: "toys.fold", title: "Fold", subtitle: "Fold the desktop once, without touching the lid",
            keywords: ["lid", "duo", "hinge", "demo", "try"],
            icon: .symbol("laptopcomputer", .indigo), kind: "Toy", section: .toys,
            actions: [PaletteAction(id: "try", title: "Try It", symbol: "play.fill") {
                tryIt()
                return nil
            }])]
    }
}

// MARK: - Open (windows) and Settings

/// The windows the palette can raise.
struct PaletteWindowVerbs {
    var overview: @MainActor () -> Void
    var usageCenter: @MainActor () -> Void
    var history: @MainActor () -> Void
    var effects: @MainActor () -> Void
    var deck: @MainActor () -> Void
    var replay: @MainActor () -> Void
    var panel: @MainActor () -> Void
    var checkForUpdates: @MainActor () -> Void
    var settings: @MainActor (SettingsStore.Chapter) -> Void
    var whatsNew: @MainActor () -> Void = {}
}

enum WindowPaletteRows {
    @MainActor
    static func items(verbs: PaletteWindowVerbs) -> [PaletteItem] {
        // A window JR-Bar's own menu already has a chord for shows it,
        // and the chord works from the palette too.
        func window(_ id: String, _ title: String, _ subtitle: String?, _ symbol: String, _ tint: PaletteTint,
                    keywords: [String] = [], chord: PaletteShortcut? = nil,
                    run: @escaping @MainActor () -> Void) -> PaletteItem {
            PaletteItem(id: "open.\(id)", title: title, subtitle: subtitle, keywords: keywords,
                        icon: .symbol(symbol, tint),
                        tags: chord.map { [PaletteTag(text: $0.display)] } ?? [],
                        kind: "Window", section: .open,
                        actions: [PaletteAction(id: "open", title: "Open", symbol: "macwindow") {
                            run()
                            return nil
                        }])
        }
        var items = [
            window("panel", "JR-Bar Panel", "Sessions, asks and the lights at a glance",
                   "menubar.dock.rectangle", .blue, keywords: ["dropdown", "menu"], run: verbs.panel),
            window("overview", SurfaceWords.agents, "Every session, scoped and searchable",
                   "square.grid.2x2.fill", .indigo, keywords: ["roster", "sessions", "overview", "agent overview"], chord: .command("o"),
                   run: verbs.overview),
            window("usage", SurfaceWords.usageCenter, "Quotas, pace and history for every provider",
                   "chart.bar.fill", .semantic(.done), keywords: ["quota", "limits", "cost"], chord: .command("u"),
                   run: verbs.usageCenter),
            window("history", SurfaceWords.history, "What your agents did, newest first",
                   "clock.arrow.circlepath", .semantic(.neutral), keywords: ["log", "events"], chord: .command("y"),
                   run: verbs.history),
            window("effects", SurfaceWords.studio, "Light effects, scenes and assignments",
                   "wand.and.stars", .pink, keywords: ["leds", "animations", "lights", "effect studio", "lights studio"], run: verbs.effects),
            window("deck", SurfaceWords.creatorMicro, "Keys and rail",
                   "keyboard.fill", .purple, keywords: ["deck", "creator micro", "control center", "rail", "keys"], run: verbs.deck),
            window("replay", "Event Replay", "The journaled events, read-only",
                   "play.rectangle.fill", .teal, keywords: ["events", "journal"], run: verbs.replay),
        ]
        items.append(window("whatsNew", SurfaceWords.whatsNew, "What changed in this release of JR-Bar",
                            "sparkles", .yellow,
                            keywords: ["whats new", "release notes", "changelog", "new features", "tour"],
                            run: verbs.whatsNew))
        items.append(PaletteItem(
            id: "open.updates", title: "Check for updates…", icon: .symbol("arrow.down.circle.fill", .blue),
            kind: "Command", section: .open,
            actions: [PaletteAction(id: "check", title: "Check", symbol: "arrow.down.circle") {
                verbs.checkForUpdates()
                return nil
            }]))
        return items
    }

    /// One row per Settings page, with the words people search for.
    @MainActor
    static func settingsItems(open: @escaping @MainActor (SettingsStore.Chapter) -> Void) -> [PaletteItem] {
        SettingsStore.Chapter.allCases.map { page in
            PaletteItem(
                id: "settings.\(page.rawValue)", title: "\(page.title) Settings",
                keywords: settingsKeywords(page) + ["preferences"],
                icon: .symbol(page.symbol, settingsTint(page)),
                tags: page == .general ? [PaletteTag(text: PaletteShortcut.command(",").display)] : [],
                kind: SurfaceWords.settings, section: .settings,
                actions: [PaletteAction(id: "open", title: "Open settings", symbol: "gearshape") {
                    open(page)
                    return nil
                }])
        }
    }

    static func settingsKeywords(_ page: SettingsStore.Chapter) -> [String] {
        switch page {
        case .general: return ["hotkey", "login", "updates", "icon", "menu bar icon"]
        case .agents: return ["hooks", "providers", "claude", "codex"]
        case .usage: return ["quota", "graphs", "providers", "accounts"]
        case .devices: return ["screen bar", "sidepulse", "leds", "strip", "dot", "calibrate"]
        case .utilities: return ["menu bar", "dock", "hide icons"]
        case .lighting: return ["colours", "colors", "scenes", "effects"]
        case .toys: return ["notch", "fold", "aquarium", "confetti", "buddy"]
        case .notifications: return ["focus", "banners", "sounds", "escalation", "quiet hours"]
        case .remote: return ["peers", "mirror", "network", "other mac"]
        case .advanced: return ["debug", "reset", "logs", "diagnostics"]
        case .shortcuts: return ["hotkeys", "keyboard", "shortcut", "recorder", "chords"]
        case .sounds: return ["sound", "chime", "alert", "audio", "silence"]
        case .notch: return ["notch", "shelf"]
        case .privacy: return ["privacy", "permissions", "transcripts"]
        case .integrations: return ["t3", "compatibility"]
        }
    }

    static func settingsTint(_ page: SettingsStore.Chapter) -> PaletteTint {
        switch page {
        case .general, .advanced: return .gray
        case .agents: return .blue
        case .usage: return .semantic(.done)
        case .devices: return .semantic(.neutral)
        case .utilities: return .indigo
        case .lighting, .toys: return .pink
        case .notifications: return .semantic(.failure)
        case .remote: return .teal
        case .shortcuts: return .yellow
        case .sounds: return .mint
        case .notch, .privacy, .integrations: return .gray
        }
    }
}
