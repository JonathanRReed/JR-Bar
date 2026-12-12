import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
import JRBarCore
@testable import JRBarApp

/// Render the same tank by day and at night for a lighting comparison.
@Suite("Aquarium render proof", .temporaryDirectory, .renderProofAppearance)
@MainActor
struct AquariumRenderProofTests {
    init() throws {
        if ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1" { try U5Proof.pinDefaultAccent() }
    }

    @Test("Day and night under the same lighting clock")
    func tankLighting() throws {
        guard ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1" else { return }
        let size = CGSize(width: 960, height: 560)
        for night in [false, true] {
            var scene = Self.fixture(themeID: "classic", substrateID: "classic",
                                     backdropID: "classic", night: night ? 1 : 0, visitor: nil)
            scene.visualTime = 12
            scene.game?.hats = [:]
            scene.game?.accessories = [:]
            let tank = AquariumView(fixture: scene).frame(width: size.width, height: size.height)
            try ProofRender.write(tank, size: size, name: night ? "aquarium-night" : "aquarium-day", scale: 1)
        }
    }

    @Test func speciesProof() throws {
        guard ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1" else { return }
        let size = CGSize(width: 780, height: 630)
        let sheet = Canvas { canvas, _ in
            for (index, species) in FishSpecies.allCases.enumerated() {
                let palette = CartoonFish.Palette(coat: CartoonFish.coat(for: species), floor: .black)
                var fish = canvas
                fish.translateBy(x: Double(index % 3) * 260 + 146, y: Double(index / 3) * 210 + 105)
                fish.scaleBy(x: 112, y: 112)
                CartoonFish.draw(into: &fish, species: species, palette: palette, mouth: .plain,
                                 blink: 0, dead: false, pointSize: 112)
            }
        }.frame(width: size.width, height: size.height)
            .background(LinearGradient(stops: AquariumView.waterStops(forTheme: "classic"),
                                       startPoint: .top, endPoint: .bottom))
        try ProofRender.write(sheet, size: size, name: "aquarium-species", scale: 1)
    }

    @Test func finsLeaveTheWaterOutsideTheFishUntouched() throws {
        let scene = Canvas { canvas, _ in
            canvas.fill(Path(CGRect(x: 0, y: 0, width: 240, height: 200)), with: .color(.black))
            for species in FishSpecies.allCases {
                var fish = canvas
                fish.translateBy(x: 120, y: 100)
                fish.scaleBy(x: 70, y: 70)
                let palette = CartoonFish.Palette(coat: CartoonFish.coat(for: species), floor: .black)
                CartoonFish.draw(into: &fish, species: species, palette: palette, mouth: .plain,
                                 blink: 0, dead: false, pointSize: 70)
            }
        }.frame(width: 240, height: 200)
        let renderer = ImageRenderer(content: scene)
        renderer.scale = 1
        let rendered = try #require(renderer.cgImage)
        let bitmap = NSBitmapImageRep(cgImage: rendered)
        let corner = try #require(bitmap.colorAt(x: 5, y: 5)?.usingColorSpace(.sRGB))
        #expect(corner.brightnessComponent < 0.01)
    }

    /// The tank everything renders: every item owned, a treasure half
    /// dug at mid-sand, a submarine queued for its pass, four live
    /// fish (one working with the tiny laptop, one wearing a party
    /// hat and sunglasses, one deep to show the depth attenuation)
    /// and two raised residents keeping the bottom.
    private static func fixture(themeID: String, substrateID: String,
                                backdropID: String, night: Double,
                                visitor: AquariumVisitor? = .submarine,
                                visitorProgress: Double? = 0.5) -> AquariumView.Fixture {
        let now = Date()
        // The working fish forage, lap and hold at their stations, so
        // a proof shot shows the tool-level tells (and the parallel
        // motes of a main with three workers).
        var working = Fish(id: "f-working", label: "review-patch",
                           providerID: "claude", state: .swimming,
                           lane: 0.35, speed: 0.10, direction: 1,
                           stateSince: now, enteredAt: .distantPast,
                           species: .betta)
        working.plan = FishPlan(state: .swimming, action: .forage, overlay: nil,
                                parallelMarkers: 3, evidence: "forage ← tool=Read")
        working.cue = FishCue(station: .kelp)
        let dressed = Fish(id: "f-dressed", label: "ship-it",
                           providerID: "codex", state: .idling,
                           lane: 0.45, speed: 0.06, direction: -1,
                           stateSince: now, enteredAt: .distantPast,
                           species: .angelfish)
        var deep = Fish(id: "f-deep", label: "long-think",
                        providerID: "pi", state: .swimming,
                        lane: 0.9, speed: 0.08, direction: -1,
                        stateSince: now, enteredAt: .distantPast,
                        species: .tang)
        deep.cue = FishCue(station: .current)
        var fourth = Fish(id: "f-fourth", label: "tidy-up",
                          providerID: "jrbar", state: .swimming,
                          lane: 0.6, speed: 0.12, direction: 1,
                          stateSince: now, enteredAt: .distantPast,
                          species: .clownfish)
        fourth.cue = FishCue(station: .wreck, tone: .pass)
        var resident = Fish(id: "r-nemo", label: "Nemo",
                            providerID: "claude", state: .idling,
                            lane: 0.72, speed: 0.04, direction: 1,
                            stateSince: now, enteredAt: .distantPast,
                            species: .puffer)
        resident.isResident = true
        var resident2 = Fish(id: "r-bubbles", label: "Bubbles",
                             providerID: "codex", state: .idling,
                             lane: 0.25, speed: 0.05, direction: -1,
                             stateSince: now, enteredAt: .distantPast,
                             species: .seahorse)
        resident2.isResident = true

        let game = AquariumGame(
            pearls: 2657, lifetimePearls: 5200,
            pets: [
                "r-nemo": FishCare(stage: 2, feedings: 30, workSeconds: 9000,
                                   createdAt: 100, label: "Nemo", provider: "claude"),
                "r-bubbles": FishCare(stage: 2, feedings: 21, workSeconds: 7000,
                                      createdAt: 200, label: "Bubbles", provider: "codex"),
                "f-working": FishCare(stage: 1, feedings: 4, createdAt: 300,
                                      label: "review-patch", provider: "claude"),
                "f-dressed": FishCare(stage: 2, feedings: 18, createdAt: 400,
                                      label: "ship-it", provider: "codex"),
            ],
            inventory: Dictionary(uniqueKeysWithValues:
                ShopItem.allCases.map { ($0.rawValue, 1) }),
            themeID: themeID,
            hats: ["f-dressed": ShopItem.hatParty.rawValue],
            streakDays: 7,
            accessories: ["f-working": ShopItem.tinyLaptop.rawValue,
                          "f-dressed": ShopItem.sunglasses.rawValue],
            substrateID: substrateID,
            backdropID: backdropID,
            treasure: AquariumTreasure(id: "proof-chest", x: 0.55, taps: 1,
                                       buriedAt: 0, value: 40),
            pendingVisitors: visitor == nil ? [] : [visitor!])

        return AquariumView.Fixture(
            fish: [working, dressed, deep, fourth, resident, resident2],
            game: game, night: night,
            visitorProgress: visitor == nil ? nil : visitorProgress)
    }

    /// Mean brightness of a render, 0…1.
    private static func brightness(_ image: CGImage) -> Double {
        let w = 90, h = 52
        var pixels = [UInt8](repeating: 0, count: w * h * 4)
        let context = CGContext(data: &pixels, width: w, height: h, bitsPerComponent: 8,
                                bytesPerRow: w * 4, space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        var sum = 0.0
        for i in stride(from: 0, to: pixels.count, by: 4) {
            sum += (Double(pixels[i]) + Double(pixels[i + 1]) + Double(pixels[i + 2])) / 765
        }
        return sum / Double(w * h)
    }

    /// The fleet's mood reaches the water: a low quota darkens the
    /// column and a reset's shaft brightens it, against the same tank.
    @Test("the water reads the fleet: low quota dims, a reset's shaft brightens")
    func fleetMoodRenders() throws {
        func render(_ mood: AquariumWaterMood?) throws -> Double {
            var fixture = Self.fixture(themeID: "classic", substrateID: "classic",
                                       backdropID: "classic", night: 0, visitor: nil)
            fixture.fish = []
            fixture.mood = mood
            let renderer = ImageRenderer(content: AquariumView(fixture: fixture)
                .frame(width: 450, height: 260))
            renderer.scale = 1
            return Self.brightness(try #require(renderer.cgImage))
        }
        let calm = try render(nil)
        #expect(try render(AquariumWaterMood(low: 1)) < calm - 0.01)
        #expect(try render(AquariumWaterMood(shaft: 1)) > calm + 0.005)
    }

    // MARK: The Arcade tank

    /// Mean colourfulness of a render, 0…1: each pixel's chroma, how
    /// far its brightest channel stands from its dimmest. (HSV's ratio
    /// would score a near-black navy as vivid as a lit cyan; the loud
    /// tank is the one whose colour you can see.)
    private static func saturation(_ image: CGImage) -> Double {
        let w = 90, h = 52
        var pixels = [UInt8](repeating: 0, count: w * h * 4)
        let context = CGContext(data: &pixels, width: w, height: h, bitsPerComponent: 8,
                                bytesPerRow: w * 4, space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        var sum = 0.0
        for i in stride(from: 0, to: pixels.count, by: 4) {
            let rgb = [Double(pixels[i]), Double(pixels[i + 1]), Double(pixels[i + 2])]
            let hi = rgb.max() ?? 0, lo = rgb.min() ?? 0
            sum += (hi - lo) / 255
        }
        return sum / Double(w * h)
    }

    /// Mean colour of a render, per channel 0…1.
    private static func meanColor(_ image: CGImage) -> SIMD3<Double> {
        let w = 90, h = 52
        var pixels = [UInt8](repeating: 0, count: w * h * 4)
        let context = CGContext(data: &pixels, width: w, height: h, bitsPerComponent: 8,
                                bytesPerRow: w * 4, space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        var sum = SIMD3<Double>(0, 0, 0)
        for i in stride(from: 0, to: pixels.count, by: 4) {
            sum += SIMD3(Double(pixels[i]), Double(pixels[i + 1]), Double(pixels[i + 2])) / 255
        }
        return sum / Double(w * h)
    }

    private static func quietTank(theme: String, substrate: String = "classic") -> AquariumView.Fixture {
        var fixture = Self.fixture(themeID: theme, substrateID: substrate,
                                   backdropID: "classic", night: 0, visitor: nil)
        fixture.fish = []
        return fixture
    }

    @Test("the Arcade tank renders brighter and more saturated than classic")
    func arcadeIsLoud() throws {
        func render(_ theme: String) throws -> CGImage {
            let renderer = ImageRenderer(content: AquariumView(fixture: Self.quietTank(theme: theme))
                .frame(width: 450, height: 260))
            renderer.scale = 1
            return try #require(renderer.cgImage)
        }
        let classic = try render("classic")
        let arcade = try render("arcade")
        #expect(Self.brightness(arcade) > Self.brightness(classic) + 0.06)
        #expect(Self.saturation(arcade) > Self.saturation(classic) + 0.08)
    }

    @Test("every Toy reef act renders, and each act looks different from the one before")
    func toyReefActs() throws {
        #expect(AquariumView.toyReefAct(level: 0) == 0)
        #expect(AquariumView.toyReefAct(level: 5) == 1)
        #expect(AquariumView.toyReefAct(level: 8) == 2)
        #expect(AquariumView.toyReefAct(level: 9) == 3)
        var means: [SIMD3<Double>] = []
        for lifetime in [0, 400, 3200, 12000] {
            var fixture = Self.quietTank(theme: "classic")
            fixture.game?.backdropID = "toyreef"
            fixture.game?.lifetimePearls = lifetime
            let tank = AquariumView(fixture: fixture)
            let renderer = ImageRenderer(content: Canvas { canvas, size in
                tank.drawWater(canvas: &canvas, size: size, t: 0)
                tank.drawBackdrop(canvas: &canvas, size: size)
                tank.drawToyReefLights(canvas: &canvas, size: size, t: 0)
            }.frame(width: 450, height: 260))
            renderer.scale = 1
            means.append(Self.meanColor(try #require(renderer.cgImage)))
        }
        for (a, b) in zip(means, means.dropFirst()) {
            let d = a - b
            #expect((d * d).sum().squareRoot() > 0.01, "consecutive acts differ")
        }
    }

    // MARK: Put away

    @Test("a piece put away draws nothing: the tank looks as if it were never bought")
    func storedDrawsNothing() throws {
        func render(_ dress: (inout AquariumGame) -> Void) throws -> Data {
            var fixture = Self.quietTank(theme: "classic")
            var game = AquariumGame(lifetimePearls: 5000)
            dress(&game)
            fixture.game = game
            let tank = AquariumView(fixture: fixture)
            let renderer = ImageRenderer(content: Canvas { canvas, size in
                tank.drawWater(canvas: &canvas, size: size, t: 0)
                tank.drawOwnedBackDecor(canvas: &canvas, size: size, t: 0)
                tank.drawOyster(canvas: &canvas, size: size, t: 0)
            }.frame(width: 450, height: 260))
            renderer.scale = 1
            let image = try #require(renderer.cgImage)
            return try #require(NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]))
        }
        let bare = try render { _ in }
        let shown = try render { game in
            game.inventory["shipwreck"] = 1
            game.inventory["oyster"] = 1
        }
        let stored = try render { game in
            game.inventory["shipwreck"] = 1
            game.inventory["oyster"] = 1
            game.stored = ["shipwreck", "oyster"]
        }
        #expect(shown != bare)
        #expect(stored == bare)
    }

    // MARK: Pearls that stay put

    private static func dropBox(_ tank: AquariumView, layouts: [String: AquariumView.Layout],
                                at time: Double) -> CGRect? {
        let renderer = ImageRenderer(content: Canvas { canvas, size in
            tank.drawDrops(canvas: &canvas, size: size, t: time, layouts: layouts)
        }.frame(width: 900, height: 520))
        renderer.scale = 1
        _ = renderer.cgImage
        return tank.motion.dropBoxes.first?.rect
    }

    @Test("a pearl falls from its fish and its resting spot doesn't move when the fish swims away")
    func dropRestsWhereItFell() throws {
        var fixture = Self.fixture(themeID: "classic", substrateID: "classic",
                                   backdropID: "classic", night: 0, visitor: nil)
        let t = Date().timeIntervalSince1970
        fixture.game?.drops = [PearlDrop(id: "d1", fishID: "f-dressed", at: t, value: 1)]
        let tank = AquariumView(fixture: fixture)
        let first = try #require(Self.dropBox(tank, layouts: ["f-dressed": .init(x: 300, y: 200)], at: t))
        let landed = try #require(Self.dropBox(tank, layouts: ["f-dressed": .init(x: 700, y: 150)],
                                               at: t + 2))
        let later = try #require(Self.dropBox(tank, layouts: [:], at: t + 30))
        #expect(abs(first.midX - 300) < 1, "it starts under its fish")
        #expect(first.midY < landed.midY - 50, "a fresh drop falls to the sand")
        #expect(abs(landed.midX - 300) < 1, "it rests where it fell, not under the fish's new spot")
        #expect(landed.midX == later.midX, "its fish leaving doesn't move it either")
        #expect(landed.midY == later.midY)
    }

    @Test("a drop the tank finds already old rests at once")
    func oldDropRests() throws {
        var fixture = Self.fixture(themeID: "classic", substrateID: "classic",
                                   backdropID: "classic", night: 0, visitor: nil)
        let t = Date().timeIntervalSince1970
        fixture.game?.drops = [PearlDrop(id: "d1", fishID: "f-dressed", at: t - 600, value: 1)]
        let tank = AquariumView(fixture: fixture)
        let first = try #require(Self.dropBox(tank, layouts: ["f-dressed": .init(x: 300, y: 200)], at: t))
        let next = try #require(Self.dropBox(tank, layouts: ["f-dressed": .init(x: 300, y: 200)],
                                             at: t + 0.5))
        #expect(first == next)
        #expect(first.midY > 400, "on the sand, not up with its fish")
    }
}
