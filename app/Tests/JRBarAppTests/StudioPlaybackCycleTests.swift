import JRBarTestSupport
@testable import JRBarCore
import Testing
@testable import JRBarApp

@Suite(.renderProofAppearance) struct StudioPlaybackCycleTests {
    @Test func showsFirmwareSeedFrameInLoopDuration() {
        let program = "0:#804020 0ms\n0:#000000 1100ms cosine\n0:#804020 1100ms cosine\nrepeat"
        #expect(StudioFleetPreview.playbackCycle(program: program, ledCount: 8) == "2.217 s / loop")
    }

    @Test func doesNotInventPeriodForStaticOrInvalidPrograms() {
        #expect(StudioFleetPreview.playbackCycle(program: "off", ledCount: 8) == nil)
        #expect(StudioFleetPreview.playbackCycle(program: "invalid", ledCount: 8) == nil)
    }
    @Test @MainActor func currentPreviewShowsItsMeasuredCycle() async {
        let core = CoreModel(socketPath: "/tmp/jrbar-studio-period-unused.sock")
        core.handle(.connected)
        core.apply(.state(CoreState()))
        let lights = EffectStudioLights(core: core)
        let program = "0:#804020 0ms\n0:#000000 1100ms cosine\n0:#804020 1100ms cosine\nrepeat"
        lights.requestPreview = { _, _ in
            StudioFleetPreview(program: program, label: "Two providers", played: "round_robin",
                               reason: "Each provider keeps its sweep.", warnings: [], ledCount: 8)
        }
        await lights.refreshPreviews()
        #expect(lights.playbackCycle == "2.217 s / loop")
    }
}
