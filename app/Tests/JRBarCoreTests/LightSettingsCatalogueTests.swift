import JRBarTestSupport
import Testing
@testable import JRBarCore

/// The person's own light documents: saved calibration profiles, the
/// Focus → profile rules, the hand-written Studio program and the shelf of
/// named programs. The pages read and write them, but they are work rather
/// than preferences, so they stay out of the catalogue: a page's "Reset to
/// defaults" must never wipe a saved profile or a program.
private let personalLightDocumentPaths = [
    "calibration_profiles", "focus_profile_rules", "studio_program", "studio_library",
]

/// The light settings brought over from the legacy window: the catalogue
/// entries, the personal documents a page reset must not wipe, and the
/// milestone ladder's normalisation.
@Suite("Light settings from the legacy window", .hangGuard)
struct LightSettingsCatalogueTests {
    @Test func personalDocumentsAreNeverResetByAPage() {
        let document = SettingsDocument([
            "devices": [["id": "p", "blend_mode": nil]],
            "calibration_profiles": ["Night": [:]],
            "focus_profile_rules": [:],
            "studio_program": "#FF00FF",
        ])
        for path in personalLightDocumentPaths {
            #expect(!SettingsKey.all.contains { $0.path == path }, "\(path) is work, not a preference")
            for page in SettingsKey.Page.allCases {
                #expect(!SettingsKey.resetPaths(on: page, in: document).contains(path))
            }
        }
        // The per-device blend is a preference: a Devices reset reaches it.
        #expect(SettingsKey.resetPaths(on: .devices, in: document).contains("devices.0.blend_mode"))
    }

    @Test func milestoneLadderMatchesTheDaemonsNormalisation() {
        #expect(SettingsKey.normalizedMilestoneSteps([50, 5, 5, -3, 20]) == [5, 20, 50])
        #expect(SettingsKey.normalizedMilestoneSteps([0, -1]) == SettingsKey.defaultMilestoneSteps)
        #expect(SettingsKey.normalizedMilestoneSteps(Array(1...40)).count == SettingsKey.maxMilestoneSteps)
        #expect(SettingsKey.milestoneSteps(parsing: "10, 25;50  100") == [10, 25, 50, 100])
        #expect(SettingsKey.milestoneSteps(parsing: "7, lots, 3") == [3, 7])
        #expect(SettingsKey.milestoneSteps(parsing: "") == SettingsKey.defaultMilestoneSteps)
    }
}
