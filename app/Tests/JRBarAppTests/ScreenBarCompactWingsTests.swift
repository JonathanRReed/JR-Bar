import JRBarTestSupport
import AppKit
import SwiftUI
import Testing
import JRBarCore
import JRBarLEDS
import JRBarUI
@testable import JRBarApp

@MainActor
@Suite("Compact Notch shoulders", .renderProofAppearance)
struct ScreenBarCompactWingsTests {
    nonisolated static let renderEnabled = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"

    private func view() -> ScreenBarView {
        let view = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 480, height: 64))
        view.wingGeometry = ScreenBarWingGeometry(notchWidth: 186, notchDepth: 32,
                                                 bandSpan: 480, leftExtent: 132, rightExtent: 132)
        return view
    }

    @Test("Codex retains visible ink while native menu items are revealed",
          .enabled(if: renderEnabled), arguments: [false, true])
    func persistentCodexGlyph(menuRevealed: Bool) throws {
        let bar = view()
        bar.earRecoveryReduceMotionOverride = true
        bar.wings = ScreenBarWings(left: ScreenBarWingSlot(text: "Working", provider: "codex"))
        if menuRevealed {
            let edge = bar.bounds.midX + 186 / 2
            bar.rightEarLimit = edge
        }
        let left = try #require(bar.leftWingRect)
        #expect(left.width == 17)
        let scene = ZStack(alignment: .top) {
            ProofDesktop(dark: true)
            HostedBar(view: bar).frame(width: bar.bounds.width, height: bar.bounds.height)
        }
        let bitmap = try ProofRender.render(scene.frame(width: 480, height: 100),
            size: CGSize(width: 480, height: 100), scale: 2, settle: 0.05)
        let x0 = Int(ceil(left.minX * 2)) + 2
        let x1 = Int(floor(left.maxX * 2)) - 2
        let y0 = Int((bar.bounds.height - left.maxY) * 2) + 4
        let y1 = Int((bar.bounds.height - left.minY) * 2) - 4
        var brightPixels = 0
        for y in y0..<y1 {
            for x in x0..<x1 {
                if let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB),
                   max(color.redComponent, color.greenComponent, color.blueComponent) > 0.7 {
                    brightPixels += 1
                }
            }
        }
        #expect(brightPixels > 10, "An active provider must not become an empty black cap")
        let png = try #require(bitmap.representation(using: .png, properties: [:]))
        try FileManager.default.createDirectory(at: ProofRender.directory, withIntermediateDirectories: true)
        try png.write(to: ProofRender.directory.appendingPathComponent("persistent-codex-menu-\(menuRevealed).png"))
    }

    @Test("bare provider glyphs adapt without changing shoulder widths or privacy groups")
    func providerGlyphSizes() throws {
        let slot = ScreenBarWingSlot(text: "Working", provider: "codex")
        var privateSlot = slot
        privateSlot.sensors = NotchSensorState(microphoneInUse: false, cameraInUse: true)
        #expect(privateSlot.minimumMarkWidth == 17)
    }

    private struct HostedBar: NSViewRepresentable {
        let view: ScreenBarView
        func makeNSView(context: Context) -> ScreenBarView { view }
        func updateNSView(_ nsView: ScreenBarView, context: Context) {}
    }

    @Test("Blue coupled light stays outside the island and inside its housing",
          .enabled(if: renderEnabled), arguments: [1.0, 2.0])
    func blueCoupledJoinClipsLight(scale: Double) throws {
        let size = CGSize(width: 500, height: 200)
        for height: CGFloat in [32, 64, 120] {
            let bar = ScreenBarView(frame: CGRect(origin: .zero, size: size))
            let island = CGRect(x: height == 32 ? 157 : 90, y: 200 - height,
                                width: height == 32 ? 186 : 320, height: height)
            bar.updateLayout {
                bar.wingGeometry = ScreenBarWingGeometry(notchWidth: 186, notchDepth: 32,
                    bandSpan: 500, leftExtent: 132, rightExtent: 132, menuRowStemWidth: 186)
                bar.islandFrame = island
                bar.wings = ScreenBarWings(left: ScreenBarWingSlot(text: "Left", symbol: "circle.fill"),
                    right: ScreenBarWingSlot(text: "Right", symbol: "circle.fill"))
            }
            bar.display(colors: Array(repeating: RGB(r: 0, g: 0.3, b: 1), count: 8))
            let housing = try #require(bar.housingPaintPath)
            let islandPath = try #require(ScreenBarTrayShape.islandPath(island,
                stemWidth: 186, notchDepth: 32, radius: bar.notchCornerRadius))
            let band = bar.bandRect
            let scene = HostedBar(view: bar).frame(width: size.width, height: size.height)
                .background(Color(white: 0.2))
            let bitmap = try ProofRender.render(scene, size: size, scale: scale)
            var litStripPixels = 0
            var excludedPixels = 0
            for y in 0..<Int(size.height * scale) {
                for x in 0..<Int(size.width * scale) {
                    let point = CGPoint(x: (Double(x) + 0.5) / scale,
                        y: size.height - (Double(y) + 0.5) / scale)
                    guard let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else { continue }
                    let blue = color.blueComponent - max(color.redComponent, color.greenComponent)
                    if band.insetBy(dx: 2, dy: 0.5).contains(point) {
                        if blue > 0.15 { litStripPixels += 1 }
                    }
                    // Stay one pixel inside the exclusion to avoid testing edge antialiasing.
                    let pixel = 1 / scale
                    let insideIsland = [CGPoint(x: point.x - pixel, y: point.y - pixel),
                        CGPoint(x: point.x + pixel, y: point.y + pixel)].allSatisfy { islandPath.contains($0) }
                    if insideIsland && !housing.contains(point) {
                        excludedPixels += 1
                        #expect(blue < 0.1, "Blue light must not paint the excluded island")
                    }
                }
            }
            #expect(excludedPixels > 20)
            #expect(litStripPixels > 20, "Clipping keeps the intended strip below the chin lit")
            let png = try #require(bitmap.representation(using: .png, properties: [:]))
            try FileManager.default.createDirectory(at: ProofRender.directory, withIntermediateDirectories: true)
            try png.write(to: ProofRender.directory.appendingPathComponent(
                "blue-coupled-join-height-\(Int(height))-scale-\(Int(scale)).png"))
        }
    }

}
