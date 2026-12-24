import Foundation
import JRBarTestSupport
import JRBarCore
import ServiceManagement
import Testing
@testable import JRBarApp

@Suite("Login item state", .serialized, .hangGuard)
@MainActor
struct LoginItemStateTests {
    private final class Probe: @unchecked Sendable {
        private let lock = NSLock()
        private var writes: [Bool] = []
        private var readCount = 0
        private var onMain = false

        func changed(_ on: Bool) {
            lock.lock(); defer { lock.unlock() }
            writes.append(on)
            onMain = Thread.isMainThread
        }

        func read() {
            lock.lock(); defer { lock.unlock() }
            readCount += 1
        }

        var snapshot: (writes: [Bool], reads: Int, onMain: Bool) {
            lock.lock(); defer { lock.unlock() }
            return (writes, readCount, onMain)
        }
    }

    @Test func approvalIsARequestRatherThanEnabledStartup() {
        let approval = LoginItemState(SMAppService.Status.requiresApproval)
        #expect(approval == .requiresApproval)
        #expect(approval.isRequested)
        #expect(!approval.isEnabled)
        #expect(approval.subtitle.contains("Waiting for approval"))
        #expect(LoginItemState(.enabled).isEnabled)
        #expect(!LoginItemState(.notRegistered).isRequested)
        #expect(LoginItemState(.notFound).subtitle.contains("could not find"))
    }

    private func setup(_ probe: Probe, state: LoginItemState) -> (SetupStore, SettingsStore) {
        let settings = SettingsStore(core: CoreModel(socketPath: "/nonexistent-\(UUID()).sock"))
        settings.loginItemChange = { probe.changed($0) }
        settings.loginItemStateReader = { probe.snapshot.writes.last.map { $0 ? .enabled : .notRegistered } ?? state }
        let store = SetupStore(model: SetupModel(), load: { SetupState() }, persist: { _ in })
        store.settings = settings
        return (store, settings)
    }

    @Test func setupRegistersNothingUntilThePersonSaysYes() async {
        let probe = Probe()
        let (store, settings) = setup(probe, state: .notRegistered)
        store.present()
        await settings.refreshLaunchAtLogin().value
        while store.step != .done { store.goNext() }
        store.finish()
        #expect(probe.snapshot.writes.isEmpty, "walking past the question is not a yes")

        #expect(store.answerKeepRunning(false) == nil)
        #expect(store.keepRunningDeclined)
        #expect(probe.snapshot.writes.isEmpty, "Not now changes nothing")

        await store.answerKeepRunning(true)?.value
        #expect(probe.snapshot.writes == [true])
        #expect(settings.loginItemState == .enabled)
        #expect(!store.keepRunningDeclined)

        await store.answerKeepRunning(false)?.value
        #expect(probe.snapshot.writes == [true, false])
    }

    @Test func setupLeavesAnEarlierYesAlone() async {
        let probe = Probe()
        let (store, settings) = setup(probe, state: .enabled)
        await settings.refreshLaunchAtLogin().value
        #expect(store.answerKeepRunning(true) == nil)
        #expect(probe.snapshot.writes.isEmpty)
        #expect(store.summaryRows.contains { $0.text == "Keep JR-Bar running" && $0.ok })
    }

    @Test func everyStateMacOSReportsIsPassedOn() async {
        let probe = Probe()
        let (_, settings) = setup(probe, state: .requiresApproval)
        var heard: [LoginItemState] = []
        settings.onLoginItemState = { heard.append($0) }
        await settings.refreshLaunchAtLogin().value
        await settings.setLaunchAtLogin(true).value
        #expect(heard == [.requiresApproval, .enabled])
    }

    @Test func anOlderReadCannotReplaceTheLatestStatus() async {
        let started = TestSignal()
        let release = TestGate()
        defer { release.signal() }
        let store = SettingsStore(core: CoreModel())
        store.loginItemStateReader = {
            started.signal()
            release.wait()
            return .enabled
        }
        let old = store.refreshLaunchAtLogin()
        let startedResult = await started.wait()
        #expect(startedResult)
        store.loginItemStateReader = { .requiresApproval }
        await store.refreshLaunchAtLogin().value
        release.signal()
        await old.value
        #expect(store.loginItemState == .requiresApproval)
        #expect(!store.launchAtLogin)
        #expect(!store.launchAtLoginBusy)
    }

    @Test func registrationStaysOffMainAndIgnoresDuplicatePendingRequests() async {
        let started = TestSignal()
        let release = TestGate()
        defer { release.signal() }
        let probe = Probe()
        let store = SettingsStore(core: CoreModel())
        store.loginItemChange = { on in
            probe.changed(on)
            started.signal()
            release.wait()
        }
        store.loginItemStateReader = { probe.read(); return .requiresApproval }
        let first = store.setLaunchAtLogin(true)
        let startedResult = await started.wait()
        #expect(startedResult)
        let duplicate = store.setLaunchAtLogin(true)
        let refresh = store.refreshLaunchAtLogin()
        #expect(store.launchAtLoginBusy)
        #expect(!store.launchAtLogin)
        #expect(probe.snapshot.reads == 0)
        release.signal()
        await first.value
        await duplicate.value
        await refresh.value
        #expect(probe.snapshot.writes == [true])
        #expect(!probe.snapshot.onMain)
        #expect(probe.snapshot.reads == 1)
        #expect(store.loginItemState == .requiresApproval)
        #expect(!store.launchAtLogin)
        #expect(!store.launchAtLoginBusy)

        store.loginItemChange = { probe.changed($0) }
        store.loginItemStateReader = { .notRegistered }
        await store.setLaunchAtLogin(false).value
        #expect(probe.snapshot.writes == [true, false])
        #expect(!store.loginItemState.isRequested)
    }

    @Test func failureShowsTheActualStateRatherThanTheRequestedValue() async {
        let store = SettingsStore(core: CoreModel())
        store.loginItemChange = { _ in
            throw NSError(domain: "example.test", code: 1,
                          userInfo: [NSLocalizedDescriptionKey: "Registration refused"])
        }
        store.loginItemStateReader = { .notRegistered }
        await store.setLaunchAtLogin(true).value
        #expect(!store.launchAtLogin)
        #expect(store.loginItemState == .notRegistered)
        #expect(store.launchAtLoginError == "Registration refused")
        #expect(!store.launchAtLoginBusy)

        store.loginItemStateReader = { .enabled }
        await store.refreshLaunchAtLogin().value
        #expect(store.launchAtLogin)
        #expect(store.launchAtLoginError == nil)
    }

    @Test func cancelingAReadReleasesThePendingControl() async {
        let started = TestSignal()
        let release = TestGate()
        defer { release.signal() }
        let store = SettingsStore(core: CoreModel())
        store.loginItemStateReader = {
            started.signal()
            release.wait()
            return .enabled
        }
        let read = store.refreshLaunchAtLogin()
        let startedResult = await started.wait()
        #expect(startedResult)
        read.cancel()
        release.signal()
        await read.value
        #expect(!store.launchAtLoginBusy)
        #expect(store.loginItemState == .unknown)
    }
}
