import AppKit
import SwiftUI
import Testing
@testable import JRBarUI

/// Every colour JR-Bar sets words in, held to WCAG on every plate it may sit
/// on, in light and dark, each with and without Increase Contrast.
@Suite("Ink contrast")
struct InkContrastTests {
    /// What a status badge draws behind its words: its own fill at 13%.
    private static let badgeTint = 0.13

    @Test("text inks reach their ratio on every plate", arguments: TextInk.allCases, InkLook.allCases)
    func textReadsOnEveryPlate(ink: TextInk, look: InkLook) {
        for plate in InkPlate.allCases {
            let ratio = InkContrast.ratio(ink.color(look), over: plate.color(look))
            #expect(ratio >= ink.minimumRatio, "\(ink) on \(plate) in \(look): \(ratio)")
        }
    }

    @Test("status text reads inside its own badge tint", arguments: TextInk.allCases.filter(\.isStatus), InkLook.allCases)
    func statusTextReadsInsideItsBadge(ink: TextInk, look: InkLook) throws {
        let fill = try #require(ink.fill(look))
        for plate in InkPlate.allCases {
            let tinted = InkRGBA(red: fill.red, green: fill.green, blue: fill.blue, alpha: Self.badgeTint)
                .composited(over: plate.color(look))
            let ratio = InkContrast.ratio(ink.color(look), over: tinted)
            #expect(ratio >= InkContrast.body, "\(ink) badge on \(plate) in \(look): \(ratio)")
        }
    }

    @Test("text on a status fill reads", arguments: TextInk.allCases.filter(\.isStatus), InkLook.allCases)
    func textOnFillReads(ink: TextInk, look: InkLook) throws {
        let fill = try #require(ink.fill(look))
        let text = try #require(ink.onFill(look))
        #expect(InkContrast.ratio(text, over: fill) >= InkContrast.body, "\(ink) in \(look)")
    }

    @Test("Increase Contrast never lowers a ratio", arguments: TextInk.allCases)
    func increasedContrastNeverLowers(ink: TextInk) {
        for dark in [false, true] {
            let normal = InkLook(dark: dark, increased: false)
            let increased = InkLook(dark: dark, increased: true)
            for plate in InkPlate.allCases {
                let before = InkContrast.ratio(ink.color(normal), over: plate.color(normal))
                let after = InkContrast.ratio(ink.color(increased), over: plate.color(increased))
                #expect(after >= before, "\(ink) on \(plate), dark \(dark): \(before) to \(after)")
            }
        }
    }

    @Test("Increase Contrast lifts words to AAA", arguments: TextInk.allCases.filter { $0 != .decorative }, [InkLook.lightIncreased, .darkIncreased])
    func increasedContrastReachesSevenToOne(ink: TextInk, look: InkLook) {
        for plate in InkPlate.allCases {
            let ratio = InkContrast.ratio(ink.color(look), over: plate.color(look))
            #expect(ratio >= 7, "\(ink) on \(plate) in \(look): \(ratio)")
        }
    }

    @Test("label, secondary and tertiary stay three separate levels", arguments: InkLook.allCases)
    func neutralLevelsStayApart(look: InkLook) {
        for plate in InkPlate.allCases {
            func ratio(_ ink: TextInk) -> Double { InkContrast.ratio(ink.color(look), over: plate.color(look)) }
            #expect(ratio(.label) / ratio(.secondary) >= 1.2, "label to secondary on \(plate) in \(look)")
            #expect(ratio(.secondary) / ratio(.tertiary) >= 1.2, "secondary to tertiary on \(plate) in \(look)")
        }
    }

    @Test("a status text keeps its fill's hue", arguments: TextInk.allCases.filter(\.isStatus), InkLook.allCases)
    func statusTextKeepsItsHue(ink: TextInk, look: InkLook) throws {
        let fill = try #require(ink.fill(look))
        func hue(_ colour: InkRGBA) -> Double {
            let nsColor = NSColor(srgbRed: colour.red, green: colour.green, blue: colour.blue, alpha: 1)
            return Double(nsColor.hueComponent)
        }
        let text = ink.color(look)
        var distance = abs(hue(text) - hue(fill))
        distance = min(distance, 1 - distance)
        #expect(distance < 0.04, "\(ink) in \(look): hue moved \(distance)")
    }

    @Test("the colours drawn are the table's", arguments: TextInk.allCases, InkLook.allCases)
    func drawnColoursMatchTheTable(ink: TextInk, look: InkLook) throws {
        let appearance = try #require(NSAppearance(named: look.isDark ? .darkAqua : .aqua))
        var drawn: NSColor?
        JRBarTokens.Ink.withIncreasedContrast(look.isIncreased) {
            appearance.performAsCurrentDrawingAppearance {
                drawn = JRBarTokens.Ink.dynamic(ink).usingColorSpace(.sRGB)
            }
        }
        let colour = try #require(drawn)
        let expected = ink.color(look)
        #expect(abs(Double(colour.redComponent) - expected.red) < 0.005, "\(ink) in \(look) red")
        #expect(abs(Double(colour.greenComponent) - expected.green) < 0.005, "\(ink) in \(look) green")
        #expect(abs(Double(colour.blueComponent) - expected.blue) < 0.005, "\(ink) in \(look) blue")
        #expect(abs(Double(colour.alphaComponent) - expected.alpha) < 0.005, "\(ink) in \(look) alpha")
    }

    @Test("the environment's Increase Contrast reaches the same table")
    func environmentPaletteFollowsTheTable() throws {
        let appearance = try #require(NSAppearance(named: .aqua))
        var drawn: NSColor?
        appearance.performAsCurrentDrawingAppearance {
            drawn = JRBarTokens.Ink.dynamic(.tertiary, environmentIncreased: true).usingColorSpace(.sRGB)
        }
        let colour = try #require(drawn)
        #expect(abs(Double(colour.alphaComponent) - TextInk.tertiary.color(.lightIncreased).alpha) < 0.005)
    }

    @Test("a forced setting wins over the system and is put back")
    func forcedContrastIsScoped() throws {
        let appearance = try #require(NSAppearance(named: .aqua))
        let before = InkLook.resolve(appearance)
        let inside = JRBarTokens.Ink.withIncreasedContrast(true) { InkLook.resolve(appearance) }
        let relaxed = JRBarTokens.Ink.withIncreasedContrast(false) { InkLook.resolve(appearance) }
        #expect(inside == .lightIncreased)
        #expect(relaxed == .light)
        #expect(InkLook.resolve(appearance) == before)
    }

    @Test("the neutral levels measure what the audit asked for")
    func tertiaryMeetsTheBar() {
        for look in InkLook.allCases {
            for plate in [InkPlate.content, .window] {
                #expect(InkContrast.ratio(TextInk.tertiary.color(look), over: plate.color(look)) >= 4.5)
            }
        }
    }
}
