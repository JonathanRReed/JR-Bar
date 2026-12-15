import JRBarTestSupport
import AppKit
import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Control accessibility", .serialized)
@MainActor
struct ControlsAccessibilityTests {
    @Test func paletteControlsHaveNames() {
        let host = NSHostingView(rootView: PaletteEditor(colors: ["#1288FF"], maximum: 4,
            allowEmpty: true, onChange: { _ in }).frame(width: 400))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        let labels = PolishRound2Tests.buttonLabels(host)
        #expect(labels.contains("Add a colour"))
        #expect(labels.contains("Clear the palette"))
    }

    @Test func deckBankControlsHaveNames() {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-polish-deck.sock")
        let deck = DeckStore(core: core)
        let host = NSHostingView(rootView: BankPager(store: deck).frame(width: 500))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        let labels = PolishRound2Tests.buttonLabels(host)
        #expect(labels.contains("Previous bank"))
        #expect(labels.contains("Next bank"))
    }

    @Test func renderedSetupAndPaletteControlsHaveNames() throws {
        let application = NSApplication.shared
        let attribute = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        let previous = application.accessibilityAttributeValue(attribute)
        application.accessibilitySetValue(true, forAttribute: attribute)
        defer { application.accessibilitySetValue(previous ?? false, forAttribute: attribute) }

        let store = SetupStore(load: { SetupState() }, persist: { _ in })
        for step in SetupStore.Step.allCases {
            store.jump(to: step)
            try Self.audit(SetupView(store: store), size: SetupWindowController.contentSize)
        }
        let palette = PaletteView(model: PaletteModel(), prompt: "Search JR-Bar",
                                  onQueryChange: {}, onActivate: { _ in }, onRun: { _, _ in },
                                  onToggleActions: {})
        try Self.audit(palette, size: CGSize(width: PalettePanel.width, height: PalettePanel.height))
        try Self.audit(ServiceStoppedBanner(restart: {}), size: CGSize(width: 480, height: 80))
    }

    @Test func reviewAndReportControlsHaveNames() throws {
        let application = NSApplication.shared
        let attribute = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        let previous = application.accessibilityAttributeValue(attribute)
        application.accessibilitySetValue(true, forAttribute: attribute)
        defer { application.accessibilitySetValue(previous ?? false, forAttribute: attribute) }

        let model = OutcomeStore(core: CoreModel(socketPath: NSTemporaryDirectory() + "unused-outcome-ax.sock"))
        let report = try OutcomeExample.sample()
        model.report = report
        let size = CGSize(width: 680, height: 520)
        model.review = true
        for row in [report.rows[0], report.rows[3], report.rows[4]] {
            model.selection = row.id
            let content = OutcomeContent(store: model, review: true, hideAlias: false)
            try Self.audit(content, size: size)
        }
        model.review = false
        try Self.audit(OutcomeContent(store: model, review: false, hideAlias: true), size: size)
    }

    @Test func renderedPanelDevicesAndNotchControlsHaveNames() throws {
        let application = NSApplication.shared
        let attribute = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        let previous = application.accessibilityAttributeValue(attribute)
        application.accessibilitySetValue(true, forAttribute: attribute)
        defer { application.accessibilitySetValue(previous ?? false, forAttribute: attribute) }
        let panel = PanelCompositionTests.store()
        try Self.audit(PanelDevicesRow(store: panel), size: CGSize(width: 372, height: 100))
        let suite = ScratchDefaults.suiteName("jrbar.notch-a11y")
        defer { ScratchDefaults.remove(suite) }
        let model = NotchCardModel(timers: ShelfTimerModel.scratch(),
                                   tray: ShelfTrayModel(defaults: ScratchDefaults.open(suite)), runtimeEnabled: false)
        let card = NotchCardView(model: model, style: .island, width: 420, pinnedLayout: true, stillTurn: 1, stillReduced: true)
        try Self.audit(card, size: CGSize(width: 420, height: 240))
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled), .renderProofAppearance)
    func permissionAndDeviceControlsProof() throws {
        try WindowsRenderProofTests.write("wifi-rule-access", size: CGSize(width: 500, height: 120)) {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
                MenuBarWiFiRuleAccessNote(message: nil)
                MenuBarWiFiRuleAccessNote(message: "Allow Location in System Settings to use this Wi-Fi rule.")
            }
            .padding()
        }
        let panel = PanelCompositionTests.store()
        try WindowsRenderProofTests.write("panel-device-keyboard-controls", size: CGSize(width: 372, height: 112)) {
            PanelDevicesRow(store: panel)
        }
    }

    private static func audit<Content: View>(_ view: Content, size: CGSize) throws {
        let host = NSHostingView(rootView: view)
        host.frame.size = size
        host.layoutSubtreeIfNeeded()
        let controls = PolishRound2Tests.elements(host).compactMap { element -> (NSObject, String)? in
            let value = PolishRound2Tests.accessibilityValue
            guard let role = value(element, "accessibilityRole") as? String,
                  ["AXButton", "AXPopUpButton", "AXCheckBox", "AXTextField", "AXSlider"].contains(role)
            else { return nil }
            return (element, role)
        }
        try #require(!controls.isEmpty)
        for (element, role) in controls {
            let names = ["accessibilityLabel", "accessibilityTitle"].compactMap {
                PolishRound2Tests.accessibilityValue(element, $0) as? String
            }
            #expect(names.contains { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }, "\(role) in \(Content.self)")
        }
    }
}
