import JRBarCore

/// What the Settings menus offer for the settings with fixed values. Each list
/// holds every value the background service accepts, so a saved choice always
/// shows. `SettingPickerValuesTests` compares them.
enum SettingChoices {
    typealias Choice = (value: String, label: String)

    /// Quiet hours and Do Not Disturb, from the most to the least let through.
    static let quiet: [Choice] = [
        ("dim", "Dim the lights"),
        ("pause", "Only urgent"),
        ("asks_only", "Only what needs you"),
        ("mute", "No sound or banners"),
        ("dark", "Lights off"),
    ]

    /// What still comes through in one quiet mode.
    static func quietDetail(_ mode: String) -> String? {
        switch mode {
        case "dim": "Lights dim and sounds stop. Banners still show."
        case "pause": "An agent that needs you, a failure or a low battery."
        case "asks_only": "An agent that needs you, and nothing else."
        case "mute": "The lights stay on."
        case "dark": "No lights, sound or banners."
        default: nil
        }
    }

    /// Whether quiet hours or Do Not Disturb uses the "Dim to" level.
    @MainActor static func dims(_ settings: SettingsValues) -> Bool {
        settings.bool("dnd_schedule_enabled") == true && settings.string("dnd_schedule_mode") == "dim"
            || settings.bool("focus_sync_enabled") == true && settings.string("dnd_focus_mode") == "dim"
    }

    static let escalation: [Choice] = [
        ("light", "Light only"), ("menu_bar", "Menu bar"), ("chime", "Chime"), ("takeover", "Take over"),
    ]
    static let leadWith: [Choice] = [
        ("tokens", "Tokens"), ("cost", "Cost"), ("sessions", "Agents"), ("percent", "Quota"),
    ]
    static let runOutTime: [Choice] = [("time_left", "Time left"), ("clock", "Clock time")]
    static let graphDays: [(value: Int, label: String)] = [
        (7, "7 days"), (30, "30 days"), (90, "90 days"), (365, "A year"),
    ]
    static let closedLid: [Choice] = [("never", "Never"), ("agents", "While agents work"), ("always", "Always")]
    static let dashboardPrivacy: [Choice] = [
        ("full", "Show project names"), ("no_titles", "Hide project names"), ("counts_only", "Counts only"),
    ]
}
