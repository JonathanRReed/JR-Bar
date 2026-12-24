import JRBarTestSupport
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

@MainActor
@Suite("Quiet menu", .serialized, .hangGuard, .renderProofAppearance)
struct QuietMenuTests {
    private static let sleep = CoreFocus.UntilFocus(id: "com.example.focus.sleep", name: "Sleep", started: true)
    private static let work = CoreFocus.UntilFocus(id: "com.example.focus.work", name: "Work", started: false)
    private static let any = CoreFocus.UntilFocus(id: "any", name: nil, started: false)

    @Test("plain Quiet asks for no lights; keeping them on is the ticked choice", arguments: [false, true])
    func plainQuietIsDark(_ keepLightsOn: Bool) async throws {
        try await withPanel { fixture, store in
            if keepLightsOn { store.quietMode = "mute" }
            let action = store.quietFor(seconds: 3600)
            let request = try await fixture.request()
            let args = request["args"]?.objectValue
            #expect(args?["mode"] == .string(keepLightsOn ? "mute" : "dark"))
            try await fixture.release(error: "refused")
            _ = await action.value
        }
    }

    @Test("quiet until a Focus ends names the Focus to the daemon and to the person")
    func quietUntilFocus() async throws {
        try await withPanel { fixture, store in
            let action = store.quietUntilFocusEnds("com.example.focus.work")
            let request = try await fixture.request()
            let args = request["args"]?.objectValue
            #expect(args?["until_focus"] == .string("com.example.focus.work"))
            #expect(args?["mode"] == .string("dark"))
            let focus: JSONValue = .object(["id": .string("com.example.focus.work"), "name": .string("Work"),
                                            "started": .bool(false)])
            try await fixture.release(result: ["until": .number(1_800_000_000), "mode": .string("dark"),
                                               "until_focus": focus])
            let result = await action.value
            #expect(result == .applied("Quiet until Work ends. Work hasn't started yet."))
        }
    }

    @Test("the menu says what quiet is doing and the latest it can end")
    func statusWords() {
        let end = Date().addingTimeInterval(7200)
        let latest = "Ends by \(PanelStore.clockTime(end)) at the latest"
        #expect(panel(quiet("dark", end, Self.sleep)).quietStatus == ["Quiet until Sleep ends", latest])
        #expect(panel(quiet("dark", end, Self.work)).quietStatus
            == ["Quiet until Work ends. Work hasn't started yet.", latest])
        #expect(panel(quiet("dark", end, Self.any)).quietStatus
            == ["Quiet until Focus ends. No Focus is on yet.", latest])
        #expect(panel(quiet("dark", end)).quietStatus == ["Quiet until \(PanelStore.clockTime(end))"])
        #expect(panel(quiet("mute", nil)).quietStatus == ["Quiet, lights on"])
        let scheduled = panel(CoreFocus(mode: "dark", source: "schedule", until: end.timeIntervalSince1970))
        #expect(scheduled.quietStatus == ["Quiet from the schedule until \(PanelStore.clockTime(end))"])
        #expect(!scheduled.quietIsOurs)
        #expect(panel(CoreFocus(mode: "off")).quietStatus.isEmpty)
    }

    @Test("the bar's moon names the Focus, not a clock time it may never reach")
    func barWords() {
        let store = panel(quiet("dark", Date().addingTimeInterval(7200), Self.sleep))
        #expect(store.screenBarEarMarks.quiet?.text == "Quiet until Sleep ends")
    }

    @Test("a state document's until_focus is read")
    func decodes() throws {
        let json = #"{"mode":"dark","source":"override","until":5,"until_focus":{"id":"any","name":null,"started":false}}"#
        let focus = try JSONDecoder().decode(CoreFocus.self, from: Data(json.utf8))
        #expect(focus.untilFocus == Self.any)
    }

    @Test("names the person did not allow are not asked for")
    func namesOff() async {
        let store = panel(CoreFocus(mode: "off"))
        await store.refreshFocusChoices()
        #expect(store.focusChoices == .namesOff)
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func proofs() throws {
        let end = WindowsRenderProofTests.now.addingTimeInterval(9 * 3600)
        let named = PanelStore.FocusChoices.named([Self.sleep, Self.work])
        let states: [(String, CoreFocus, PanelStore.FocusChoices)] = [
            ("off", CoreFocus(mode: "off"), named),
            ("timed", quiet("dark", end), named),
            ("until-focus-on", quiet("dark", end, Self.sleep), named),
            ("until-focus-waiting", quiet("dark", end, Self.work), named),
            ("names-off", CoreFocus(mode: "off"), .namesOff),
            ("names-blocked", quiet("dark", end, Self.any), .namesBlocked),
            ("schedule", CoreFocus(mode: "dark", source: "schedule", until: end.timeIntervalSince1970), named),
        ]
        for (name, focus, choices) in states {
            let store = WindowsRenderProofTests.panelStore(CoreState(focus: focus))
            store.focusChoices = choices
            store.focusIsReadable = { true }
            let menu = VStack(alignment: .leading, spacing: 6) { QuietMenuItems(store: store) }
                .buttonStyle(.plain).menuStyle(.borderlessButton).fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12).background(Color(nsColor: .windowBackgroundColor))
            for dark in [false, true] {
                try ProofRender.write(menu, size: CGSize(width: 380, height: 1),
                                      name: "quiet-menu-\(name)-\(dark ? "dark" : "light")", dark: dark, settle: 0)
            }
        }
    }

    private func quiet(_ mode: String, _ until: Date?, _ focus: CoreFocus.UntilFocus? = nil) -> CoreFocus {
        var state = CoreFocus(mode: mode, source: "override", until: until?.timeIntervalSince1970)
        state.untilFocus = focus
        return state
    }

    private func panel(_ focus: CoreFocus) -> PanelStore {
        WindowsRenderProofTests.panelStore(CoreState(focus: focus))
    }

    private func withPanel(_ body: (CoreCommandReplyFixture, PanelStore) async throws -> Void) async throws {
        let fixture = try CoreCommandReplyFixture()
        let suite = ScratchDefaults.suiteName("quiet-menu")
        let remembered = UserDefaults.standard.string(forKey: "quietLights")
        defer {
            ScratchDefaults.remove(suite)
            UserDefaults.standard.set(remembered, forKey: "quietLights")
        }
        UserDefaults.standard.removeObject(forKey: "quietLights")
        do {
            try await fixture.start()
            let store = PanelStore(core: fixture.core, draftsDefaults: ScratchDefaults.open(suite), screenBarShown: false)
            try await body(fixture, store)
            await fixture.stop()
        } catch {
            await fixture.stop()
            throw error
        }
    }
}
