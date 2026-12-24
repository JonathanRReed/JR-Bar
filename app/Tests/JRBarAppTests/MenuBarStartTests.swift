import AppKit
import JRBarCore
import Testing
@testable import JRBarApp

/// The Menu Bar utility switched on the way the app switches it on, on a
/// made-up bar with a clock cranked by hand (`StartedBar`).
@MainActor
@Suite("Menu Bar — started", .serialized, .hangGuard)
struct MenuBarStartTests {
    typealias Item = CalmBar.Item

    private func app(_ name: String, width: CGFloat = 26, title: String? = nil) -> Item {
        .init(id: name, owner: name, width: width, title: title)
    }

    private let wifi = Item(id: "Wi-Fi", owner: "Control Center", width: 26)
    private let battery = Item(id: "Battery", owner: "Control Center", width: 40)

    /// The rules no moment may break. `writes` is how often the icon may
    /// change its length, which is every movement a person sees; `lost` how
    /// long an icon may be neither in sight nor in the list.
    private func check(_ bar: StartedBar, _ name: String, writes most: Int, lost longest: TimeInterval = 0,
                       missing: TimeInterval = 0) {
        let model = bar.bar
        let worst = bar.lost.filter { $0.value > 0 }.sorted { $0.value > $1.value }.map { "\($0.key) \($0.value) s" }
        print("START | \(name) | writes \(model.writes.map(\.length)) | folds \(model.folds) | icon off the bar "
            + "\(model.longestMissing) s | out of reach \(worst.prefix(4)) | system \(bar.systemTouched.sorted())")
        #expect(model.writes.count <= most, "\(name): \(model.writes)")
        #expect(bar.lost.values.allSatisfy { $0 <= longest }, "\(name): out of sight and not in the list: \(worst)")
        #expect(bar.systemTouched.isEmpty, "\(name): a system icon was hidden")
        #expect(bar.noWayIn == 0, "\(name): hidden icons with no way to them")
        #expect(model.folds == 0, "\(name): the icon fell back to its narrow face")
        #expect(model.longestMissing <= missing, "\(name): the icon was off the bar")
        #expect(model.drawn && model.length >= model.face, "\(name): the icon is back in full")
        #expect(bar.utility.host === bar.icon, "\(name): still the one icon")
    }

    // MARK: The icon's own menu and its clicks

    @Test("with nothing hidden a click shows a menu, every row of it, and its rows act")
    func clickWithNothingHidden() async throws {
        let bar = StartedBar()
        bar.settings.profiles = [.init(id: "work", name: "Work")]
        bar.bar.left = []
        bar.bar.rightItems = [wifi, app("Beta"), app("Alpha")]
        await bar.start()
        bar.click()
        let menu = try #require(bar.menus.first, "the click answered with nothing")
        let rows = menu.items.map { $0.isSeparatorItem ? "—" : $0.title }
        #expect(rows == ["Open Hidden Items List", "—", "Hide in the Menu Bar", "Alpha", "Beta",
                         "—", "Profile", "None", "Work"])
        let work = try #require(menu.items.last), alpha = menu.items[3]
        _ = (alpha.target as? NSObject)?.perform(alpha.action, with: alpha)
        #expect(bar.notes.count == 1, "the row says how Alpha is hidden")
        _ = (work.target as? NSObject)?.perform(work.action, with: work)
        #expect(bar.utility.activeProfileID == "work")
        await bar.end()
    }

    @Test("the icon's menu names every hidden icon")
    func menuNamesHiddenIcons() async throws {
        let bar = StartedBar()
        await bar.start()
        let menu = try #require(bar.utility.hiddenItemsMenu())
        #expect(menu.items.map(\.title).filter { !$0.isEmpty }.prefix(4)
            == ["Reveal Hidden Items", "Open Hidden Items List", "Alpha", "Beta"])
        await bar.end()
    }

    @Test("Show hidden items opens the list when every hidden icon is always hidden")
    func onlyAlwaysHidden() async {
        let bar = StartedBar()
        bar.settings.sections = ["Alpha": .alwaysHidden]
        bar.bar.left = []
        bar.bar.rightItems = [wifi, app("Alpha")]
        await bar.start()
        #expect(bar.listed == ["Alpha"] && !bar.inSight("Alpha"))
        #expect(bar.icon.canShowHiddenItems?() == true)
        bar.icon.showHiddenItemsAction?()
        #expect(bar.utility.bar.isOpen)
        await bar.end()
    }

    @Test("an icon that changed is shown for the seconds the person chose, then folds back, every time",
          arguments: [1.0, 4.0])
    func shownForAnUpdate(seconds: Double) async {
        let bar = StartedBar()
        bar.settings.showForUpdates = true
        bar.settings.rehideSeconds = seconds
        bar.bar.left = [app("Alpha", title: "1 message"), app("Beta")]
        await bar.start()
        for count in 2...3 {
            bar.bar.left[0].title = "\(count) messages"
            var shown = 0.0
            for _ in 0..<40 {
                await bar.run(0.5)
                if bar.inSight("Alpha") { shown += 0.5 }
            }
            print("START | change \(count), \(seconds) s chosen | in sight for \(shown) s")
            #expect(shown >= seconds && shown <= seconds + 1.5, "change \(count) was in sight for \(shown) s")
            #expect(bar.utility.hider.revealed.isEmpty, "change \(count) stays out")
            #expect(!bar.inSight("Alpha") && bar.listed.contains("Alpha"))
        }
        check(bar, "shown for two updates", writes: 4)
        await bar.end()
    }

    @Test("a rule that shows hidden icons keeps them in sight for its own seconds", arguments: [1.0, 4.0])
    func shownByARule(seconds: Double) async {
        let bar = StartedBar()
        bar.bar.left = [app("Alpha"), app("Beta")]
        await bar.start()
        bar.utility.menuBarActions(bar.utility.actions, revealFor: seconds)
        var shown = 0.0
        for _ in 0..<40 {
            await bar.run(0.5)
            if bar.inSight("Alpha") { shown += 0.5 }
        }
        #expect(shown >= seconds && shown <= seconds + 1.5, "in sight for \(shown) s")
        #expect(bar.utility.hider.revealed.isEmpty)
        await bar.end()
    }

    @Test("hiding the icons by hand ends a rule's reveal for good")
    func ruleEndedByHand() async {
        let bar = StartedBar()
        bar.bar.left = [app("Alpha"), app("Beta")]
        await bar.start()
        bar.utility.menuBarActions(bar.utility.actions, revealFor: 4)
        bar.click()
        await bar.run(20)
        #expect(bar.utility.hider.revealed.isEmpty && !bar.inSight("Alpha"))
        await bar.end()
    }

    // MARK: Moments

    @Test("ten icons come and go within two seconds")
    func tenIconsChurn() async {
        let bar = StartedBar()
        await bar.start()
        let (left, right) = (bar.bar.left, bar.bar.rightItems)
        for beat in 0..<4 {
            let here = (0..<10).filter { ($0 + beat).isMultiple(of: 2) }.map { app("Guest \($0)") }
            bar.bar.left = left + here.prefix(3)
            bar.bar.rightItems = right + here.dropFirst(3)
            await bar.run(0.5)
        }
        (bar.bar.left, bar.bar.rightItems) = (left, right)
        await bar.run(60)
        // Ten more icons do not fit: while they are there macOS has no room for ours.
        check(bar, "ten icons churn", writes: 0, lost: 3, missing: 2)
        #expect(Set(bar.listed) == ["Alpha", "Beta"])
        await bar.end()
    }

    @Test("the bar gets too narrow for the space, and wide again")
    func narrowAndWide() async {
        let bar = StartedBar()
        await bar.start()
        bar.bar.menuRight = 940
        await bar.run(60)
        check(bar, "too narrow", writes: 1, missing: 4)
        bar.forgetCounts()
        bar.bar.menuRight = 700
        await bar.run(700)
        check(bar, "wide again", writes: 1)
        #expect(!bar.inSight("Alpha") && !bar.inSight("Beta"))
        await bar.end()
    }

    @Test("an app quits while the list is open")
    func quitWhileListOpen() async {
        let bar = StartedBar(settings: MenuBarSettings(enabled: true, revealStyle: .bar))
        await bar.start()
        bar.click()
        #expect(bar.utility.bar.isOpen && Set(bar.listed) == ["Alpha", "Beta"])
        bar.bar.left.removeFirst()
        await bar.run(6)
        #expect(bar.utility.bar.isOpen && bar.listed == ["Beta"], "the list stays and lets Alpha go")
        bar.bar.left = []
        await bar.run(6)
        #expect(bar.listed.isEmpty)
        bar.click()
        #expect(!bar.utility.bar.isOpen, "the click closes the empty list")
        await bar.run(20)
        check(bar, "quit while the list is open", writes: 0)
        bar.click()
        #expect(bar.menus.count == 1)
        await bar.end()
    }

    @Test("sleep and wake with icons hidden: they stay hidden, and the icon's place is checked once")
    func sleepAndWake() async {
        let bar = StartedBar()
        await bar.start()
        #expect(bar.utility.hider.wake.verdict == .clear)
        let (left, right) = (bar.bar.left, bar.bar.rightItems)
        bar.say(NSWorkspace.willSleepNotification)
        bar.say(NSWorkspace.screensDidSleepNotification)
        await bar.run(30)
        (bar.bar.left, bar.bar.rightItems) = ([], [])
        bar.say(NSWorkspace.didWakeNotification)
        bar.say(NSWorkspace.screensDidWakeNotification)
        #expect(bar.utility.hider.wake.verdict == .settling, "the wake asks for a check")
        await bar.run(1)
        bar.bar.rightItems = right
        await bar.run(1)
        bar.bar.left = left
        await bar.run(60)
        #expect(bar.utility.hider.wake.verdict == .clear)
        check(bar, "sleep and wake", writes: 0, lost: 3)
        #expect(Set(bar.listed) == ["Alpha", "Beta"])
        await bar.end()
    }

    @Test("a display is added and taken away")
    func displayComesAndGoes() async {
        let bar = StartedBar()
        await bar.start()
        let home = (row: bar.bar.row, notch: bar.bar.notchRight, right: bar.bar.restRight)
        bar.bar.row = CGRect(x: 0, y: 0, width: 1920, height: 24)
        (bar.bar.notchRight, bar.bar.restRight) = (nil, 1_515)
        bar.utility.hider.displaysChanged()
        await bar.run(60)
        check(bar, "display added", writes: 1, missing: 4)
        #expect(!bar.inSight("Alpha") && !bar.inSight("Beta"))
        bar.forgetCounts()
        (bar.bar.row, bar.bar.notchRight, bar.bar.restRight) = home
        bar.utility.hider.displaysChanged()
        await bar.run(60)
        // Longer than the new screen draws, the icon waits out the change (0.35 s), the quiet (2.5 s)
        // and the bar holding still (1.5 s), each up to the next look.
        check(bar, "display taken away", writes: 1, missing: 5.5)
        #expect(bar.utility.lastPlan.hiddenCovers.isEmpty, "the space is back, so nothing is left there to cover")
        #expect(!bar.inSight("Alpha") && !bar.inSight("Beta"))
        await bar.end()
    }

    @Test("switched off everything is back, switched on it hides again")
    func offAndOn() async {
        let bar = StartedBar()
        await bar.start()
        bar.utility.isOn = false
        await bar.run(10)
        #expect(!bar.utility.running && bar.bar.length == bar.bar.face)
        #expect(bar.bar.isDrawn("Alpha") && bar.bar.isDrawn("Beta"), "nothing is left hidden")
        #expect(bar.bar.writes.count == 1)
        bar.forgetCounts()
        bar.utility.isOn = true
        await bar.run(40)
        check(bar, "switched on again", writes: 2, lost: 3)
        #expect(!bar.inSight("Alpha") && !bar.inSight("Beta"))
        await bar.end()
    }

    @Test("a relaunch with icons hidden hides the same ones")
    func relaunch() async {
        let first = StartedBar()
        first.bar.left.append(app("Gamma"))
        await first.start()
        let listed = first.listed
        #expect(Set(listed) == ["Alpha", "Beta", "Gamma"])
        await first.end()
        let second = StartedBar(settings: first.settings)
        second.bar.left = first.bar.left
        second.bar.setLength(second.bar.face)
        second.bar.forgetCounts()
        second.utility.applySettings()
        await second.run(40)
        check(second, "relaunch", writes: 2, lost: 3)
        #expect(second.listed == listed)
        await second.end()
    }

    @Test("the battery and Wi-Fi left of the icon stay in sight")
    func systemIconsStay() async {
        let bar = StartedBar()
        bar.bar.left = [app("Alpha"), wifi, battery]
        bar.bar.rightItems = [app("Beta")]
        await bar.start()
        await bar.run(30)
        check(bar, "system icons left of the icon", writes: 0)
        await bar.end()
    }

    @Test("a listing no app answered is asked for again once the icon has changed its width")
    func refusedRefreshIsAskedAgain() async {
        let bar = StartedBar(settings: MenuBarSettings(enabled: true, rehideMode: .untilClick))
        await bar.start()
        let hider = bar.utility.hider
        bar.answering = false
        bar.click()
        await bar.run(6)
        #expect(bar.asks > 0 && !hider.hasFreshControlListing, "nobody answered")
        // The width changes while a full-screen app hides the bar.
        bar.showing = false
        bar.click()
        await bar.run(4)
        let before = bar.asks
        bar.showing = true
        await bar.run(4)
        #expect(bar.asks > before, "back on screen, the new width is read")
        bar.answering = true
        await bar.run(10)
        #expect(hider.hasFreshControlListing && !bar.inSight("Alpha"))
        await bar.end()
    }

    // MARK: Allowing the list of switches

    @Test("allowing macOS's list answers yes and is remembered; anything else answers no")
    func allowingTheList() throws {
        let folder = FileManager.default.temporaryDirectory.appending(path: "jrbar-switch-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let list = folder.appending(path: "list.plist"), other = folder.appending(path: "other.plist")
        for file in [list, other] { try Data().write(to: file) }
        let bookmark = folder.appending(path: "kept.bookmark")
        let file = MenuBarSwitchFile(bookmark: bookmark)
        #expect(!file.askForAccess(to: list) { nil }, "the person closed the panel")
        #expect(!file.askForAccess(to: list) { other })
        #expect(!FileManager.default.fileExists(atPath: bookmark.path))
        #expect(file.askForAccess(to: list) { list })
        #expect(FileManager.default.fileExists(atPath: bookmark.path), "the permission is kept for the next launch")
    }
}
