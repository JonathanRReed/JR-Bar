import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
import JRBarCore
import JRBarLEDS
@testable import JRBarApp

/// Render proof for the notch wrap: the tray silhouette against a fake
/// bezel at 4×, so a human can eyeball that the corners match the
/// hardware's own radius and the marks centre inside the bezel — the
/// thing screenshots keep judging. Off by default; set
/// `JRBAR_RENDER_PROOF=1` to write PNGs to JRBAR_RENDER_PROOF_DIR.
@Suite("Notch wrap render proof", .renderProofAppearance)
@MainActor
struct NotchRenderProofTests {
    // ScreenBarHousingRenderProofTests owns the resting tray and light.
    // Those scenes cover dark, dim and lit bands with two, one or no ears.

    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"))
    func expandedCardFooterClearsHigherHousing() throws {
        let scale: CGFloat = 4
        let width: CGFloat = 380
        let notchDepth: CGFloat = 32
        let topInset: CGFloat = 38
        let model = makeTestCardModel()
        model.pinned = true
        model.focus = ScreenBarFocus(style: nil, label: "Codex", word: "Working",
                                     clickSession: nil)

        // Measure and render the real card, including the Agent Overview
        // footer. The test model has every runtime reader disabled.
        let renderedIsland = try Self.renderedIsland(
            model: model, width: width, topInset: topInset,
            notchDepth: notchDepth, bottomAdjustment: 0, scale: scale)
        let islandHeight = renderedIsland.height
        let islandPixels = renderedIsland.bitmap
        try #require(Self.unsupportedPlaceholderFraction(in: islandPixels) < 0.05,
                     "native card render produced AppKit's unsupported-view placeholder")
        let islandImage = try #require(islandPixels.cgImage)
        try Self.requireTopDownBitmapCoordinates(scale: scale)
        let renderedFooterClearance = try Self.footerInkClearance(
            in: islandPixels, scale: scale)

        // Negative control for the old 16-pt total inset. Reducing both the
        // card's reported height and the island frame by 14 points must put
        // the same real footer inside the Screen Bar housing overlap.
        let oldInsetIsland = try Self.renderedIsland(
            model: model, width: width, topInset: topInset,
            notchDepth: notchDepth, bottomAdjustment: -14, scale: scale)
        try #require(Self.unsupportedPlaceholderFraction(in: oldInsetIsland.bitmap) < 0.05,
                     "negative-control card render produced AppKit's unsupported-view placeholder")
        let oldFooterClearance = try Self.footerInkClearance(
            in: oldInsetIsland.bitmap, scale: scale)
        #expect(oldInsetIsland.height == islandHeight - 14,
                "negative control must reproduce the old 14-point-shorter island frame")

        let canvasSize = CGSize(
            width: width,
            height: islandHeight + ScreenBarDesign.bandHeight
                + ScreenBarGeometry.coupledChin + ScreenBarGeometry.coupledSlack)
        let islandFrame = CGRect(x: 0, y: canvasSize.height - islandHeight,
                                 width: width, height: islandHeight)
        let screenBar = ScreenBarView(frame: CGRect(origin: .zero, size: canvasSize))
        screenBar.wingGeometry = ScreenBarWingGeometry(
            notchWidth: 185, notchDepth: notchDepth, bandSpan: width,
            leftExtent: 40, rightExtent: 40)
        screenBar.wings = ScreenBarWings(
            left: ScreenBarWingSlot(text: "Working", provider: "claude"),
            right: ScreenBarWingSlot(text: "Codex", provider: "codex"))
        screenBar.islandFrame = islandFrame
        screenBar.relayout()
        screenBar.display(colors: Array(repeating: RGB(r: 0.25, g: 0.65, b: 1), count: 8))
        screenBar.layoutSubtreeIfNeeded()
        let screenBarPixels = try Self.nativeBitmap(of: screenBar, scale: scale)
        try #require(Self.unsupportedPlaceholderFraction(in: screenBarPixels) < 0.05,
                     "native Screen Bar render produced AppKit's unsupported-view placeholder")
        let screenBarImage = try #require(screenBarPixels.cgImage)

        let housing = try #require(screenBar.housingRect)
        let overlap = housing.maxY - islandFrame.minY
        // The corner grows with the body (`radiusRamp`): this near-empty card is a little under a
        // full card's, and the footer's clearance below is held to the full 28 either way.
        #expect(overlap <= NotchSilhouetteGeometry.maximumExpandedRadius && overlap > 24,
                "the housing climbs the corner of a card this tall: \(overlap)")
        #expect(NotchCardView.islandBottomContentInset >= overlap + 2,
                "the real Agent Overview footer ink clears the higher Screen Bar housing")
        #expect(renderedFooterClearance >= overlap + 1.5,
                "rendered Agent Overview pixels remain above the composited housing")
        #expect(oldFooterClearance < overlap + 1.5,
                "negative control: the old 16-pt inset must fail the rendered footer clearance")
        print("notch footer clearance current=\(renderedFooterClearance) "
              + "oldInset=\(oldFooterClearance) housingOverlap=\(overlap)")

        let pixelsWide = Int(ceil(canvasSize.width * scale))
        let pixelsHigh = Int(ceil(canvasSize.height * scale))
        let context = try #require(CGContext(
            data: nil, width: pixelsWide, height: pixelsHigh,
            bitsPerComponent: 8, bytesPerRow: 0,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.scaleBy(x: scale, y: scale)
        context.setFillColor(CGColor(gray: 0.24, alpha: 1))
        context.fill(CGRect(origin: .zero, size: canvasSize))
        context.draw(islandImage, in: islandFrame)
        // Actual desktop order: the Screen Bar panel is above the island.
        // Native caching captures its CALayers and hosted SwiftUI wings
        // together, avoiding ImageRenderer's AppKit placeholder.
        context.draw(screenBarImage, in: CGRect(origin: .zero, size: canvasSize))

        let image = try #require(context.makeImage())
        let rep = NSBitmapImageRep(cgImage: image)
        let png = try #require(rep.representation(using: .png, properties: [:]))
        let directory = ProofRender.directory
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try png.write(to: directory.appendingPathComponent("expanded-card-composite.png"))
    }

    private static func nativeBitmap(of view: NSView, scale: CGFloat) throws -> NSBitmapImageRep {
        view.layoutSubtreeIfNeeded()
        let size = view.bounds.size
        let bitmap = try #require(NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: Int(ceil(size.width * scale)),
            pixelsHigh: Int(ceil(size.height * scale)),
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        bitmap.size = size
        view.cacheDisplay(in: view.bounds, to: bitmap)
        return bitmap
    }

    private static func renderedIsland(
        model: NotchCardModel,
        width: CGFloat,
        topInset: CGFloat,
        notchDepth: CGFloat,
        bottomAdjustment: CGFloat,
        scale: CGFloat
    ) throws -> (bitmap: NSBitmapImageRep, height: CGFloat) {
        let card = NotchCardView(model: model, style: .island, width: width)
            .padding(.bottom, bottomAdjustment)
        let probe = NSHostingView(rootView: card)
        probe.layoutSubtreeIfNeeded()
        let height = topInset + ceil(probe.fittingSize.height)
        let island = ZStack(alignment: .top) {
            NotchSilhouette(notchDepth: notchDepth, restingRadius: 8).fill(.black)
            card.padding(.top, topInset)
        }
        .frame(width: width, height: height)
        .environment(\.colorScheme, .dark)
        let hosting = NSHostingView(rootView: island)
        hosting.frame = CGRect(x: 0, y: 0, width: width, height: height)
        return (try nativeBitmap(of: hosting, scale: scale), height)
    }

    /// Native cached bitmaps address rows from the top. Prove that mapping
    /// before converting distance from the bottom into a bitmap row.
    private static func requireTopDownBitmapCoordinates(scale: CGFloat) throws {
        let view = NSView(frame: CGRect(x: 0, y: 0, width: 12, height: 12))
        view.wantsLayer = true
        view.layer?.backgroundColor = NSColor.black.cgColor
        let bottomMarker = CALayer()
        bottomMarker.backgroundColor = NSColor.systemRed.cgColor
        bottomMarker.frame = CGRect(x: 0, y: 0, width: 12, height: 3)
        view.layer?.addSublayer(bottomMarker)
        let bitmap = try nativeBitmap(of: view, scale: scale)
        let low = try #require(bitmap.colorAt(x: bitmap.pixelsWide / 2, y: 1))
        let high = try #require(bitmap.colorAt(
            x: bitmap.pixelsWide / 2, y: bitmap.pixelsHigh - 2))
        try #require(high.redComponent > 0.5 && high.redComponent > high.blueComponent,
                     "the final bitmap rows did not contain the bottom marker")
        try #require(low.redComponent < 0.2 && low.greenComponent < 0.2,
                     "bitmap orientation probe did not keep its top edge black")
    }

    private static func footerInkClearance(
        in bitmap: NSBitmapImageRep,
        scale: CGFloat
    ) throws -> CGFloat {
        let scanHeight = min(bitmap.pixelsHigh, Int(80 * scale))
        var lowestInk: Int?
        for y in 0..<scanHeight {
            for x in Int(8 * scale)..<(bitmap.pixelsWide - Int(8 * scale)) {
                guard let color = bitmap.colorAt(x: x, y: bitmap.pixelsHigh - 1 - y), color.alphaComponent > 0.5 else {
                    continue
                }
                if max(color.redComponent, color.greenComponent, color.blueComponent) > 0.08 {
                    lowestInk = y
                    break
                }
            }
            if lowestInk != nil { break }
        }
        return CGFloat(try #require(
            lowestInk, "no Agent Overview footer ink found in the bottom 80 points")) / scale
    }

    /// AppKit's unsupported offscreen representation is a yellow field
    /// with a large red prohibition mark. Reject it before any pixel test
    /// can accidentally treat that artwork as card content.
    private static func unsupportedPlaceholderFraction(in bitmap: NSBitmapImageRep) -> Double {
        var suspicious = 0
        var sampled = 0
        for y in stride(from: 0, to: bitmap.pixelsHigh, by: 4) {
            for x in stride(from: 0, to: bitmap.pixelsWide, by: 4) {
                guard let color = bitmap.colorAt(x: x, y: y) else { continue }
                sampled += 1
                let yellow = color.redComponent > 0.7 && color.greenComponent > 0.5
                    && color.blueComponent < 0.3
                let red = color.redComponent > 0.7 && color.greenComponent < 0.3
                    && color.blueComponent < 0.3
                if yellow || red { suspicious += 1 }
            }
        }
        return sampled == 0 ? 1 : Double(suspicious) / Double(sampled)
    }
}
