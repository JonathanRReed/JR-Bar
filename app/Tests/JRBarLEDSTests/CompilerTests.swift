import Foundation
import Testing
@testable import JRBarLEDS

@Suite struct CompilerTests {
    @Test func matchesPythonPresentationCompiler() throws {
        let fixtures = try Fixtures.compiler()
        #expect(fixtures.count > 20)
        var failures: [String] = []
        for fixture in fixtures {
            let result = LEDSPresentationCompiler.compile(fixture.program, ledCount: fixture.led_count)
            if result.accepted != fixture.accepted || result.transformed != fixture.transformed
                || result.reasons != fixture.reasons || result.program != fixture.output {
                failures.append("\(fixture.program.debugDescription) (\(fixture.led_count) LED)\n   swift: accepted=\(result.accepted) transformed=\(result.transformed) reasons=\(result.reasons)\n          \(result.program.debugDescription)\n   python: accepted=\(fixture.accepted) transformed=\(fixture.transformed) reasons=\(fixture.reasons)\n          \(fixture.output.debugDescription)")
            }
        }
        #expect(failures.isEmpty, Comment(rawValue: failures.joined(separator: "\n")))
    }

    @Test func invalidProgramFallsBack() {
        let result = LEDSPresentationCompiler.compile("#fff", fallback: "off")
        #expect(!result.accepted)
        #expect(result.program == "off")
        #expect(result.reasons == ["invalid_program"])
    }

    // MARK: The measured-flash pass and the indexed exemption

    @Test func indexedPaintsKeepTheirPhaseInsideALoop() {
        // Untimed named-LED lines inside a loop that already clears the floor
        // come back exactly as written: no phase floor, no reason.
        let result = LEDSPresentationCompiler.compile("0:#FFFFFF\n1:#00FF00\n#000000 500ms\nrepeat")
        #expect(result.accepted)
        #expect(result.reasons.isEmpty)
        #expect(result.program == "0:#FFFFFF\n1:#00FF00\n#000000 500ms\nrepeat")
    }

    @Test func justOverTwoHertzIsSlowedByTheWholeNumberThatBringsItUnder() {
        // 2.5 Hz: the smallest whole factor that gets under 2 Hz is 2.
        let text = "#FFFFFF 200ms none\n#000000 200ms none\n#FFFFFF 200ms none\n#000000 200ms none\nrepeat"
        let result = LEDSPresentationCompiler.compile(text)
        #expect(result.reasons == ["loop_cadence_clamped"])
        #expect(result.program == "#FFFFFF 400ms none\n#000000 400ms none\n#FFFFFF 400ms none\n#000000 400ms none\nrepeat")
    }

    @Test func compileIsIdempotentOverEveryFixture() throws {
        for fixture in try Fixtures.compiler() where fixture.accepted {
            let once = LEDSPresentationCompiler.compile(fixture.program, ledCount: fixture.led_count)
            let twice = LEDSPresentationCompiler.compile(once.program, ledCount: fixture.led_count)
            #expect(twice.program == once.program, Comment(rawValue: "\(fixture.program.debugDescription) is not stable under a second compile"))
        }
    }

    @Test func skippedLedStepsCannotPadLoopCadence() throws {
        let on = (0..<8).map { "\($0):#FFFFFF" }.joined(separator: " ")
        let off = (0..<8).map { "\($0):#000000" }.joined(separator: " ")
        let stripText = "\(on)\n#FFFFFF 83ms none\n\(off)\n#000000 83ms none\n9:#000000 1s\nrepeat"
        let stripCompiled = LEDSPresentationCompiler.compile(stripText, ledCount: 8)
        #expect(stripCompiled.accepted)
        #expect(stripCompiled.transformed)
        #expect(stripCompiled.reasons.contains("loop_cadence_clamped"))
        let stripProgram = try LEDSProgram.parse(stripCompiled.program, ledCount: 8)
        let stripSampler = LEDSSampler(program: stripProgram, ledCount: 8)
        let stripCycle = try #require(stripSampler.cycleDuration)
        #expect(stripCycle >= 0.5)

        let dotText = "#FF0000 100ms none\noff 100ms none\n2:#000000 5s\nrepeat"
        let dotCompiled = LEDSPresentationCompiler.compile(dotText, ledCount: 2)
        #expect(dotCompiled.accepted)
        #expect(dotCompiled.transformed)
        #expect(dotCompiled.reasons.contains("loop_cadence_clamped"))
        let dotProgram = try LEDSProgram.parse(dotCompiled.program, ledCount: 2)
        let dotSampler = LEDSSampler(program: dotProgram, ledCount: 2, outputLedCount: 8)
        let dotCycle = try #require(dotSampler.cycleDuration)
        #expect(dotCycle >= 1.0)
    }
}
