import JRBarTestSupport
import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The Why-this-light popover with its "In this state" row counted on the
/// app's clock: the row as the daemon's frozen number left it, and the row
/// counted from the session's `since`.
@Suite("Why this light, drawn", .serialized, .renderProofAppearance)
@MainActor
struct WhyDetailRenderProofTests {
    static let now = Date(timeIntervalSince1970: 1_789_046_900)
    static let session = "claude:session:proof-1"

    /// A working strip held for 25 minutes whose last frame said 4 s.
    static func explanation(sessionListed: Bool) -> LightExplanation? {
        let held = CoreSession(id: session, provider: "claude", label: "jr-bar-proof", shortId: "1a2b3c4d",
                               mode: "working", lifecycle: "active", since: now.timeIntervalSince1970 - 1500)
        let detail = CoreWhyDetail(session: session, label: "jr-bar-proof", provider: "claude",
                                   secondsInState: 4, brightnessFactor: 1.0, dimming: [])
        let surface = CoreLightSurface(program: "…", ledCount: 8, anchor: now.timeIntervalSince1970 - 83,
                                       motion: "continuous", staticFallback: "#FF9500", brightness: 0.8,
                                       why: "working", whyDetail: detail)
        let lights = CoreLights(surfaces: ["hardware": surface, "screen_bar": surface], linked: true)
        let state = CoreState(generation: 1, now: now.timeIntervalSince1970, sessions: sessionListed ? [held] : [])
        return LightExplainer.explain(lights: lights, state: state, settings: nil, now: now)
    }

    @Test("the popover row reads the time held, not the frame's small number")
    func rowReadsTheClock() throws {
        let aged = try #require(Self.explanation(sessionListed: true))
        let frozen = try #require(Self.explanation(sessionListed: false))
        #expect(aged.details.first { $0.label == "In this state" }?.value == "25m")
        #expect(frozen.details.first { $0.label == "In this state" }?.value == "4s")
    }
}
