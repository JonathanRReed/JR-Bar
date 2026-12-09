import JRBarTestSupport
import AppKit
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

@Suite("Menu-row wings", .serialized, .renderProofAppearance)
@MainActor
struct ScreenBarBelowRowTests {
    @Test func restoredHeaderIncludesTheTwoPointWingDrop() {
        let frame = CGRect(x: 0, y: 0, width: 400, height: 200)
        let point = CGPoint(x: 200, y: 167)
        #expect(!ScreenBarInteraction.isWingRestorationHeader(point, frame: frame, headerHeight: 32))
        #expect(ScreenBarInteraction.isWingRestorationHeader(point, frame: frame, headerHeight: 32 + ScreenBarGeometry.wingEarDrop))
        #expect(!ScreenBarInteraction.isWingRestorationHeader(CGPoint(x: 200, y: 165),
                                                               frame: frame, headerHeight: 32 + ScreenBarGeometry.wingEarDrop))
    }

    @Test func restorationUsesTheOldScreenRectAfterTheMenuRowShrinks() throws {
        let bar = view()
        let wing = try #require(bar.leftWingRect)
        let windowOrigin = CGPoint(x: 4000, y: 1600)
        let oldWing = wing.offsetBy(dx: windowOrigin.x, dy: windowOrigin.y)
        let point = CGPoint(x: 4138, y: 1648)
        #expect(oldWing.contains(point))
        bar.wings = .empty
        #expect(!bar.isMenuSafePoint(CGPoint(x: point.x - windowOrigin.x, y: point.y - windowOrigin.y)))

        let rects: [ScreenBarWingSide: CGRect] = [.left: oldWing]
        let header = CGRect(x: 4147, y: 1520, width: 186, height: 144)
        #expect(ScreenBarController.wingRestorationContains(point, dismissedRects: rects,
            island: nil, headerHeight: 44, isMenuSafe: false))
        #expect(!ScreenBarController.wingRestorationContains(CGPoint(x: wing.midX, y: wing.midY),
            dismissedRects: rects, island: nil, headerHeight: 44, isMenuSafe: false))
        #expect(!ScreenBarController.wingRestorationContains(CGPoint(x: 4240, y: 1650),
            dismissedRects: rects, island: header, headerHeight: 44, isMenuSafe: false))
        #expect(ScreenBarController.wingRestorationContains(CGPoint(x: 4240, y: 1650),
            dismissedRects: rects, island: header, headerHeight: 44, isMenuSafe: true))
    }

    @Test func theBandUnderAGrownIslandCanRestoreWings() {
        let island = CGRect(x: 620, y: 790, width: 400, height: 200)
        let band = CGRect(x: 620, y: 788, width: 400, height: 3)
        let rects: [ScreenBarWingSide: CGRect] = [.left: CGRect(x: 730, y: 962, width: 17, height: 20)]
        #expect(ScreenBarController.wingRestorationContains(CGPoint(x: 820, y: 789),
            dismissedRects: rects, band: band, island: island, headerHeight: 44, isMenuSafe: true))
        #expect(!ScreenBarController.wingRestorationContains(CGPoint(x: 820, y: 840),
            dismissedRects: rects, band: band, island: island, headerHeight: 44, isMenuSafe: true))
    }

    private func view() -> ScreenBarView {
        let bar = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 480, height: 64))
        bar.wingGeometry = ScreenBarWingGeometry(notchWidth: 186, notchDepth: 32,
            bandSpan: 480, leftExtent: 132, rightExtent: 132, menuRowStemWidth: 186)
        bar.wings = ScreenBarWings(
            left: ScreenBarWingSlot(text: "Codex working", provider: "codex", workingActivity: true),
            right: ScreenBarWingSlot(text: "Usage", meter: 0.7))
        return bar
    }

    @Test func nativeOverflowStaysOutsidePaintAndHoverRegions() throws {
        let bar = view()
        let left = try #require(bar.leftWingRect)
        let right = try #require(bar.rightWingRect)
        #expect(left.width == 17 && right.width == 19)
        #expect(left.height == 20 && left.midY == bar.bounds.height - 16)
        let tray = try #require(bar.trayRect)
        let paint = ScreenBarGeometry.trayPath(tray, stemWidth: 186, notchDepth: 32, radius: 8)
        let housing = try #require(bar.housingPaintPath)
        let nativeInput = try #require(bar.nativeShoulderPath)
        for x in stride(from: bar.bounds.midX + 93 + 21, through: bar.bounds.midX + 93 + 38, by: 2) {
            for depth in stride(from: CGFloat(1), through: 31, by: 2) {
                let point = CGPoint(x: x, y: bar.bounds.height - depth)
                #expect(!paint.contains(point) && !housing.contains(point))
                #expect(!nativeInput.contains(point))
                #expect(!bar.isMenuSafePoint(point))
                #expect(!bar.interactionRects.contains { $0.contains(point) })
            }
        }
        #expect(paint.contains(CGPoint(x: left.midX, y: left.midY)))
        #expect(paint.contains(CGPoint(x: right.midX, y: right.midY)))
        #expect(nativeInput.contains(CGPoint(x: left.midX, y: left.midY)))
        #expect(nativeInput.contains(CGPoint(x: right.midX, y: right.midY)))
        let before = (left, right, bar.bandRect)
        bar.configureWingLayout(geometry: bar.wingGeometry,
            leftLimit: left.maxX - 1, rightLimit: right.minX + 1)
        #expect(bar.leftWingRect == nil && bar.rightWingRect == nil)
        #expect(bar.bandRect.maxY == before.2.maxY)
        #expect(bar.bandRect.width < before.2.width)
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func fullSizeWingsLeaveNativeChevronVisible() throws {
        let bar = view()
        var marked = bar.wings
        marked.left?.sensors = NotchSensorState(cameraInUse: true)
        marked.left?.accessory = .init(symbol: "cup.and.saucer.fill", tone: .attention, compactTurn: true)
        bar.wings = marked
        let scene = ZStack(alignment: .topLeading) {
            Color.gray.opacity(0.2).frame(height: 32)
            Image(systemName: "chevron.left.2")
                .font(.system(size: 13, weight: .medium)).foregroundStyle(.white)
                .position(x: 362, y: 16)
            HostedBar(bar: bar).frame(width: 480, height: bar.bounds.height)
        }
        .frame(width: 480, height: 96, alignment: .topLeading)
        .background(Color(white: 0.08))
        .environment(\.renderSnapshot, true)
        let bitmap = try ProofRender.render(scene, size: CGSize(width: 480, height: 96), scale: 2)
        let background = try #require(bitmap.colorAt(x: 708, y: 4)?.usingColorSpace(.deviceRGB))
        #expect(background.redComponent > 0.08 && background.redComponent < 0.6)
        var ink = 0
        for y in 12..<52 {
            for x in 706..<740 {
                if let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB),
                   min(color.redComponent, color.greenComponent, color.blueComponent) > 0.7 { ink += 1 }
            }
        }
        #expect(ink > 10, "The native-chevron fixture must remain visible under the wing overlay")
        var quotaInk = 0
        for y in 16..<48 {
            for x in 668..<702 {
                if let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB),
                   min(color.redComponent, color.greenComponent, color.blueComponent) > 0.7 { quotaInk += 1 }
            }
        }
        #expect(quotaInk > 10, "The full-size right wing must keep its quota ring visible")
        var providerInk = 0
        var cameraInk = 0
        var accessoryInk = 0
        for y in 16..<48 {
            for x in 258..<294 {
                if let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB),
                   color.blueComponent > 0.5,
                   color.blueComponent > color.redComponent * 1.5 {
                    providerInk += 1
                }
            }
        }
        for y in 52..<62 {
            for x in 264..<286 {
                if let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB),
                   color.greenComponent > 0.5,
                   color.greenComponent > color.redComponent * 1.5,
                   color.greenComponent > color.blueComponent * 1.5 {
                    cameraInk += 1
                }
            }
        }
        for y in 0..<64 {
            for x in 256..<294 {
                if let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB),
                   color.redComponent > 0.6, color.greenComponent > 0.15,
                   color.redComponent > color.blueComponent * 1.5 { accessoryInk += 1 }
            }
        }
        #expect(accessoryInk == 0, "Privacy keeps priority over the compact awake accessory")
        #expect(providerInk > 10, "The provider mark must remain visible above its privacy dot")
        #expect(cameraInk > 3, "The camera dot must share the provider cap inside the 32-point menu row")
        // Save the bitmap we asserted. Rehosting the same AppKit view for a
        // second render can lose its hosted marks when the first window closes.
        let png = try #require(bitmap.representation(using: .png, properties: [:]))
        try FileManager.default.createDirectory(at: ProofRender.directory, withIntermediateDirectories: true)
        try png.write(to: ProofRender.directory.appendingPathComponent("below-row-wings-native-chevron.png"))
    }

    private struct HostedBar: NSViewRepresentable {
        let bar: ScreenBarView
        func makeNSView(context: Context) -> ScreenBarView { bar }
        func updateNSView(_ view: ScreenBarView, context: Context) {}
    }
}
