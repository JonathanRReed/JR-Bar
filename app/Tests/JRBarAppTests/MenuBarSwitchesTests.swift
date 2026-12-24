import Foundation
import Testing
@testable import JRBarApp

/// The promises the switches keep, each against a fake list.
@MainActor
@Suite struct MenuBarSwitchesTests {
    private let chat = "net.example.chat", clip = "net.example.clip", vpn = "net.example.vpn"
    private let store = FakeSwitchStore(SwitchFixture.bar)
    private let records = FakeSwitchRecords()
    private var engine: MenuBarSwitches { MenuBarSwitches(store: store, records: records) }

    @Test func hidingThenRestoringLeavesTheListAsItWas() {
        let before = store.root
        let engine = engine
        let hidden = engine.sync(wanted: [chat, clip])
        #expect(hidden.problem == nil && hidden.off == [chat, clip])
        #expect(store.allowed(chat) == false && store.allowed(clip) == false)
        #expect(engine.restoreAll().off.isEmpty)
        #expect((store.root as NSArray).isEqual(to: before))
        #expect(records.record.apps.isEmpty)
    }

    @Test func theRecordIsSavedBeforeTheWrite() {
        var writesAtFirstSave: Int?
        records.onSave = { [store] in
            if writesAtFirstSave == nil {
                writesAtFirstSave = store.writes
                #expect($0.apps == ["net.example.chat": .switchingOff])
            }
        }
        _ = engine.sync(wanted: [chat])
        #expect(writesAtFirstSave == 0)
        #expect(store.writes == 1)
        #expect(records.record.apps == [chat: .off])
    }

    @Test func nothingChangingWritesNothing() {
        let engine = engine
        _ = engine.sync(wanted: [chat])
        _ = engine.sync(wanted: [chat])
        #expect(store.writes == 1)
    }

    @Test func aRecordThatCannotBeSavedHidesNothing() {
        records.savesFail = true
        #expect(engine.sync(wanted: [chat]).problem == .recordNotSaved)
        #expect(store.writes == 0)
    }

    @Test func aFullDiskStillLetsIconsBack() {
        let engine = engine
        _ = engine.sync(wanted: [chat])
        records.savesFail = true
        _ = engine.restoreAll()
        #expect(store.allowed(chat) == true)
    }

    @Test func anUnreadableRecordTouchesNothing() {
        records.unreadable = true
        #expect(engine.sync(wanted: [chat]).problem == .recordUnreadable)
        #expect(engine.restoreAll().problem == .recordUnreadable)
        #expect(store.writes == 0)
    }

    // MARK: A crash

    @Test func aCrashBeforeTheWriteIsNotReadAsAChoice() {
        records.record.apps = [chat: .switchingOff]
        let outcome = engine.sync(wanted: [chat])
        #expect(outcome.chosenOn.isEmpty)
        #expect(outcome.off == [chat] && store.allowed(chat) == false)

        store.set(chat, true)
        records.record.apps = [chat: .switchingOff]
        #expect(engine.restoreAll().chosenOn.isEmpty)
        #expect(store.allowed(chat) == true && records.record.apps.isEmpty)
    }

    @Test func aCrashAfterTheWriteIsRepairedFromTheRecord() {
        for state in [MenuBarSwitchRecord.State.switchingOff, .off, .switchingOn] {
            store.set(chat, false)
            records.record.apps = [chat: state]
            #expect(engine.restoreAll().off.isEmpty)
            #expect(store.allowed(chat) == true, "\(state)")
            #expect(records.record.apps.isEmpty)
        }
    }

    @Test func aCrashWhileRestoringKeepsThePick() {
        // The switch was already back on, and only the note was left behind.
        records.record.apps = [chat: .switchingOn]
        let outcome = engine.sync(wanted: [chat])
        #expect(outcome.chosenOn.isEmpty && outcome.off == [chat])
    }

    // MARK: Someone else writing

    @Test func aChangeBetweenPlanAndWriteIsKept() {
        // The first save comes after the plan and before the write.
        records.onSave = { [store, records] _ in
            records.onSave = nil
            store.add(SwitchFixture.entry("net.example.new"))
            store.set("net.example.clip", false)
        }
        let outcome = engine.sync(wanted: [chat])
        #expect(outcome.problem == nil && store.allowed(chat) == false)
        #expect(store.allowed("net.example.new") == true, "their new entry is still there")
        #expect(store.allowed(clip) == false, "and so is their switch")
        #expect(records.record.apps == [chat: .off], "theirs is not on our record")
        #expect(store.writes == 1)
    }

    @Test func aWriteThatIsUndoneIsTriedAgainThenReported() {
        store.afterWrite = { $0.set("net.example.chat", true); $0.afterWrite = nil }
        #expect(engine.sync(wanted: [chat]).problem == nil)
        #expect(store.writes == 2 && store.allowed(chat) == false)

        let stubborn = FakeSwitchStore(SwitchFixture.bar)
        stubborn.ignoresWrites = true
        let outcome = MenuBarSwitches(store: stubborn, records: FakeSwitchRecords()).sync(wanted: [chat])
        #expect(outcome.problem == .listKeepsChanging && outcome.off.isEmpty)
        #expect(stubborn.writes == MenuBarSwitches.attempts)
    }

    // MARK: What is not ours

    @Test func anAppThePersonSwitchedOffIsNeverTouched() {
        let engine = engine
        let outcome = engine.sync(wanted: [vpn, chat])
        #expect(outcome.obstacles == [vpn: .alreadyOff])
        #expect(outcome.off == [chat] && records.record.apps == [chat: .off])
        _ = engine.restoreAll()
        #expect(store.allowed(vpn) == false && store.allowed(chat) == true)
    }

    @Test func appleAndOurselvesAreNeverTouched() {
        let outcome = engine.sync(wanted: ["com.apple.Passwords", "com.jonathanreed.jrbar"])
        #expect(outcome.obstacles == ["com.apple.Passwords": .shared, "com.jonathanreed.jrbar": .shared])
        #expect(store.writes == 0 && records.record.apps.isEmpty)
    }

    @Test func anAppMacOSHasNotListedIsHiddenOnceItIs() {
        let engine = engine
        #expect(engine.sync(wanted: ["net.example.late"]).obstacles == ["net.example.late": .noSwitch])
        #expect(store.writes == 0)
        store.add(SwitchFixture.entry("net.example.late"))
        #expect(engine.sync(wanted: ["net.example.late"]).off == ["net.example.late"])
    }

    // MARK: The person's own switch wins

    @Test func aSwitchTurnedBackOnInSystemSettingsStaysOn() {
        let engine = engine
        _ = engine.sync(wanted: [chat, clip])
        store.set(chat, true)
        // One more app is hidden in the same change: the choice must survive
        // the write too.
        store.beforeRead[store.reads + 2] = { $0.add(SwitchFixture.entry("net.example.new")) }
        let outcome = engine.sync(wanted: [chat], settingsOpen: true)
        #expect(outcome.chosenOn == [chat])
        #expect(store.allowed(chat) == true && store.allowed(clip) == true)
        #expect(records.record.apps.isEmpty)
    }

    @Test func aSwitchTurnedBackOnWhileJRBarWasAwayStaysOn() {
        records.record.apps = [chat: .off]
        let outcome = engine.sync(wanted: [chat])
        #expect(outcome.chosenOn == [chat] && store.writes == 0)
    }

    @Test func macOSTurningOneBackOnIsUndoneOnceOnly() {
        let engine = engine
        _ = engine.sync(wanted: [chat])
        store.set(chat, true)
        let again = engine.sync(wanted: [chat])
        #expect(again.chosenOn.isEmpty && store.allowed(chat) == false)
        store.set(chat, true)
        #expect(engine.sync(wanted: [chat]).chosenOn == [chat], "whoever insists wins")
        #expect(store.allowed(chat) == true)
    }

    @Test func anEntryMacOSMakesAgainIsNotAChoice() {
        let engine = engine
        _ = engine.sync(wanted: [chat])
        store.remove(chat)
        #expect(engine.sync(wanted: [chat]).obstacles == [chat: .noSwitch])
        store.add(SwitchFixture.entry(chat))
        let outcome = engine.sync(wanted: [chat], settingsOpen: true)
        #expect(outcome.chosenOn.isEmpty && outcome.off == [chat])
    }

    // MARK: Nothing to go on

    @Test func anUnknownFormatOrNoAccessWritesNothing() {
        let engine = engine
        _ = engine.sync(wanted: [chat])
        let writes = store.writes
        let cases: [(MenuBarSwitchReading, MenuBarSwitches.Problem)] = [
            (.noAccess, .noAccess), (.noList, .noList), (.unsupported, .unsupported),
            (.list(Data("?".utf8)), .unknownFormat)]
        for (reading, problem) in cases {
            store.reading = reading
            let outcome = engine.restoreAll()
            #expect(outcome.problem == problem)
            #expect(outcome.off == [chat], "the card can still name what is off")
        }
        #expect(store.writes == writes && records.record.apps == [chat: .off])
    }

    @Test func oneSwitchForSeveralHelpersMovesOnce() {
        let f = SwitchFixture.self
        let suite = FakeSwitchStore(f.bar + f.entry("net.example.suite",
                                                    places: [f.app("net.example.a"), f.app("net.example.b")]))
        let engine = MenuBarSwitches(store: suite, records: records)
        let outcome = engine.sync(wanted: ["net.example.suite"])
        #expect(outcome.off == ["net.example.suite"])
        #expect(outcome.list?.entries["net.example.suite"]?.covers("net.example.b") == true)
        _ = engine.restoreAll()
        #expect(suite.allowed("net.example.suite") == true)
    }

    // MARK: The record file

    @Test func theRecordFileKeepsAndClearsItself() throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let url = folder.appending(path: "record.json")
        let file = MenuBarSwitchRecordFile(url: url)
        #expect(try file.load().apps.isEmpty)
        #expect(file.save(MenuBarSwitchRecord(apps: [chat: .off, clip: .gone])))
        #expect(try MenuBarSwitchRecordFile(url: url).load().apps == [chat: .off, clip: .gone])
        #expect(file.save(MenuBarSwitchRecord()))
        #expect(!FileManager.default.fileExists(atPath: url.path))
        try Data("half a fi".utf8).write(to: url)
        #expect(throws: (any Error).self) { try file.load() }
    }

    /// The record is what puts the icons back after a crash, so a disk that refuses it must be believed.
    @Test func aRecordFileThatCannotBeWrittenSaysSo() throws {
        let blocked = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: blocked) }
        try Data("a file where the folder should be".utf8).write(to: blocked)
        let file = MenuBarSwitchRecordFile(url: blocked.appending(path: "record.json"))
        #expect(!file.save(MenuBarSwitchRecord(apps: [chat: .off])))
    }
}
