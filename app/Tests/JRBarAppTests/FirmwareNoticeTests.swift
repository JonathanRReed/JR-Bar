import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// The panel's word that a SidePulse can be updated: said once for each
/// release, and never the start of one.
@Suite("Firmware notice", .hangGuard)
@MainActor
struct FirmwareNoticeTests {
    private let pro = CoreDevice(id: "SPP-000067", kind: "pro", connected: true, enabled: true)

    private func withNotice(_ body: @MainActor (FirmwareNotice, FakeFirmwareLink, LaunchNotices, @MainActor @Sendable () -> [String]) async throws -> Void) async throws {
        let suite = ScratchDefaults.suiteName("jrbar.tests.firmware-notice")
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let link = FakeFirmwareLink()
        let notices = LaunchNotices()
        @MainActor final class Opened { var ids: [String] = [] }
        let opened = Opened()
        notices.showToast = { $0.action() }
        let notice = FirmwareNotice(firmware: FirmwareStore { try await link.send($0, $1) }, notices: notices,
                                    defaults: defaults) { opened.ids.append($0) }
        try await body(notice, link, notices, { opened.ids })
    }

    @Test("a connected device with an update is said once, and the button only opens the review")
    func saidOnce() async throws {
        try await withNotice { notice, link, notices, opened in
            await notice.devicesChanged([pro], live: true)?.value
            #expect(notices.waiting.map(\.text) == ["Firmware 1.1.0 is ready for your SidePulse Pro"])
            notices.panelOpened()
            #expect(opened() == ["SPP-000067"])

            #expect(notice.devicesChanged([pro], live: true) == nil, "still connected: nothing new to read")
            _ = notice.devicesChanged([], live: true)
            await notice.devicesChanged([pro], live: true)?.value
            #expect(notices.waiting.isEmpty, "told already for this release")
            #expect(link.names == ["firmware_status", "firmware_status"], "an update is never started here")
        }
    }

    @Test("a notice the panel never showed is said again, and leaves once the device is up to date")
    func heldThenWithdrawn() async throws {
        try await withNotice { notice, link, notices, _ in
            await notice.devicesChanged([pro], live: true)?.value
            #expect(notices.waiting.count == 1)
            link.statusText = link.statusText
                .replacingOccurrences(of: "\"update_available\":true,\"can_update\":true", with: "\"update_available\":false,\"can_update\":false")
            _ = notice.devicesChanged([], live: true)
            await notice.devicesChanged([pro], live: true)?.value
            #expect(notices.waiting.isEmpty)
        }
    }

    @Test("nothing is read without a connected SidePulse")
    func quietWithoutADevice() async throws {
        try await withNotice { notice, link, _, _ in
            let off = CoreDevice(id: "SPP-000067", kind: "pro", connected: true, enabled: false)
            let bar = CoreDevice(id: "bar", kind: "screen_bar", connected: true)
            #expect(notice.devicesChanged([off, bar], live: true) == nil)
            #expect(notice.devicesChanged([pro], live: false) == nil)
            #expect(link.names.isEmpty)
        }
    }
}
