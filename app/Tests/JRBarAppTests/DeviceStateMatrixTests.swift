import JRBarTestSupport
import Foundation
import Testing
import SwiftUI
@testable import JRBarApp
@testable import JRBarCore

@Suite("Device state across views", .renderProofAppearance)
@MainActor
struct DeviceStateMatrixTests {
    enum Hardware: String, CaseIterable {
        case pro, dot, streamDeck, creatorMicro
    }

    @Test func pendingInventoryShowsCheckingUntilAnEmptyInventoryArrives() throws {
        let store = Self.fixture(.pro, .notConnected)
        let panel = PanelStore(core: store.core,
            draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("device-checking"))!)
        let pending = try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":1,"devices_loading":true,"devices":[]}"#)
        store.core.apply(pending)
        #expect(store.deviceConnection("pro").rawValue == "Checking")
        #expect(PanelDevicesRow(store: panel).chips.first { $0.id == "pro" }?.state == "Checking")
        #expect(AppCoreRefresh.screenBarHardware(store.core) == nil)
        let source = ScreenBarSourceLine.describe(live: true, mirrorSetting: true, stripPresent: false,
            phaseOffsetMs: nil, why: nil, rejection: nil, motionNote: nil, followingAlcove: false,
            devicesChecking: store.core.devicesChecking)
        #expect(source == "Checking for devices")
        var refresh = AppCoreRefresh()
        _ = refresh.take(store.core)

        let settled = try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":{"devices_loading":{"generation":2,"value":null}}}
        """)
        store.core.apply(settled)
        #expect(store.deviceConnection("pro") == .notConnected)
        #expect(refresh.take(store.core) == .devices)
        #expect(AppCoreRefresh.screenBarHardware(store.core) == [])
    }

    @Test func slowInventoryStillShowsChecking() throws {
        let store = Self.fixture(.pro, .notConnected)
        let slow = try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":1,"devices_loading":true,"devices_loading_slow":true}
        """)
        store.core.apply(slow)
        #expect(store.core.devicesChecking)
        #expect(store.deviceConnection("pro").rawValue == "Still checking")
    }

    @Test func unavailableInventoryShowsUntilARetrySucceeds() throws {
        let store = Self.fixture(.pro, .notConnected)
        let suite = ScratchDefaults.suiteName("device-unavailable")
        defer { ScratchDefaults.remove(suite) }
        let panel = PanelStore(core: store.core, draftsDefaults: ScratchDefaults.open(suite))
        let failed = try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":1,"devices_error":"Device check timed out.","devices":[]}
        """)
        store.core.apply(failed)
        #expect(store.deviceConnection("pro").rawValue == "Unavailable")
        #expect(PanelDevicesRow(store: panel).chips.first { $0.id == "pro" }?.state == "Unavailable")
        #expect(AppCoreRefresh.screenBarHardware(store.core) == nil)

        let recovered = try CoreCodec.decode(line: """
        {"t":"state_delta","v":1,"generation":2,"base_generation":1,"slices":{"devices_error":{"generation":2,"value":null}}}
        """)
        store.core.apply(recovered)
        #expect(store.deviceConnection("pro") == .notConnected)
    }

    static func fixture(_ hardware: Hardware, _ state: DeviceConnectionState) -> SettingsStore {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-device-matrix.sock")
        core.handle(.connected)
        let name = hardware == .dot ? "PulseDot" : "SidePulse Pro"
        core.apply(.settings(CoreSettings(generation: 1, schema: CoreProtocol.knownSettingsSchema,
            document: .object([
                "devices": .array([.object([
                    "id": .string(hardware.rawValue), "name": .string(name),
                    "enabled": .bool(state != .off), "brightness": .number(128),
                ])]),
                "serve_enabled": .bool(state != .off),
            ]))))
        let connected: Bool? = state == .connected
        // Off reproduces the daemon dropping the row entirely.
        let devices = state == .off ? [] : [CoreDevice(id: hardware.rawValue, kind: hardware.rawValue,
            name: name, connected: connected)]
        let deck = DeckState(device: connected.map { DeckDevice(connected: $0, approved: true) },
                             settings: DeckSettings(enabled: state != .off))
        core.apply(.state(CoreState(devices: devices, deck: deck)))
        return SettingsStore(core: core)
    }

    @Test(arguments: Hardware.allCases, [.connected, .notConnected, .off] as [DeviceConnectionState])
    func matrix(hardware: Hardware, expected: DeviceConnectionState) throws {
        let store = Self.fixture(hardware, expected)
        let panel = PanelStore(core: store.core,
            draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("device-matrix"))!)
        let chips = PanelDevicesRow(store: panel).chips
        switch hardware {
        case .pro, .dot:
            let entry = try #require(store.deviceEntries.first)
            let card = DeviceCard(store: store, device: entry, firmware: store.firmware)
            // The header and row visibility use the same property on the real card.
            #expect(card.connection == expected)
            let event = CoreEvent(id: "fixture-event", kind: expected == .connected ? "device_connected" : "device_disconnected",
                                  label: entry.name, detail: entry.id)
            let toast = DeviceConnectionState.toast(event, settings: panel.settingsDocument, live: true)
            #expect(toast == "\(entry.name) · \(expected.rawValue)")
            #expect(card.connection.isConnected == (expected == .connected))
            let chip = try #require(chips.first { $0.id == hardware.rawValue })
            #expect(chip.state == expected.rawValue)
            #expect(chip.present == expected.isConnected)
            #expect(chip.help.contains(" · " + expected.rawValue))
            let view = DeviceChip(name: chip.name, present: chip.present, dimmed: false, state: chip.state)
            #expect(view.accessibilityText == "\(chip.name) \(expected.rawValue)")
            let facts = store.deviceFacts(entry.id) ?? CoreDevice(id: entry.id, kind: entry.kind)
            let integration = IntegrationStatus.device(facts, state: store.deviceConnection(entry.id), firmware: nil)
            #expect(integration.split(separator: "·").first?.trimmingCharacters(in: .whitespaces) == expected.rawValue)
        case .streamDeck:
            let running: Bool? = expected == .connected
            #expect(store.streamDeckConnection(running: running) == expected)
            #expect(IntegrationStatus.server(live: true, enabled: expected != .off, running: running) == expected.rawValue)
            // The panel has no Stream Deck status chip.
            #expect(!chips.contains { $0.id == hardware.rawValue })
        case .creatorMicro:
            let card = CreatorMicroCard(store: store)
            #expect(card.connection == expected)
            #expect(card.statusText == expected.rawValue)
            #expect(IntegrationStatus.deck(store.deck, live: true) == expected.rawValue)
            // The panel has no Creator Micro status chip.
            #expect(!chips.contains { $0.id == hardware.rawValue })
        }
        store.core.stop()
    }

    @Test(arguments: [Hardware.pro, .dot])
    func offOverridesStaleConnectedRowsAndOfflineMonitor(hardware: Hardware) {
        let store = Self.fixture(hardware, .off)
        store.core.apply(.state(CoreState(devices: [CoreDevice(id: hardware.rawValue,
            kind: hardware.rawValue, connected: true, enabled: true)])))
        #expect(store.deviceConnection(hardware.rawValue) == .off)
        let panel = PanelStore(core: store.core,
            draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("device-off"))!)
        #expect(panel.deviceConnection(kind: hardware.rawValue) == .off)
        store.core.stop()
        #expect(store.deviceConnection(hardware.rawValue) == .off)
        #expect(panel.deviceConnection(kind: hardware.rawValue) == .off)
    }

    @Test(arguments: Hardware.allCases)
    func monitorLossDoesNotClaimAConnection(hardware: Hardware) {
        let store = Self.fixture(hardware, .connected)
        store.core.stop()
        switch hardware {
        case .pro, .dot: #expect(store.deviceConnection(hardware.rawValue) == .notConnected)
        case .creatorMicro: #expect(store.creatorMicroConnection == .notConnected)
        case .streamDeck: #expect(store.streamDeckConnection(running: true) == .notConnected)
        }
    }

    @Test func deviceVocabularyAndBannerOwnTheState() {
        #expect(Set(DeviceConnectionState.allCases.map(\.rawValue)) == ["Connected", "Not connected", "Off", "Checking", "Still checking", "Unavailable"])
        for state in DeviceConnectionState.allCases {
            #expect(state.badgeWord(live: false) == nil)
            #expect(state.badgeWord(live: true) == state.rawValue)
            #expect(state.tone == (state.isConnected ? .done : .neutral))
        }
        let stale = CoreDevice(id: "screen-bar", kind: "screen_bar", connected: true, enabled: true)
        #expect(DeviceConnectionState.screenBar(stale, enabled: false, live: true) == .off)
        #expect(DeviceConnectionState.device(nil, live: true) == .notConnected)
        #expect(DeviceConnectionState.streamDeck(enabled: true, running: nil, live: true) == .notConnected)
    }
}

@Suite("Disabled device render proofs", .renderProofAppearance)
@MainActor
struct DisabledDeviceRenderProofTests {
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func devicesAndPanelHover() throws {
        let store = DeviceStateMatrixTests.fixture(.pro, .off)
        store.core.apply(.settings(CoreSettings(generation: 2, schema: CoreProtocol.knownSettingsSchema,
            document: .object([
                "devices": .array([
                    .object(["id": .string("pro"), "name": .string("SidePulse Pro"), "enabled": .bool(false),
                             "brightness": .number(128)]),
                    .object(["id": .string("dot"), "name": .string("PulseDot"), "enabled": .bool(true),
                             "brightness": .number(128)]),
                ]),
                "serve_enabled": .bool(true),
            ]))))
        store.core.apply(.state(CoreState(devices: [CoreDevice(id: "dot", kind: "dot", name: "PulseDot", connected: true)],
            deck: DeckState(device: DeckDevice(connected: true, approved: true), settings: DeckSettings(enabled: true)))))
        let panel = PanelStore(core: store.core,
            draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("device-off-proof"))!)
        try WindowsRenderProofTests.write("devices-one-off", size: CGSize(width: 760, height: 1200), requiresKey: false) {
            Form { DevicesPage(store: store) }
                .formStyle(.grouped)
                .environment(store)
                .environment(\.ledPreviewsHeld, true)
        }
        let row = PanelDevicesRow(store: panel)
        let chip = try #require(row.chips.first { $0.id == "pro" })
        // Show the exact system-help string without posting mouse input.
        try WindowsRenderProofTests.write("panel-hover-one-off", size: CGSize(width: 500, height: 160), plate: .glass, requiresKey: false) {
            VStack(alignment: .leading, spacing: 12) {
                row
                Text(chip.help)
                    .font(.system(size: 11))
                    .padding(6)
                    .background(.background, in: RoundedRectangle(cornerRadius: 5))
                    .padding(.horizontal, 12)
            }
        }
        store.core.stop()
    }
}
