import CoreGraphics
import Foundation
import Testing
@testable import JRBarApp

/// Seen on 2026-12-24. Two notices stood left of the icon and one went away.
/// JR-Bar looked at the bar again at once; macOS put the hidden icons back a
/// little later and said nothing. They stood in sight for ten minutes,
/// between macOS's « and JR-Bar's icon.
@Suite("Menu Bar — hidden icons beside a short spacer", .hangGuard)
@MainActor
struct MenuBarShortSpacerCoverTests {
    @Test("an icon macOS puts back in silence is covered within seconds", arguments: [2.0, 20.0, 200.0])
    func coveredAfterAQuietReturn(delay: TimeInterval) async {
        let bar = StartedBar()
        bar.bar.restRight = 1_121
        bar.bar.left = [.init(id: "Shottr", owner: "Shottr", width: 24), .init(id: "Ollama", owner: "Ollama", width: 34)]
        bar.bar.pills = [("one", 49)]
        await bar.start()
        #expect(!bar.inSight("Shottr"))

        bar.bar.pills = [("one", 49), ("two", 44)]
        await bar.run(30)
        bar.bar.notBackYet = true
        bar.bar.pills = [("one", 49)]
        await bar.run(delay)
        bar.bar.notBackYet = false
        await bar.run(6)
        #expect(bar.bar.isDrawn("Shottr"), "the spacer waits, so macOS draws it")
        #expect(!bar.inSight("Shottr") && !bar.inSight("Ollama"))

        // Ten calm minutes later the spacer takes the place itself.
        await bar.run(620)
        #expect(!bar.bar.isDrawn("Shottr") && !bar.bar.isDrawn("Ollama"))
        await bar.end()
    }

    /// Seen on 2026-12-24 too: the pointer crossed the empty stretch, the
    /// icons came out for a second, and Shottr stayed behind.
    @Test("an icon that comes back late after a short look is covered within seconds", arguments: [0.5, 2.0, 20.0, 200.0])
    func coveredAfterAShortLook(delay: TimeInterval) async {
        let bar = StartedBar()
        bar.bar.restRight = 1_121
        bar.bar.left = [.init(id: "Shottr", owner: "Shottr", width: 24), .init(id: "Ollama", owner: "Ollama", width: 34)]
        bar.bar.pills = [("one", 49)]
        await bar.start()
        bar.bar.pills = [("one", 49), ("two", 44)]
        await bar.run(30)
        bar.bar.pills = [("one", 49)]
        await bar.run(60)
        bar.click()
        await bar.run(1)
        #expect(bar.inSight("Shottr"))
        bar.bar.notBackYet = true
        bar.click()
        await bar.run(delay)
        bar.bar.notBackYet = false
        await bar.run(6)
        #expect(!bar.inSight("Shottr") && !bar.inSight("Ollama"))
        await bar.end()
    }
}
