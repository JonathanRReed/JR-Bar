import JRBarTestSupport
import JRBarCore
import Testing

@Suite("Overview consistency proofs", .serialized, .renderProofAppearance)
@MainActor
struct OverviewConsistencyRenderProofTests {
    static let now = 1_800_000_000.0

    static var providers: [CoreProviderUsage] {
        var providers = [
            CoreProviderUsage(id: "claude", windows: [
                CoreUsageWindow(key: "5h", name: "5h", usedPct: 42, resetsAt: now + 7200),
                CoreUsageWindow(key: "7d_fable", name: "7d Fable", usedPct: 20, resetsAt: now + 86400),
            ], state: "ready"),
            CoreProviderUsage(id: "cursor", state: "needs_consent", quotaSource: false),
            CoreProviderUsage(id: "devin", windows: [
                CoreUsageWindow(key: "daily", name: "Daily", usedPct: 39, resetsAt: now + 3418),
            ], state: "ready"),
            CoreProviderUsage(id: "antigravity", windows: [
                CoreUsageWindow(key: "gemini_weekly", name: "Gemini Weekly", usedPct: 60, resetsAt: now - 86400),
                CoreUsageWindow(key: "claude_gpt_5h", name: "Claude + GPT 5-Hour", usedPct: 80, resetsAt: now - 7200),
            ], state: "stale", observedAt: now - 10 * 86400),
            CoreProviderUsage(id: "factory", state: "needs_sign_in"),
        ]
        providers[1].availability = "absent"
        providers[3].availability = "source_idle"
        providers[3].statusText = "Quota service is not running"
        providers[4].availability = "failing"
        providers[4].statusText = "Browser connection expired. Open Factory in your browser and sign in again."
        return providers
    }
}
