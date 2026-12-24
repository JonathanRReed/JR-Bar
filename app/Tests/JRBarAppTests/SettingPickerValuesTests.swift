import Foundation
import JRBarCore
import JRBarUI
import Testing
@testable import JRBarApp

/// A picker that cannot show the saved value is drawn blank. The file holds what
/// the background service accepts; `tests/test_picker_values.py` keeps it true.
@Suite("Setting picker values")
@MainActor
struct SettingPickerValuesTests {
    private static let shown: [String: [String]] = [
        "active_scene": EffectScene.allCases.map(\.rawValue),
        "auto_dim.mode": AutoDimSettings.Mode.allCases.map(\.rawValue),
        "closed_lid_awake_policy": SettingChoices.closedLid.map(\.value),
        "colors.done_celebration_style": LightingMotionRows.finishes.map(\.value),
        "dashboard_feed_privacy": SettingChoices.dashboardPrivacy.map(\.value),
        "devices.0.dot_travel_style": DotTravelStyleRow.choices.map(\.value),
        "devices.0.led_direction": LEDDirectionRow.choices.map(\.value),
        "devices.0.led_display": DevicesPage.displayModes.map(\.value),
        "devices.0.provider_pin": SettingsKey.providers,
        "dnd_focus_mode": SettingChoices.quiet.map(\.value),
        "dnd_schedule_mode": SettingChoices.quiet.map(\.value),
        "dot_extend_side": LinkedSyncControls.sides.map(\.value),
        "dot_extend_style": LinkedSyncControls.styles.map(\.value),
        "dot_role": DotRole.allCases.map(\.rawValue),
        "escalation_tier": SettingChoices.escalation.map(\.value),
        "escalation_tier_by_provider.*": SettingChoices.escalation.map(\.value),
        "focus_profile_rules.*": SettingsKey.calibrationProfileSlots,
        "menu_bar_icon_style": StatusIconStyle.allCases.map(\.rawValue),
        "screen_bar_notch_profile": NotchProfile.allCases.map(\.rawValue),
        "session_open_preferences.*": AgentsPage.openChoices.map(\.value),
        "usage_display_mode": SettingChoices.leadWith.map(\.value),
        "usage_graph_days": SettingChoices.graphDays.map { String($0.value) },
        "usage_run_out_style": SettingChoices.runOutTime.map(\.value),
    ]
    /// Charts only the Agents window's own usage page can draw.
    private static let notOfferedYet: [String: Set<String>] = ["usage_display_mode": ["sessions", "percent"]]

    @Test("every picker shows every value the service accepts")
    func everyAcceptedValueHasAChoice() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appending(path: "Fixtures/setting-values.json")
        let accepted = try JSONDecoder().decode([String: [JSONValue]].self, from: Data(contentsOf: file))
        #expect(Set(accepted.keys) == Set(Self.shown.keys))
        for (path, values) in accepted {
            let words = values.compactMap { $0.stringValue ?? $0.intValue.map { String($0) } }
            let missing = Set(words).subtracting(Self.shown[path] ?? [])
            #expect(missing == Self.notOfferedYet[path] ?? [], "\(path) is blank when set to \(missing.sorted())")
        }
    }

    @Test("every quiet choice says what still comes through")
    func quietChoicesExplainThemselves() {
        for choice in SettingChoices.quiet {
            #expect(SettingChoices.quietDetail(choice.value) != nil, "\(choice.label) has no explanation")
        }
    }
}
