import AppKit
import JRBarCore
import JRBarLEDS
import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp

@MainActor
@Suite(.serialized, .renderProofAppearance)
struct ScreenBarHousingRenderProofTests {
    private static let size = CGSize(width: 1512, height: 60)
    private static let depth: CGFloat = 32
    private static let notchWidth: CGFloat = 185
    private static let scale: CGFloat = 3

    private enum Light: String, CaseIterable {
        case dark = "Dark"
        case dim = "Dim"
        case bright = "Ask"
        case breath = "Working / breathing low point"

        var colors: [RGB] {
            switch self {
            case .dark:
                return Array(repeating: .black, count: 8)
            case .dim:
                let working = RGB(r: 0.20, g: 0.103, b: 0.073)
                return Array(repeating: working, count: 3) + Array(repeating: .black, count: 5)
            case .breath:
                return Array(repeating: RGB(r: 0.085, g: 0.041, b: 0.012), count: 8)
            case .bright:
                return Array(repeating: RGB(r: 1, g: 0.54, b: 0.04), count: 8)
            }
        }
    }

    private enum Ears: String, CaseIterable {
        case both = "both ears"
        case one = "one ear"
        case none = "no ears"

        func wings(light: Light) -> ScreenBarWings {
            guard self != .none else { return .empty }
            let left = ScreenBarWingSlot(text: "Claude", provider: "claude",
                meter: light == .bright ? 0.4 : nil, tone: light == .bright ? .attention : .neutral)
            guard self != .one else { return ScreenBarWings(left: left) }
            let right = ScreenBarWingSlot(text: "Codex", provider: "codex", meter: 0,
                sensors: light == .dim ? nil : NotchSensorState(microphoneInUse: true))
            return ScreenBarWings(left: left, right: right)
        }
    }

    private struct State {
        let light: Light
        let ears: Ears

        static let all = Ears.allCases.flatMap { ears in Light.allCases.map { State(light: $0, ears: ears) } }
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"))
    func housingOnLightAndDarkDesktops() throws {
        try renderRows()
    }

    @Test func dimFramesKeepHueAndReachTheDisplayFloor() throws {
        let dim = RGB8(r: 51, g: 26, b: 19)
        let floor = 0.50
        let plan = LEDSKeyframePlan(lead: nil, loop: nil, loopStartMs: 0, finalCodes: [dim])
        let prepared = ScreenBarGradientFrames.build(plan: plan, width: 185, reduced: true, displayFloor: floor)
        let color = try #require(prepared.rest.first?.components)
        #expect(abs(color[0] - floor) < 1e-5)
        #expect(abs(color[1] / color[0] - 26.0 / 51) < 0.004)
        #expect(abs(color[2] / color[0] - 19.0 / 51) < 0.004)
        #expect(prepared.restingOpacity == 1)
        #expect(ScreenBarBlend.restingVisibility(peak: dim.rgb.maxChannel) == 1)
        let unlifted = ScreenBarBlend.stops(colors: [dim.rgb], bandWidth: 185,
                                            alphaScale: ScreenBarBlend.coreAlpha)
        let raw = try #require(unlifted.first)
        #expect(abs(raw.r - dim.rgb.r) < 0.001)
    }

    @Test func aCosineBreathKeepsItsBackingThroughoutTheLitLoop() throws {
        let text = "#BC6929 700ms cosine\n#160B04 700ms cosine\nrepeat"
        let sampler = LEDSSampler(program: try LEDSProgram.parse(text, ledCount: 8))
        let plan = try #require(LEDSKeyframePlan.render(sampler: sampler))
        let track = try #require(plan.loop)
        let frames = ScreenBarGradientFrames.build(plan: plan, width: 185, reduced: false)
        let loop = try #require(frames.loop)
        var litFrames = 0
        for ms in 0..<track.durationMs {
            let sample = sampler.codes(atMilliseconds: plan.loopStartMs + ms)
            if sample.contains(where: { $0 != .black }) {
                litFrames += 1
                let time = Double(ms) / Double(track.durationMs)
                #expect(opacity(in: loop, at: time) > 0)
            }
        }
        #expect(litFrames == track.durationMs)
    }

    @Test func aBlackBeatClearsAndFadesOnBothSides() throws {
        let black = RGB8.black
        let bright = RGB8(r: 153, g: 82, b: 32)
        let durations = [0, 600, 900, 1500]
        let track = LEDSKeyframeTrack(offsetsMs: durations, frames: [[bright], [black], [black], [bright]])
        let plan = LEDSKeyframePlan(lead: nil, loop: track, loopStartMs: 0, finalCodes: [black])
        let frames = ScreenBarGradientFrames.build(plan: plan, width: 185, reduced: false)
        let loop = try #require(frames.loop)
        #expect(loop.opacities.map(\.floatValue) == [1, 1, 0, 0, 1, 1])
        #expect(opacity(in: loop, at: 0.5) == 0)
        #expect(opacity(in: loop, at: 0.39) == 1)
        #expect(opacity(in: loop, at: 0.61) == 1)
        #expect(abs(opacity(in: loop, at: 0.398) - 0.255) < 0.002)
        #expect(abs(opacity(in: loop, at: 0.602) - 0.255) < 0.002)
    }

    private func opacity(in track: ScreenBarGradientFrames.Track, at time: Double) -> Double {
        let times = track.opacityTimes.map(\.doubleValue)
        let values = track.opacities.map(\.doubleValue)
        let high = times.firstIndex { $0 >= time } ?? times.count - 1
        guard high > 0 else { return values[0] }
        let low = high - 1
        let t = (time - times[low]) / (times[high] - times[low])
        return values[low] + (values[high] - values[low]) * t
    }

    private func renderRows() throws {
        let name = "final"
        let title = "C3 Tight ears"
        for dark in [true, false] {
            let wallpaperOnly = try ProofRender.render(desktop(dark: dark, bar: nil),
                size: Self.size, dark: dark, scale: Self.scale, settle: 0.03)
            var sheet: [ProofCell] = []
            var zoom: [ProofCell] = []
            for state in State.all {
                let bar = ScreenBarView(frame: CGRect(origin: .zero, size: Self.size))
                bar.updateLayout {
                    bar.wingGeometry = ScreenBarWingGeometry(notchWidth: Self.notchWidth,
                        notchDepth: Self.depth, leftExtent: 50, rightExtent: 50, backingScale: Self.scale)
                    bar.islandFrame = CGRect(x: (Self.size.width - Self.notchWidth) / 2,
                        y: Self.size.height - Self.depth, width: Self.notchWidth, height: Self.depth)
                    bar.wings = state.ears.wings(light: state.light)
                }
                bar.display(colors: state.light.colors)
                let bitmap = try ProofRender.render(desktop(dark: dark, bar: bar),
                    size: Self.size, dark: dark, scale: Self.scale, settle: 0.03)
                if state.light == .dark {
                    let center = Int(Self.size.width * Self.scale / 2)
                    let floor = Int(Self.depth * Self.scale)
                    let drop = Int(ScreenBarGeometry.restingLipDepth * Self.scale)
                    #expect((floor..<(floor + drop)).allSatisfy { y in
                        bitmap.colorAt(x: center, y: y) == wallpaperOnly.colorAt(x: center, y: y)
                    }, "True black leaves the wallpaper untouched")
                }
                if state.light == .dim || state.light == .breath {
                    let x = Int(((Self.size.width - Self.notchWidth) / 2 + 29) * Self.scale)
                    let y = Int((Self.depth + 1) * Self.scale)
                    let color = try #require(bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB))
                    #expect(color.redComponent > 0.43)
                    #expect(color.redComponent > color.greenComponent && color.greenComponent > color.blueComponent)
                }
                let label = "\(title) · \(state.light.rawValue) / \(state.ears.rawValue)"
                let crop = CGRect(x: (Self.size.width - 312) / 2, y: 0, width: 312, height: Self.size.height)
                let thumbnail = try cropImage(bitmap, rect: crop, magnification: 1)
                sheet.append(ProofCell(label: label, bitmap: thumbnail))
                if state.ears == .both && state.light != .bright {
                    let detail = CGRect(x: crop.minX, y: 6, width: crop.width, height: 38)
                    let enlarged = try cropImage(bitmap, rect: detail, magnification: 2)
                    zoom.append(ProofCell(label: label, bitmap: enlarged))
                }
            }
            let wallpaper = dark ? "dark" : "light"
            try ProofContactSheet.write(sheet, columns: State.all.count,
                title: "Screen Bar · \(wallpaper) desktop · 3×", name: "\(name)-\(wallpaper)")
            try ProofContactSheet.write(zoom, columns: 3,
                title: "Screen Bar · \(wallpaper) desktop · 6× detail", name: "\(name)-\(wallpaper)-zoom")
        }
    }

    private func cropImage(_ bitmap: NSBitmapImageRep, rect: CGRect,
                           magnification: Int) throws -> NSBitmapImageRep {
        let source = try #require(bitmap.cgImage)
        let pixels = rect.applying(CGAffineTransform(scaleX: Self.scale, y: Self.scale))
        let cropped = try #require(source.cropping(to: pixels))
        let width = cropped.width * magnification
        let height = cropped.height * magnification
        let context = try #require(CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
            bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        context.interpolationQuality = .none
        context.draw(cropped, in: CGRect(x: 0, y: 0, width: width, height: height))
        return NSBitmapImageRep(cgImage: try #require(context.makeImage()))
    }

    private func desktop(dark: Bool, bar: ScreenBarView?) -> some View {
        let size = Self.size
        let depth = Self.depth
        let colors: [Color] = dark ? [.black, Color.indigo.opacity(0.5)] : [Color.cyan.opacity(0.24), .white]
        let row: Color = dark ? Color.black.opacity(0.72) : Color.white.opacity(0.58)
        let cutout = NotchSilhouette(notchDepth: depth, restingRadius: 8, notchWidth: Self.notchWidth)
        return ZStack(alignment: .topLeading) {
            LinearGradient(colors: colors, startPoint: .bottomLeading, endPoint: .topTrailing)
            Rectangle().fill(row).frame(height: depth)
            menus(dark: dark)
            cutout.fill(.black).frame(width: Self.notchWidth, height: depth)
                .position(x: size.width / 2, y: depth / 2)
            if let bar { HostedBar(bar: bar).frame(width: size.width, height: size.height) }
        }
        .frame(width: size.width, height: size.height)
    }

    private func menus(dark: Bool) -> some View {
        let ink: Color = dark ? .white : .black
        let font = Font(NSFont.menuBarFont(ofSize: 0) as CTFont)
        let midY = Self.depth / 2
        return ZStack(alignment: .topLeading) {
            HStack(spacing: 17) {
                Image(systemName: "apple.logo")
                ForEach(["Finder", "File", "Edit", "View", "Go", "Window"], id: \.self) { Text($0) }
            }
            .position(x: 199, y: midY)
            Text("Help").position(x: 620, y: midY)
            Image(systemName: "chevron.left.2").position(x: 887, y: midY)
            Image(systemName: "battery.75percent").position(x: 934, y: midY)
            Image(systemName: "wifi").position(x: 965, y: midY)
            Text("Sun Nov 29  1:13 PM").position(x: 1431, y: midY)
        }
        .font(font)
        .foregroundStyle(ink)
    }

    private struct HostedBar: NSViewRepresentable {
        let bar: ScreenBarView
        func makeNSView(context: Context) -> ScreenBarView { bar }
        func updateNSView(_ view: ScreenBarView, context: Context) {}
    }
}
