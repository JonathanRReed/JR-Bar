import AppKit
@testable import JRBarCore
import JRBarTestSupport
import QuartzCore
import SwiftUI
import Testing
@testable import JRBarApp

/// A list of many agents builds the rows a person can reach. What is on
/// screen, and where, is the same as if every row were built.
@Suite("Panel long list", .serialized, .hangGuard)
@MainActor
struct PanelLongListTests {
    @MainActor final class Panel {
        let core = CoreModel(socketPath: "/tmp/jrbar-panel-long-list-unused.sock")
        let store: PanelStore
        let hosting: NSHostingView<PanelView>
        let window: NSWindow
        /// Each agent's number, and how many sub-agents it has.
        var agents: [(number: Int, workers: Int)]
        /// The agents that work; the others are idle.
        let working: Set<Int>
        private var generation = 1
        /// The rows are found by what they tell assistive apps, which SwiftUI
        /// only prepares when it is asked to before the view exists.
        private static let assistive = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        private let assistiveBefore = NSApplication.shared.accessibilityAttributeValue(assistive)

        init(agents: [(number: Int, workers: Int)], working: Set<Int> = []) {
            self.agents = agents
            self.working = working
            NSApplication.shared.accessibilitySetValue(true, forAttribute: Self.assistive)
            core.handle(.connected)
            let defaults = ScratchDefaults.open(ScratchDefaults.suiteName("panel-long-list"))
            store = PanelStore(core: core, draftsDefaults: defaults, screenBarShown: false)
            store.now = Date(timeIntervalSince1970: 1_790_000_000)
            hosting = NSHostingView(rootView: PanelView(store: store))
            window = NSWindow(contentRect: NSRect(x: -20_000, y: -20_000, width: 372, height: 600),
                              styleMask: [.borderless], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            update(settling: false)
            store.isOpen = true
            store.reduceMotion = true
            store.animationsArmed = false
            store.screenHeight = 900
            for agent in store.panelAgents where !agent.members.isEmpty { store.expandedAgentGroups.insert(agent.id) }
            hosting.sizingOptions = []
            window.contentView = hosting
            settle()
        }

        /// Sends the agents again; `busy` is one that now does something else.
        func update(busy: Int? = nil, settling: Bool = true) {
            var sessions: [CoreSession] = []
            var groups: [CoreAgentGroup] = []
            for agent in agents {
                let root = "claude:session:a\(agent.number)"
                let members = [root] + (0..<agent.workers).map { "\(root)-w\($0)" }
                for (index, id) in members.enumerated() {
                    let label = index == 0 ? "Agent \(agent.number)" : "Helper \(agent.number).\(index)"
                    sessions.append(CoreSession(id: id, provider: "claude", kind: "main", label: label,
                                                mode: working.contains(agent.number) ? "working" : "idle",
                                                lifecycle: "active", since: 1_789_999_980 - Double(agent.number),
                                                event: "PreToolUse", tool: agent.number == busy ? "Bash" : "Read",
                                                groupId: "group:\(root)"))
                }
                groups.append(CoreAgentGroup(id: "group:\(root)", rootWorkKey: root, rootProvider: "claude",
                                             members: members, lineageEvidence: []))
            }
            let aggregate = CoreAggregate(mode: "working", needsYou: 0, active: agents.count)
            core.apply(.state(CoreState(generation: generation, now: 1_790_000_000, aggregate: aggregate,
                                        sessions: sessions, asks: [], agentGroups: groups)))
            generation += 1
            if settling { settle() }
        }

        func settle() {
            let size = CGSize(width: PanelView.width, height: CGFloat(store.layout.totalHeight))
            if window.frame.size != size { window.setContentSize(size) }
            for _ in 0..<4 {
                hosting.needsLayout = true
                hosting.layoutSubtreeIfNeeded()
                window.displayIfNeeded()
                CATransaction.flush()
                RunLoop.main.run(until: Date().addingTimeInterval(0.01))
            }
        }

        var list: NSScrollView? {
            func walk(_ view: NSView) -> [NSScrollView] {
                ((view as? NSScrollView).map { [$0] } ?? []) + view.subviews.flatMap(walk)
            }
            return walk(hosting).last
        }

        func scroll(to offset: CGFloat) {
            guard let list else { return }
            list.contentView.scroll(to: NSPoint(x: 0, y: offset))
            list.reflectScrolledClipView(list.contentView)
            settle()
        }

        /// The names of the rows that are built.
        func rows() -> Set<String> {
            Set(PolishRound2Tests.elements(hosting).compactMap { element in
                guard let label = PolishRound2Tests.accessibilityValue(element, "accessibilityLabel") as? String,
                      let match = label.range(of: "Agent [0-9]+(?=,)", options: .regularExpression) else { return nil }
                return String(label[match])
            })
        }

        /// How many rows a list as tall as the screen shows.
        var screenful: Int { Int(CGFloat(store.screenHeight) / PanelComposition.rowHeight) + 1 }

        /// What the list shows, without the scroll bar at its edge.
        func picture() -> Data? {
            guard let list else { return nil }
            var place = list.convert(list.bounds, to: hosting)
            place.size.width -= 24
            guard let bitmap = hosting.bitmapImageRepForCachingDisplay(in: place) else { return nil }
            hosting.cacheDisplay(in: place, to: bitmap)
            return bitmap.bitmapData.map { Data(bytes: $0, count: bitmap.bytesPerRow * bitmap.pixelsHigh) }
        }

        func close() {
            window.contentView = nil
            window.close()
            NSApplication.shared.accessibilitySetValue(assistiveBefore ?? false, forAttribute: Self.assistive)
        }
    }

    @Test("a long list shows the rows it is scrolled to, and builds only those near them")
    func buildsWhatCanBeReached() throws {
        let row = PanelComposition.rowHeight
        let panel = Panel(agents: (0..<300).map { ($0, 0) })
        defer { panel.close() }
        let list = try #require(panel.list)
        let shown = Int(list.bounds.height / row)
        #expect(list.documentView?.frame.height ?? 0 >= 300 * row)
        for first in [0, 10, 113, 280, 20, 0] {
            panel.scroll(to: CGFloat(first) * row)
            #expect(list.contentView.bounds.minY == CGFloat(first) * row)
            let expected = Set((first..<(first + shown)).map { "Agent \($0)" })
            let built = panel.rows()
            #expect(expected.isSubset(of: built), "a blank row below \(first)")
            #expect(built.count <= 3 * shown + 2 + panel.screenful, "rows far from \(first) are built")

            // The same picture as a list that has only these agents.
            let short = Panel(agents: (first..<(first + shown)).map { ($0, 0) })
            defer { short.close() }
            let picture = try #require(panel.picture())
            #expect(picture == short.picture(), "the rows from \(first) look different")
        }
    }

    @Test("a working agent and the end of the list stay built wherever the list is scrolled")
    func keepsWhatMustNotStartOver() throws {
        let panel = Panel(agents: (0..<300).map { ($0, 0) }, working: [0, 1, 150])
        defer { panel.close() }
        // Working agents come first, then the idle ones in order.
        let working: Set = ["Agent 0", "Agent 1", "Agent 150"]
        let end = Set((300 - panel.screenful..<300).map { "Agent \($0)" })
        for first in [0, 120, 200, 0] {
            panel.scroll(to: CGFloat(first) * PanelComposition.rowHeight)
            #expect(panel.rows().isSuperset(of: working), "a dot starts its pulse over below \(first)")
            #expect(panel.rows().isSuperset(of: end), "closing Earlier can show an empty list")
        }
        #expect(!panel.rows().contains("Agent 100"))
    }

    @Test("an update leaves a scrolled list with open groups where it is")
    func keepsItsPlace() throws {
        let panel = Panel(agents: (0..<80).map { ($0, $0 % 7 == 3 ? 3 : ($0 % 11 == 5 ? 9 : 0)) },
                          working: [0, 79])
        defer { panel.close() }
        let list = try #require(panel.list)
        for offset in [500, 1_300, 2_600] as [CGFloat] {
            panel.scroll(to: offset)
            let height = list.documentView?.frame.height
            let picture = try #require(panel.picture())
            for busy in [0, 79] {
                panel.update(busy: busy)
                #expect(list.contentView.bounds.minY == offset)
                #expect(list.documentView?.frame.height == height)
                #expect(panel.picture() == picture)
            }
        }
        // A row far away can be chosen: it is built and brought into view.
        #expect(!panel.rows().contains("Agent 1"))
        panel.store.selectedID = "claude:session:a1"
        panel.settle()
        #expect(panel.rows().contains("Agent 1"))
        #expect(list.contentView.bounds.minY <= PanelComposition.rowHeight)
    }
}
