import JRBarTestSupport
import JRBarCore
import JRBarLEDS
import Testing
@testable import JRBarApp

@Suite("Studio repair render proof", .renderProofAppearance)
@MainActor
struct StudioRepairRenderProofTests {
    @Test("swing width only renames Pendulum's glow control")
    func swingWidthKeepsPackLabels() {
        let parameter = EffectParameter(name: "glow", type: .number, defaultValue: .number(1.6))
        #expect(EffectParameterRow(parameter: parameter, value: .number(1.6), effectID: "pendulum", onChange: { _ in }).title == "Swing width")
        #expect(EffectParameterRow(parameter: parameter, value: .number(1.6), effectID: "pack:night", onChange: { _ in }).title == "Glow")
    }

    @Test("a sweep seed clears inherited light in the Screen Bar sampler")
    func sweepSeedClearsInheritedLight() throws {
        let source = "#000000 0ms; 0:#0088FF 0ms\n0:#000000 400ms cosine; 1:#0088FF 400ms 200ms\n1:#000000 400ms cosine; 0:#0088FF 400ms 200ms\nrepeat"
        let compiled = LEDSPresentationCompiler.compile(source, ledCount: 2)
        #expect(compiled.accepted)
        #expect(!compiled.transformed)
        let parsed = try LEDSProgram.parse(compiled.program, ledCount: 2)
        let sampler = LEDSSampler(program: parsed, ledCount: 2,
                                  initialCodes: Array(repeating: RGB8(r: 204, g: 0, b: 0), count: 2))
        for time in stride(from: 16, through: 6000, by: 16) {
            let codes = sampler.codes(atMilliseconds: time)
            #expect(codes.allSatisfy { $0.r == 0 })
            #expect(codes.contains { $0.b > 0 })
        }
    }
}
