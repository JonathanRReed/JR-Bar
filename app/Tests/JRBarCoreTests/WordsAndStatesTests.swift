import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarCore

/// The words every surface shares for Settings pages, the stopped service and
/// how long a toast stays. Pure values, so nothing here waits on a clock.
@Suite("Words and states")
struct WordsAndStatesTests {
    // MARK: Settings page names

    @Test("the sidebar names are six distinct words and Advanced is the one sheet a path may enter")
    func pageNames() {
        #expect(SettingsPageNames.sidebar == ["General", "Agents", "Alerts", "Lights", "Notch & Tools", "Toys"])
        #expect(Set(SettingsPageNames.sidebar).count == SettingsPageNames.sidebar.count)
        #expect(SettingsPageNames.reachable == SettingsPageNames.sidebar + ["Advanced"])
    }

    @Test("a path into Settings is spelled one way")
    func pagePath() {
        #expect(SettingsPageNames.path(SettingsPageNames.lights) == "Settings › Lights")
        #expect(SettingsPageNames.path(SettingsPageNames.notchAndTools, "Keep Awake") == "Settings › Notch & Tools › Keep Awake")
    }

    // MARK: The one offline state

    private static let stopped: [(CoreModel.Connection, CoreSupervisor.State?)] = [
        (.idle, .stopped),
        (.disconnected(reason: "connection refused"), nil),
        (.disconnected(reason: "No such file or directory"), nil),
        (.connecting(attempt: 3), nil),
        (.connecting(attempt: 1), .backingOff(failures: 2, delay: 5)),
        (.connected, .crashed(failures: 5)),
    ]

    @Test("every stopped state has the same headline and the same action")
    func oneHeadlineOneAction() {
        for (connection, supervisor) in Self.stopped {
            #expect(MonitorWords.isOffline(connection, supervisor: supervisor), "\(connection) \(String(describing: supervisor))")
            let notice = MonitorWords.offlineNotice(connection, supervisor: supervisor)
            #expect(notice.title == MonitorWords.headline(connection, supervisor: supervisor))
            var retrying = false
            if case .connecting = connection, supervisor == nil { retrying = true }
            #expect(notice.title == (retrying ? "Reconnecting…" : "Background service stopped"), "\(connection)")
            #expect(notice.actionTitle == "Restart background service")
            #expect(!notice.detail.isEmpty)
            #expect(notice.detail.hasSuffix("."), "\(notice.detail)")
            #expect(!notice.detail.contains("socket"), "\(notice.detail)")
        }
    }

    @Test("a service that is there but will not answer is never called stopped")
    func unavailableIsNotStopped() {
        for raw in ["permission denied", "refusing socket owned by uid 501", "core sent no hello within 5 s", "Operation timed out"] {
            let notice = MonitorWords.offlineNotice(.disconnected(reason: raw))
            #expect(notice.title == "Background service unavailable", "\(raw)")
            #expect(notice.actionTitle == "Restart background service")
        }
        #expect(MonitorWords.headline(.disconnected(reason: "permission denied"), supervisor: .crashed(failures: 3))
                == "Background service stopped")
    }

    @Test("a service still coming up is progress, not an outage")
    func startingIsNotOffline() {
        #expect(!MonitorWords.isOffline(.connecting(attempt: 1)))
        #expect(!MonitorWords.isOffline(.connecting(attempt: 2)))
        #expect(!MonitorWords.isOffline(.connected))
        #expect(MonitorWords.phase(.connecting(attempt: 1), hasState: false) == .starting)
        #expect(MonitorWords.phase(.connected, hasState: false) == .starting)
        #expect(MonitorWords.phase(.connected, hasState: true) == .live)
        #expect(MonitorWords.phase(.idle, hasState: false) == .offline)
    }

    @Test("nothing is called stopped without evidence that it stopped")
    func stoppedNeedsEvidence() {
        #expect(MonitorWords.headline(.connecting(attempt: 1)) == MonitorWords.starting)
        #expect(MonitorWords.headline(.idle) == MonitorWords.unavailable)
        for raw in ["core closed the socket", "Connection reset by peer", "Broken pipe",
                    "hello uses protocol version 2, expected 1", "stopped", "something new"] {
            let connection = CoreModel.Connection.disconnected(reason: raw)
            #expect(MonitorWords.headline(connection, hasState: true) == MonitorWords.unavailable, "\(raw)")
            #expect(MonitorWords.headline(connection, supervisor: .stopped) == MonitorWords.label, "\(raw)")
        }
        #expect(MonitorWords.reason("Connection reset by peer") == "The background service closed the connection.")
        #expect(MonitorWords.reason("Broken pipe") == "The background service closed the connection.")
        #expect(MonitorWords.reason("hello uses protocol version 2, expected 1") == MonitorWords.sentence)
        for raw in ["core closed the socket", "connection refused", "something new"] {
            #expect(MonitorWords.headline(.disconnected(reason: raw), supervisor: .running(pid: 7), hasState: true)
                    == "Background service unavailable", "its process is running: \(raw)")
        }
        // Not listening yet, before the first update, is starting.
        #expect(MonitorWords.headline(.disconnected(reason: "connection refused"), supervisor: .running(pid: 7))
                == MonitorWords.starting)
    }

    @Test("a socket JR-Bar may not open says so instead of only retrying", .hangGuard)
    func permissionRefusalReachesTheApp() async throws {
        let folder = (NSTemporaryDirectory() as NSString).appendingPathComponent("jr-\(UUID().uuidString.prefix(8))")
        try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o000])
        defer {
            try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: folder)
            try? FileManager.default.removeItem(atPath: folder)
        }
        let log = CoreClientTests.EventLog()
        let client = CoreClient(socketPath: folder + "/c.sock") { log.add($0) }
        client.start()
        defer { client.stop() }
        let heard = await CoreClientTests.wait { !log.disconnectReasons.isEmpty || log.connectAttempts > 2 }
        #expect(heard)
        let reason = try #require(log.disconnectReasons.first, "the refusal never reached the app")
        #expect(MonitorWords.headline(.disconnected(reason: reason)) == "Background service unavailable")
    }

    @Test("the cause line says why the service stopped, from the supervisor first")
    func causeLine() {
        #expect(MonitorWords.offlineCause(.disconnected(reason: "connection refused")) == "The background service is not running.")
        #expect(MonitorWords.offlineCause(.connected, supervisor: .crashed(failures: 5)) == "The background service crashed 5 times.")
        #expect(MonitorWords.offlineCause(.connected, supervisor: .crashed(failures: 1)) == "The background service crashed once.")
        #expect(MonitorWords.offlineCause(.idle, supervisor: .backingOff(failures: 1, delay: 4))
                == "The background service stopped. A restart is scheduled.")
    }

    @Test("what a surface still shows is said once, after the cause")
    func keptReadings() {
        let notice = MonitorWords.offlineNotice(.disconnected(reason: "connection refused"), kept: MonitorWords.keptLine("readings"))
        #expect(notice.detail == "The background service is not running. Showing the last readings it reported.")
        #expect(MonitorWords.waitingFor("Usage") == "Usage will show here once the background service is running.")
    }

    @Test("the status item's tooltip points at the action by its own name")
    func menuHint() {
        let hint = MonitorWords.menuHint(.disconnected(reason: "connection refused"))
        #expect(hint == "Background service stopped. The background service is not running. Choose Restart background service in this menu.")
        #expect(MonitorWords.menuHint(.idle, supervisor: .crashed(failures: 10)).contains("crashed 10 times"))
    }

    // MARK: Toast life

    @Test("a short confirmation stays at the floor and a sentence to read stays longer")
    func toastLife() {
        #expect(ToastLife.seconds("Copied", kind: .confirmation) == ToastLife.floor)
        let sentence = "Nothing was sent. The agent already moved on, so open the session to see what it needs."
        let reading = ToastLife.seconds(sentence)
        #expect(reading > 5 && reading <= ToastLife.ceiling, "\(reading)")
        #expect(reading == min(ToastLife.ceiling, ToastLife.floor + ToastLife.perCharacter * Double(sentence.count)))
    }

    @Test("a refusal and a toast with a button never leave faster than they can be read or pressed")
    func refusalsAndActions() {
        #expect(ToastLife.seconds("No", kind: .refusal) == ToastLife.refusalFloor)
        #expect(ToastLife.seconds("Open", kind: .message, hasAction: true) == ToastLife.actionFloor)
        #expect(ToastLife.seconds(String(repeating: "word ", count: 200), kind: .message) == ToastLife.ceiling)
    }

    @Test("a toast to read waits for the pointer or focus on it; a brief confirmation does not")
    func waitsForReader() {
        #expect(!ToastLife.waitsForReader("Copied", kind: .confirmation, hasAction: false))
        #expect(ToastLife.waitsForReader("Copied", kind: .confirmation, hasAction: true))
        #expect(ToastLife.waitsForReader("A sentence long enough that it takes a moment to read it through.", kind: .message, hasAction: false))
    }

    @Test("a longer confirmation is read like a message")
    func longConfirmation() {
        let text = "Cleared 12 completed sessions from the list"
        #expect(text.count > ToastLife.confirmationLength)
        #expect(ToastLife.seconds(text, kind: .confirmation) == ToastLife.seconds(text, kind: .message))
    }

    // MARK: Protected settings, without the internal terms

    @Test("the protected-settings screens say what it means for the person, never seal or key")
    func sealWords() {
        let problems: [SettingsSealKeyProblem] = [.needsApproval, .denied, .failed(-25300)]
        var lines = problems.map(\.sentence)
        let notices: [SettingsSealNotice] = [
            .ignoredChange(names: ["Webhook address"], canKeep: true),
            .keychainUnavailable(.denied), .notSealed(reason: nil),
            .notSealed(reason: "The background service could not protect these settings."),
        ]
        for notice in notices { lines += [notice.title, notice.detail] }
        for line in lines {
            // Whole words: "Keychain" is macOS's own name and stays.
            let words = line.lowercased().split { !$0.isLetter }.map(String.init)
            for word in ["seal", "sealed", "sealing", "record", "key", "keys"] {
                #expect(!words.contains(word), "\(line) says \(word)")
            }
        }
        for notice in notices where notice.title.hasPrefix("Settings are not protected") {
            #expect(!notice.detail.isEmpty)
        }
    }
}
