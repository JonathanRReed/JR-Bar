import Foundation
import JRBarCore

/// Says once for each release that a connected SidePulse can be updated,
/// on the panel, with a button that opens the review. It reads the device
/// and JR-Bar's own list of releases, so it makes no network request, and
/// it never starts an update.
@MainActor
final class FirmwareNotice {
    static let key = "firmware-ready"

    private let firmware: FirmwareStore
    private let notices: LaunchNotices
    private let defaults: UserDefaults
    private let review: @MainActor (_ deviceID: String) -> Void
    private var connected: Set<String> = []
    private var failedReads = 0

    init(firmware: FirmwareStore, notices: LaunchNotices = .shared, defaults: UserDefaults = .standard,
         review: @escaping @MainActor (_ deviceID: String) -> Void) {
        self.firmware = firmware
        self.notices = notices
        self.defaults = defaults
        self.review = review
    }

    /// Reads the firmware when a Pro or Dot appears, and at no other time. A
    /// read that fails is tried again up to twice.
    @discardableResult
    func devicesChanged(_ devices: [CoreDevice], live: Bool) -> Task<Void, Never>? {
        guard live else { return nil }
        let now = Set(devices.filter {
            ($0.kind == "pro" || $0.kind == "dot") && $0.enabled != false && $0.connected == true
        }.map(\.id))
        let appeared = now.subtracting(connected)
        connected = now
        guard !appeared.isEmpty else { return nil }
        return Task {
            await firmware.refresh()
            if firmware.statusFailure == nil {
                failedReads = 0
            } else if failedReads < 2 {
                failedReads += 1
                connected.subtract(appeared)
            }
            offer()
        }
    }

    private func offer() {
        guard let status = firmware.status, firmware.statusFailure == nil, !firmware.anyJobRunning else { return }
        let ready = status.devices.filter { $0.mounted && $0.canUpdate && $0.updateAvailable == true && $0.latest != nil }
        guard let device = ready.first(where: { defaults.string(forKey: Self.toldKey($0.id)) != $0.latest }),
              let latest = device.latest else {
            if ready.isEmpty { notices.withdraw(key: Self.key) }
            return
        }
        let name = FirmwarePresenter.name(for: device, release: status.release(for: device.model), fallback: "SidePulse")
        // "Told" is saved when the panel shows it, so a notice lost with a
        // quit is said again.
        notices.say(.init(key: Self.key, text: "Firmware \(latest) is ready for your \(name)", actionTitle: "Review…",
                          onShown: { [defaults] in defaults.set(latest, forKey: Self.toldKey(device.id)) }) { [review] in
            review(device.id)
        })
    }

    static func toldKey(_ deviceID: String) -> String { "firmwareReadyTold.\(deviceID)" }
}

extension SettingsStore {
    /// Opens Lights with the review sheet over it. Nothing is sent until
    /// the person confirms there.
    func reviewFirmware(deviceID: String) {
        open(named: Page.devices.rawValue)
        let kind = firmware.status?.devices.first { $0.id == deviceID }?.model
        let entry = deviceEntries.first { $0.id == deviceID } ?? deviceEntries.first { $0.kind == kind }
        firmware.openSheet(deviceID: deviceID, settingsID: entry?.id ?? deviceID)
    }

    /// "Firmware 1.1.18 is available" under a device's name; nil when there
    /// is nothing to update.
    func firmwareLine(for device: DeviceEntry) -> String? {
        let card = firmware.cardState(settingsID: device.id, kind: device.kind, fallbackName: device.name)
        guard case .updateAvailable(_, let latest) = card.display else { return nil }
        return "Firmware \(latest) is available"
    }
}
