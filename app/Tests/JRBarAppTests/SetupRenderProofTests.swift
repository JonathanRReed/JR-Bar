import JRBarTestSupport
import Foundation
import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@MainActor
@Suite("Setup render proof", .renderProofAppearance)
struct SetupRenderProofTests {
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func firstRun() async throws {
        var model = SetupModel()
        model.monitorLive = { true }
        model.agents = {
            [SetupAgent(id: "claude", name: "Claude Code", detected: true, hookStatus: "ok"),
             SetupAgent(id: "codex", name: "Codex", detected: true, hookStatus: "missing")]
        }
        model.refreshPermissions = { _ in [.notifications: .needed] }
        let store = SetupStore(model: model, load: { SetupState() }, persist: { _ in })
        await store.refreshPermissions()
        for step in SetupStore.Step.allCases {
            store.jump(to: step)
            try WindowsRenderProofTests.write("first-run-\(step.rawValue)", size: SetupWindowController.contentSize, plate: .glass) {
                SetupView(store: store)
            }
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled), arguments: [SetupPermissionStatus.granted, .denied])
    func permissionRows(status: SetupPermissionStatus) async throws {
        var model = SetupModel()
        model.refreshPermissions = { permissions in
            Dictionary(uniqueKeysWithValues: permissions.map { ($0, status) })
        }
        let store = SetupStore(model: model, load: { SetupState() }, persist: { _ in })
        await store.refreshPermissions(Set(SetupPermission.allCases))
        try WindowsRenderProofTests.write("permission-rows-\(status.rawValue)", size: CGSize(width: 760, height: 1080)) {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(SetupPermission.allCases) { permission in
                    SetupPermissionRow(store: store, permission: permission)
                    Divider()
                }
            }
            .padding(24)
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled),
          arguments: [LoginItemState.notRegistered, .enabled, .requiresApproval])
    func keepRunning(login: LoginItemState) async throws {
        var model = SetupModel()
        model.monitorLive = { true }
        model.refreshPermissions = { _ in [.notifications: .needed] }
        let settings = SettingsStore(core: CoreModel(socketPath: "/nonexistent-\(UUID()).sock"))
        settings.loginItemStateReader = { login }
        settings.loginItemChange = { _ in }
        let store = SetupStore(model: model, load: { SetupState() }, persist: { _ in })
        store.settings = settings
        await store.refreshPermissions()
        await settings.refreshLaunchAtLogin().value
        for step in [SetupStore.Step.permissions, .done] {
            store.jump(to: step)
            try WindowsRenderProofTests.write("keep-running-\(step.rawValue)-\(login)", size: SetupWindowController.contentSize, plate: .glass) {
                SetupView(store: store)
            }
        }
        try WindowsRenderProofTests.write("keep-running-settings-\(login)", size: CGSize(width: 620, height: 110)) {
            Form { Section("Startup") { LoginItemRow(store: settings) } }.formStyle(.grouped)
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func recoveryStates() throws {
        try WindowsRenderProofTests.write("service-stopped", size: CGSize(width: 560, height: 100)) {
            ServiceStoppedBanner(restart: {}).padding()
        }
        try WindowsRenderProofTests.write("first-agent-empty", size: CGSize(width: 560, height: 240)) {
            FirstAgentEmptyState()
        }
    }
}
