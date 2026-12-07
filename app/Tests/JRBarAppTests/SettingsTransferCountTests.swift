import Testing
@testable import JRBarApp

struct SettingsTransferCountTests {
    @Test func singleSectionsUseSingular() {
        let settings = SettingsBundle(utilities: .object(["menu_bar": .object([:])]),
                                      toys: .object(["aquarium": .object([:])]))
        #expect(settings.summary(of: .utilities) == "1 section")
        #expect(settings.summary(of: .toys) == "1 section")
    }
}
