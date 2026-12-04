import Foundation

/// A dot path into the settings document: `colors.agent_colors.claude`,
/// `devices.0.brightness`. Integer segments index arrays. This is the
/// `path` argument of `set_setting`, and the shape the mock daemon writes.
public struct SettingsPath: Hashable, Sendable, CustomStringConvertible, ExpressibleByStringLiteral {
    public enum Segment: Hashable, Sendable {
        case key(String)
        case index(Int)
    }

    public let segments: [Segment]

    public init(_ text: String) {
        segments = text.split(separator: ".", omittingEmptySubsequences: true).map { piece in
            if let index = Int(piece), piece.first?.isNumber == true { return .index(index) }
            return .key(String(piece))
        }
    }

    public init(stringLiteral value: String) { self.init(value) }

    public init(segments: [Segment]) { self.segments = segments }

    public var description: String {
        segments.map { segment in
            switch segment {
            case .key(let key): return key
            case .index(let index): return String(index)
            }
        }.joined(separator: ".")
    }
}

/// The daemon's settings document with typed, path-addressed reads and a
/// pure `replacing` write, so the app can overlay optimistic edits without
/// keeping a copy of its own schema. Absent or wrongly typed values read as
/// `nil`; the views turn that into "not provided by core".
public struct SettingsDocument: Hashable, Sendable {
    public var root: JSONValue

    public init(_ root: JSONValue = .object([:])) { self.root = root }

    public func value(at path: SettingsPath) -> JSONValue? {
        var current = root
        for segment in path.segments {
            switch segment {
            case .key(let key):
                guard let next = current[key] else { return nil }
                current = next
            case .index(let index):
                guard let next = current[index] else { return nil }
                current = next
            }
        }
        return current
    }

    /// True when the path resolves to any value, including JSON null
    /// (an explicit "unset" such as `screen_bar_gap_width: null`).
    public func contains(_ path: SettingsPath) -> Bool { value(at: path) != nil }

    public func bool(_ path: SettingsPath) -> Bool? { value(at: path)?.boolValue }
    public func double(_ path: SettingsPath) -> Double? { value(at: path)?.doubleValue }
    public func int(_ path: SettingsPath) -> Int? { value(at: path)?.intValue }
    public func string(_ path: SettingsPath) -> String? { value(at: path)?.stringValue }
    public func strings(_ path: SettingsPath) -> [String]? { value(at: path)?.arrayValue?.compactMap(\.stringValue) }
    public func object(_ path: SettingsPath) -> [String: JSONValue]? { value(at: path)?.objectValue }
    public func array(_ path: SettingsPath) -> [JSONValue]? { value(at: path)?.arrayValue }

    /// A copy with `value` at `path`, creating intermediate objects; an
    /// array index past the end is refused (the document stays as it was).
    public func replacing(_ path: SettingsPath, with value: JSONValue) -> SettingsDocument {
        SettingsDocument(Self.set(value, in: root, segments: path.segments[...]))
    }

    private static func set(_ value: JSONValue, in node: JSONValue, segments: ArraySlice<SettingsPath.Segment>) -> JSONValue {
        guard let head = segments.first else { return value }
        let rest = segments.dropFirst()
        switch head {
        case .key(let key):
            var members = node.objectValue ?? [:]
            members[key] = set(value, in: members[key] ?? .object([:]), segments: rest)
            return .object(members)
        case .index(let index):
            guard var items = node.arrayValue, items.indices.contains(index) else { return node }
            items[index] = set(value, in: items[index], segments: rest)
            return .array(items)
        }
    }

    // MARK: Devices

    /// `devices[]` entries, as (index, object); a device that is not an
    /// object is skipped rather than crashing the page.
    public var deviceEntries: [(index: Int, id: String, entry: [String: JSONValue])] {
        guard let devices = array("devices") else { return [] }
        return devices.enumerated().compactMap { index, item in
            guard let object = item.objectValue else { return nil }
            let id = object["id"]?.stringValue ?? "device-\(index)"
            return (index, id, object)
        }
    }

    // MARK: Provider colours

    /// `colors.agent_colors.<provider>` as a canonical `#RRGGBB` string,
    /// nil when the key is absent or holds a malformed value — the
    /// surfaces that take an accent all check this rather than parsing
    /// the hex themselves.
    public func agentColorHex(_ provider: String) -> String? {
        string(SettingsPath("colors.agent_colors.\(provider)")).flatMap(normalizedColorHex)
    }
}

/// `#RRGGBB` or `RRGGBB` → canonical `#RRGGBB`; nil for anything else.
/// Same grammar `NSColor(hex:)` accepts, so a string that passes here
/// parses there.
public func normalizedColorHex(_ text: String) -> String? {
    var trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.hasPrefix("#") { trimmed.removeFirst() }
    guard trimmed.count == 6, UInt32(trimmed, radix: 16) != nil else { return nil }
    return "#" + trimmed.uppercased()
}

// MARK: - Key catalogue

/// Every setting the Settings window can read or write, by page. Paths are
/// the Python `AgentMonitorSettings` document keys (see
/// `src/jrbar/settings.py`); a row whose key the daemon's document
/// does not carry is shown disabled (`isProvided`).
public struct SettingsKey: Hashable, Sendable, Identifiable {
    public enum Page: String, CaseIterable, Sendable {
        case general, agents, usage, devices, lighting, notifications, remote, advanced
    }

    public enum Kind: Sendable, Hashable {
        case bool, number, string, stringList, numberList, object, nullableNumber, nullableString
    }

    public let page: Page
    /// A document path. `devices[]` stands for every element of the
    /// `devices` array (the page addresses one by index at runtime).
    public let path: String
    public let kind: Kind

    public var id: String { path }

    public init(_ page: Page, _ path: String, _ kind: Kind) {
        self.page = page
        self.path = path
        self.kind = kind
    }

    public static let providers = ["claude", "codex", "gemini", "pi", "grok", "devin", "opencode", "openclaw", "antigravity", "cursor", "hermes", "kiro"]
    /// `transcript_monitoring.*` (schema 3 added gemini and pi).
    public static let transcriptProviders = ["claude", "codex", "gemini", "pi"]
    public static let fadeModes = ["working", "ask", "idle"]
    /// `colors.MODE_COLOR_KEYS`. Five since 2026-09-10: `error` was added
    /// because FAILED rendered in the `ask` slot, so "it broke" and "it
    /// needs you" were the same light on every surface. `error` is
    /// deliberately NOT in `fadeModes` -- it shares the ask's pulse range,
    /// only the colour is its own (`colors._STATE_TO_FADE_MODE_KEY`).
    public static let modes = ["idle", "working", "done", "ask", "error"]

    public static let all: [SettingsKey] = {
        var keys: [SettingsKey] = [
            // General
            SettingsKey(.general, "menu_bar_icon_style", .string),
            SettingsKey(.devices, "global_brightness_scale", .number),
            // Agents
            SettingsKey(.agents, "subagent_asks_alert", .bool),
            SettingsKey(.agents, "ask_stale_after_hours", .number),
            SettingsKey(.agents, "ask_expire_after_days", .number),
            SettingsKey(.agents, "session_open_preferences", .object),
            // "Update available" for the agent CLIs (registry.npmjs.org): a
            // request that leaves the Mac, so off until turned on.
            SettingsKey(.agents, "provider_update_checks_enabled", .bool),
            // Usage
            SettingsKey(.usage, "usage_graph_providers", .stringList),
            SettingsKey(.usage, "usage_display_mode", .string),
            SettingsKey(.usage, "usage_run_out_style", .string),
            SettingsKey(.usage, "usage_graph_days", .number),
            SettingsKey(.usage, "claude_plan_limits_enabled", .bool),
            SettingsKey(.usage, "claude_plan_limits_consent_version", .number),
            SettingsKey(.usage, "quota_alerts_enabled", .bool),
            SettingsKey(.usage, "quota_alert_thresholds", .numberList),
            SettingsKey(.usage, "token_history_enabled", .bool),
            SettingsKey(.usage, "capacity_history_enabled", .bool),
            SettingsKey(.usage, "capacity_history_retention_days", .number),
            // Usage hooks' master switch; the rules are the person's own
            // work and stay out of a page reset (lane oss).
            SettingsKey(.usage, "usage_hooks.enabled", .bool),
            // The provider status pages (status.anthropic.com and two more):
            // a request that leaves the Mac, so off until turned on.
            SettingsKey(.usage, "provider_status_feeds_enabled", .bool),
            // Devices & Screen Bar
            SettingsKey(.devices, "devices[].led_display", .string),
            SettingsKey(.devices, "devices[].brightness", .number),
            SettingsKey(.devices, "devices[].auto_brightness_enabled", .bool),
            SettingsKey(.devices, "devices[].enabled", .bool),
            SettingsKey(.devices, "devices[].provider_pin", .nullableString),
            SettingsKey(.devices, "devices[].signal_policy", .nullableString),
            SettingsKey(.devices, "devices[].red_gain", .number),
            SettingsKey(.devices, "devices[].green_gain", .number),
            SettingsKey(.devices, "devices[].blue_gain", .number),
            SettingsKey(.devices, "devices[].resting_glow", .number),
            SettingsKey(.devices, "devices_linked", .bool),
            SettingsKey(.devices, "linked_dot_scale", .number),
            SettingsKey(.devices, "dot_role", .string),
            SettingsKey(.devices, "dot_role_include_completions", .bool),
            // The linked Dot's timing (jrbar.linked_sync).
            SettingsKey(.devices, "linked_follow_brightness", .bool),
            SettingsKey(.devices, "dot_extend_style", .string),
            SettingsKey(.devices, "dot_extend_side", .string),
            SettingsKey(.devices, "linked_dot_phase_trim_ms", .number),
            SettingsKey(.devices, "linked_dot_clock_correction", .bool),
            SettingsKey(.devices, "linked_sync_tolerance_ms", .number),
            SettingsKey(.devices, "virtual_status_device_enabled", .bool),
            SettingsKey(.devices, "screen_bar_follow_alcove", .bool),
            SettingsKey(.devices, "screen_bar_show_in_full_screen", .bool),
            SettingsKey(.devices, "link_screen_bar_to_hardware", .bool),
            SettingsKey(.devices, "screen_bar_phase_offset_ms", .number),
            SettingsKey(.devices, "screen_bar_gap_width", .nullableNumber),
            SettingsKey(.devices, "screen_bar_wing_length", .nullableNumber),
            SettingsKey(.devices, "screen_bar_notch_wings", .bool),
            SettingsKey(.devices, "screen_bar_notch_profile", .string),
            SettingsKey(.devices, "screen_bar_notch_corner", .number),
            SettingsKey(.devices, "screen_bar_min_glow", .number),
            SettingsKey(.devices, "screen_bar_hidden_apps", .stringList),
            // Lighting
            SettingsKey(.lighting, "colors.blend_mode", .string),
            SettingsKey(.lighting, "colors.cycle_speed_seconds", .number),
            SettingsKey(.lighting, "colors.done_celebration_enabled", .bool),
            SettingsKey(.lighting, "idle_dim_enabled", .bool),
            SettingsKey(.lighting, "idle_dim_after_minutes", .number),
            SettingsKey(.lighting, "idle_dim_fraction", .number),
            SettingsKey(.lighting, "sleep_dim_enabled", .bool),
            SettingsKey(.lighting, "sleep_dim_fraction", .number),
            SettingsKey(.lighting, "idle_auto_off_enabled", .bool),
            SettingsKey(.lighting, "idle_auto_off_after_minutes", .number),
            SettingsKey(.lighting, "active_scene", .string),
            // The installed Scene pack whose policy rows override the
            // built-in scene's; null is "built-in policies". Written from
            // Effect Studio's pack rows, read here for the scene caption.
            SettingsKey(.lighting, "active_scene_pack", .nullableString),
            // Opt-in ambient cues: one dim drifting pixel while nothing
            // else owns the strip, and a finite cue when the exact
            // completion count crosses a milestone.
            SettingsKey(.lighting, "rainstick_idle_enabled", .bool),
            SettingsKey(.lighting, "milestone_odometer_enabled", .bool),
            SettingsKey(.lighting, "auto_dim.mode", .string),
            SettingsKey(.lighting, "auto_dim.schedule.start_minutes", .number),
            SettingsKey(.lighting, "auto_dim.schedule.end_minutes", .number),
            SettingsKey(.lighting, "auto_dim.schedule.fraction", .number),
            SettingsKey(.lighting, "auto_dim.display.min_fraction", .number),
            SettingsKey(.lighting, "auto_dim.ambient.min_fraction", .number),
            SettingsKey(.lighting, "auto_dim.ambient.lux_floor", .number),
            SettingsKey(.lighting, "auto_dim.ambient.lux_ceiling", .number),
            // Notifications & Focus
            SettingsKey(.notifications, "completion_notification_enabled", .bool),
            SettingsKey(.notifications, "completion_sweep_enabled", .bool),
            SettingsKey(.notifications, "silent_session_banner_enabled", .bool),
            SettingsKey(.notifications, "escalation_tier", .string),
            SettingsKey(.notifications, "escalation_tier_by_provider", .object),
            SettingsKey(.notifications, "escalation_ramp_seconds", .number),
            SettingsKey(.notifications, "escalation_menu_bar_seconds", .number),
            SettingsKey(.notifications, "escalation_final_seconds", .number),
            SettingsKey(.notifications, "alert_burst", .number),
            SettingsKey(.notifications, "dnd_schedule_enabled", .bool),
            SettingsKey(.notifications, "dnd_schedule_start_minutes", .number),
            SettingsKey(.notifications, "dnd_schedule_end_minutes", .number),
            SettingsKey(.notifications, "dnd_schedule_mode", .string),
            SettingsKey(.notifications, "dnd_dim_fraction", .number),
            SettingsKey(.notifications, "focus_sync_enabled", .bool),
            SettingsKey(.notifications, "focus_named_rules_enabled", .bool),
            SettingsKey(.notifications, "presence_enabled", .bool),
            SettingsKey(.notifications, "focus_dim_rules", .object),
            SettingsKey(.notifications, "dnd_focus_mode", .string),
            SettingsKey(.notifications, "agent_keep_awake_enabled", .bool),
            SettingsKey(.notifications, "keep_display_awake", .bool),
            SettingsKey(.notifications, "closed_lid_awake_policy", .string),
            SettingsKey(.notifications, "keep_awake_on_battery", .bool),
            SettingsKey(.notifications, "battery_monitoring.low_battery_alert_enabled", .bool),
            SettingsKey(.notifications, "battery_monitoring.low_battery_threshold_percent", .number),
            SettingsKey(.notifications, "battery_monitoring.low_battery_threshold_minutes", .number),
            // Remote
            SettingsKey(.remote, "remote_peers.enabled", .bool),
            SettingsKey(.remote, "remote_peers.require_pq_kex", .bool),
            SettingsKey(.remote, "remote_peers.publish_enabled", .bool),
            SettingsKey(.remote, "remote_peers.remote_interrupts_muted", .bool),
            SettingsKey(.remote, "remote_peers.unmuted_machines", .stringList),
            SettingsKey(.remote, "remote_peers.muted_machines", .stringList),
            SettingsKey(.remote, "serve_enabled", .bool),
            SettingsKey(.remote, "dashboard_feed_privacy", .string),
            SettingsKey(.remote, "cloud_ingest_enabled", .bool),
            SettingsKey(.remote, "cloud_ingest_token_path", .string),
            SettingsKey(.remote, "escalation_webhook_url", .string),
            SettingsKey(.remote, "webhook_events", .stringList),
            // The phone alert (ntfy): a request that leaves the Mac, so off
            // until a topic is entered and the switch turned on.
            SettingsKey(.remote, "ntfy_enabled", .bool),
            SettingsKey(.remote, "ntfy_topic", .string),
            SettingsKey(.remote, "ntfy_only_when_away", .bool),
        ]
        for provider in providers {
            keys.append(SettingsKey(.lighting, "colors.agent_colors.\(provider)", .string))
        }
        for provider in transcriptProviders {
            keys.append(SettingsKey(.agents, "transcript_monitoring.\(provider)", .bool))
        }
        for mode in fadeModes {
            keys.append(SettingsKey(.lighting, "colors.fade_floor.\(mode)", .number))
            keys.append(SettingsKey(.lighting, "colors.fade_ceiling.\(mode)", .number))
        }
        for mode in modes {
            keys.append(SettingsKey(.lighting, "colors.mode_colors.\(mode)", .string))
        }
        // Preferences only the retiring PyObjC window used to write: the
        // calendar and reminder glows, the charging fill and power-change
        // preview, the Rainstick's night consent, the odometer's steps and
        // the per-device blend (`lightsKeys`), plus the closed-lid grace.
        // Saved data (calibration slots, Focus rules) stays out of the
        // catalogue so a page reset never wipes it.
        keys += lightsKeys
        keys.append(SettingsKey(.notifications, "closed_lid_grace_minutes", .number))
        keys += ledMotionKeys
        return keys
    }()

    public static func keys(on page: Page) -> [SettingsKey] { all.filter { $0.page == page } }

    /// The concrete paths this page resets: catalogue paths, with
    /// `devices[]` expanded to every device in the document.
    public static func resetPaths(on page: Page, in document: SettingsDocument) -> [String] {
        keys(on: page).flatMap { key -> [String] in
            if key.path.hasPrefix("devices[].") {
                let leaf = String(key.path.dropFirst("devices[].".count))
                return document.deviceEntries.map { "devices.\($0.index).\(leaf)" }
            }
            return [key.path]
        }
    }
}

// MARK: - Lights brought over from the legacy window

extension SettingsKey {
    /// Light preferences the daemon has always honoured that only the
    /// retiring PyObjC window could reach: the calendar and reminder
    /// glows, the idle charging fill and the power-change preview,
    /// Rainstick's night consent, the milestone steps, and each device's
    /// own blend mode (null follows the Lighting page's).
    public static let lightsKeys: [SettingsKey] = [
        SettingsKey(.notifications, "calendar_alerts_enabled", .bool),
        SettingsKey(.notifications, "calendar_lead_minutes", .number),
        SettingsKey(.notifications, "reminder_alerts_enabled", .bool),
        SettingsKey(.notifications, "battery_monitoring.charging_idle_enabled", .bool),
        SettingsKey(.notifications, "battery_monitoring.show_on_power_change", .bool),
        SettingsKey(.lighting, "rainstick_night_enabled", .bool),
        SettingsKey(.lighting, "milestone_odometer_steps", .numberList),
        SettingsKey(.devices, "devices[].blend_mode", .nullableString),
    ]

    /// `settings.CALIBRATION_PROFILE_SLOTS`: the only names the
    /// daemon keeps a Focus → profile rule for.
    public static let calibrationProfileSlots = ["Day", "Night", "Travel"]

    /// `settings.MAX_MILESTONE_ODOMETER_STEP_COUNT`.
    public static let maxMilestoneSteps = 16
    /// `settings.DEFAULT_MILESTONE_ODOMETER_STEPS`.
    public static let defaultMilestoneSteps = [10, 25, 50, 100]

    /// The daemon's own normalisation of `milestone_odometer_steps`:
    /// positive whole counts, sorted, deduplicated, at most sixteen, and
    /// the default ladder when nothing valid is left — so the steps field
    /// shows exactly what the daemon will keep.
    public static func normalizedMilestoneSteps(_ steps: [Int]) -> [Int] {
        let kept = Array(Set(steps.filter { $0 > 0 }).sorted().prefix(maxMilestoneSteps))
        return kept.isEmpty ? defaultMilestoneSteps : kept
    }

    /// Parses the steps field's text — numbers separated by commas or
    /// spaces — into the daemon's ladder. Words that are not counts drop.
    public static func milestoneSteps(parsing text: String) -> [Int] {
        let pieces = text.split { $0 == "," || $0 == " " || $0 == ";" || $0 == "\n" }
        return normalizedMilestoneSteps(pieces.compactMap { Int($0.trimmingCharacters(in: .whitespaces)) })
    }
}

// MARK: - LED motions (strip direction, Dot travel, tool tint, finish look)

extension SettingsKey {
    /// Each device's way round and, for a Dot, its way of travel; the
    /// opt-in tool tint on the working head; and how a finish is
    /// celebrated. The Lid looks live in Effect Studio › Moments, which
    /// writes whole `lid_*_animation` objects, so they are not page keys.
    public static let ledMotionKeys: [SettingsKey] = [
        SettingsKey(.devices, "devices[].led_direction", .string),
        SettingsKey(.devices, "devices[].dot_travel_style", .string),
        SettingsKey(.lighting, "colors.tint_by_tool", .bool),
        SettingsKey(.lighting, "colors.done_celebration_style", .string),
    ]
}
