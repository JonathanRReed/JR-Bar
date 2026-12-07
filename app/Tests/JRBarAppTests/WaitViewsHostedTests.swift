import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// `DelayedWait` hosted the way the app hosts it: a labelled button
/// keeps its width as its wait shows, and a bare wait holds its slot.
@Suite("Wait views, hosted", .serialized, .renderProofAppearance)
@MainActor
struct WaitViewsHostedTests {
    static let start = Date(timeIntervalSince1970: 1_800_000_000)

    /// A small bordered button whose label waits, as `ResignInButton`
    /// draws it.
    struct WaitingButton: View {
        let title: String
        var activity: AgentActivity?

        var body: some View {
            Button {} label: {
                DelayedWait(since: WaitViewsHostedTests.start, activity: activity) {
                    Label(title, systemImage: "arrow.clockwise")
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
        }
    }

    /// The view's fitting size `elapsed` seconds into its wait.
    static func fitting<V: View>(_ view: V, elapsed: TimeInterval) -> CGSize {
        let still = WaitStill(now: start.addingTimeInterval(elapsed))
        let hosting = NSHostingView(rootView: view.fixedSize().environment(\.waitStill, still))
        hosting.layoutSubtreeIfNeeded()
        return hosting.fittingSize
    }

    @Test("a button keeps its width as its wait shows, spinner or orb")
    func buttonKeepsItsWidth() {
        for activity in [nil, AgentActivity.thinking] as [AgentActivity?] {
            let before = Self.fitting(WaitingButton(title: "Re-sign in", activity: activity), elapsed: 1)
            let after = Self.fitting(WaitingButton(title: "Re-sign in", activity: activity), elapsed: 2.5)
            #expect(before == after, "\(String(describing: activity))")
            #expect(before.width > 60, "the label, not an orb, sets the width")
        }
    }

    @Test("a bare wait holds its slot's size through the reveal")
    func bareWaitHoldsItsSlot() {
        for size in [12, 14] as [CGFloat] {
            for activity in [nil, AgentActivity.searching] as [AgentActivity?] {
                let before = Self.fitting(DelayedWait(since: Self.start, activity: activity, size: size), elapsed: 0.5)
                let after = Self.fitting(DelayedWait(since: Self.start, activity: activity, size: size), elapsed: 2.5)
                #expect(before == after, "\(size) \(String(describing: activity))")
                #expect(before.width > 0 && before.height > 0)
            }
        }
    }
}
