import AppKit
import CoreGraphics
import Foundation
import JRBarCore
import JRBarLEDS
import Metal
import QuartzCore
import Testing
@testable import JRBarApp

@MainActor
struct ScreenBarGradientTilesTests {
    private struct Program: Decodable {
        let leds: Int
        let program: String
        let name: String
        enum CodingKeys: String, CodingKey { case leds, program; case name = "case" }
    }

    @Test("the color metric matches its published check pair")
    func metricReference() {
        let blue = ScreenBarColorDifference.Lab(l: 50, a: 2.6772, b: -79.7751)
        let other = ScreenBarColorDifference.Lab(l: 50, a: 0, b: -82.7485)
        #expect(abs(ScreenBarColorDifference.difference(blue, other) - 2.0425) < 0.0001)
    }

    @Test("both tiles carry the interpolation segment across each physical clip edge")
    func partitionCoverage() throws {
        for width: CGFloat in [185, 188, 220, 223] {
            let positions = ScreenBarBlend.columnLocations(bandWidth: width).map { NSNumber(value: Double($0)) }
            let frame = CGRect(x: 7.5, y: 0, width: width, height: 4)
            let rows = 506
            let parts = ScreenBarGradientTile.partition(locations: positions, frames: rows)
            #expect(parts.count > 1)
            #expect(parts.flatMap { Array($0.stops) }.count > positions.count)
            #expect(parts.allSatisfy { $0.stops.count * rows <= ScreenBarGradientTile.valuesPerTurn })
            let widths = parts.map(\.stops.count)
            #expect((widths.max() ?? 0) - (widths.min() ?? 0) <= 1)
            for (left, right) in zip(parts, parts.dropFirst()) {
                let edge = left.clip(in: frame, scale: 2).maxX / width
                #expect(left.stops.upperBound - 1 == right.stops.lowerBound)
                #expect(edge >= positions[right.stops.lowerBound].doubleValue)
                #expect(edge <= positions[left.stops.upperBound].doubleValue)
            }
        }
    }

    @Test("the old face stays visible until every staged tile has an anchored track")
    func stagedInstall() async throws {
        let view = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 220, height: 24))
        view.relayout()
        let rest = Array(repeating: RGB8(r: 12, g: 23, b: 34), count: 8)
        let rows = (0..<432).map { index in
            Array(repeating: RGB8(r: UInt8(index % 200), g: 23, b: 34), count: 8)
        }
        let track = LEDSKeyframeTrack(offsetsMs: (0..<rows.count).map { $0 * 20 }, frames: rows)
        let plan = LEDSKeyframePlan(lead: nil, loop: track, loopStartMs: 0, finalCodes: rest)
        view.gradientRenderer = { plan, width, _, floor, _ in
            ScreenBarGradientFrames.build(plan: plan, width: width, reduced: false, displayFloor: floor)
        }
        func colorAnimations(_ layer: CALayer) -> [CAKeyframeAnimation] {
            let own = layer.animation(forKey: "jrbar.loop") as? CAKeyframeAnimation
            return [own].compactMap { $0 } + (layer.sublayers ?? []).flatMap(colorAnimations)
        }
        var turnCounts: [Int] = []
        view.nextInstallTurn = { [weak view] in
            guard let view else { return }
            #expect(!view.keyframesInstalled)
            turnCounts.append(view.layer.map { colorAnimations($0).count } ?? 0)
        }
        let anchor = CACurrentMediaTime() + 60
        view.crossfadeNextChange(over: 0.10, reduceMotion: false)
        view.play(plan: plan, anchor: anchor)
        await view.waitForKeyframes()
        let root = try #require(view.layer)
        let installed = colorAnimations(root)
        #expect(installed.count > 2)
        #expect(turnCounts.count == installed.count + 1)
        #expect(zip(turnCounts, turnCounts.dropFirst()).allSatisfy { earlier, later in later - earlier == 1 })
        #expect(installed.allSatisfy { $0.beginTime == anchor && $0.repeatCount == .infinity })
        #expect(installed.allSatisfy {
            guard let colors = $0.values as? [[CGColor]] else { return false }
            return colors.count == rows.count && colors.count * (colors.first?.count ?? 0) <= ScreenBarGradientTile.valuesPerTurn
        })
        #expect(view.keyframesInstalled)
        #expect(!view.hasPendingCrossfade)

        view.stopKeyframes()
        #expect(colorAnimations(root).isEmpty)
        view.nextInstallTurn = { [weak view] in view?.stopKeyframes() }
        view.play(plan: plan, anchor: anchor)
        await view.waitForKeyframes()
        #expect(!view.keyframesInstalled)
        #expect(colorAnimations(root).isEmpty)

        var held = false
        var looks: [@MainActor () -> Void] = []
        var stagedTurns = 0
        view.installsHeld = { held }
        view.afterDelay = { _, look in looks.append(look) }
        view.nextInstallTurn = {
            stagedTurns += 1
            if stagedTurns == 2 { held = true }
        }
        view.play(plan: plan, anchor: anchor)
        await view.waitForKeyframes()
        #expect(stagedTurns == 2)
        #expect(!view.keyframesInstalled && view.installWaiting)
        #expect(colorAnimations(root).isEmpty)
        #expect(looks.count == 1)

        held = false
        let resume = try #require(looks.first)
        resume()
        await view.waitForKeyframes()
        #expect(view.keyframesInstalled && !view.installWaiting)
        #expect(colorAnimations(root).count == installed.count)
    }

    /// The entrance and the cycle of every tile under `layer`.
    private func colorTracks(_ layer: CALayer) -> [CAKeyframeAnimation] {
        var found: [CAKeyframeAnimation] = []
        for key in ["jrbar.lead", "jrbar.loop"] {
            if let track = layer.animation(forKey: key) as? CAKeyframeAnimation { found.append(track) }
        }
        for child in layer.sublayers ?? [] { found += colorTracks(child) }
        return found
    }

    private func allColors(_ layer: CALayer) -> [CGColor] {
        var colors: [CGColor] = []
        for track in colorTracks(layer) {
            for frame in track.values as? [[CGColor]] ?? [] { colors += frame }
        }
        return colors
    }

    @Test("colours reach Core Animation in the window's own space, and follow it to another display")
    func colorsAreWrittenInTheWindowSpace() async throws {
        let sampler = LEDSSampler(program: try LEDSProgram.parse(
            "#10421F 250ms linear\n#C03010 250ms linear\nrepeat", ledCount: 8))
        let plan = try #require(LEDSKeyframePlan.render(sampler: sampler))
        let view = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 220, height: 12))
        view.lightReduceMotionOverride = false
        view.nextInstallTurn = {}
        let window = NSWindow(contentRect: view.frame, styleMask: .borderless, backing: .buffered, defer: true)
        window.isReleasedWhenClosed = false
        defer { window.close() }
        window.colorSpace = .displayP3
        window.contentView = view
        view.relayout()
        view.play(plan: plan, anchor: CACurrentMediaTime())
        await view.waitForKeyframes()
        let root = try #require(view.layer)
        let wide = try #require(NSColorSpace.displayP3.cgColorSpace)
        #expect(!allColors(root).isEmpty)
        #expect(allColors(root).allSatisfy { $0.colorSpace == wide })

        window.colorSpace = .sRGB
        view.viewDidChangeBackingProperties()
        await view.waitForKeyframes()
        let plain = try #require(NSColorSpace.sRGB.cgColorSpace)
        #expect(view.keyframesInstalled)
        #expect(!allColors(root).isEmpty)
        #expect(allColors(root).allSatisfy { $0.colorSpace == plain })
    }

    @Test("a colour written in the display's space draws the pixel it drew before")
    func convertedColorsDrawTheSame() throws {
        let codes: [RGB8] = (0..<8).map { (index: Int) -> RGB8 in
            let red = UInt8(index * 36), green = UInt8(255 - index * 30), blue = UInt8(index * 11)
            return RGB8(r: red, g: green, b: blue)
        }
        let plan = LEDSKeyframePlan(lead: nil, loop: nil, loopStartMs: 0, finalCodes: codes)
        let frames = ScreenBarGradientFrames.build(plan: plan, width: 220, reduced: false)
        let space = try #require(CGColorSpace(name: CGColorSpace.displayP3))
        let context = try #require(CGContext(data: nil, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                             space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.setBlendMode(.copy)
        func pixel(_ color: CGColor) throws -> [UInt8] {
            context.setFillColor(color)
            context.fill([CGRect(x: 0, y: 0, width: 1, height: 1)])
            let bytes = try #require(context.data).assumingMemoryBound(to: UInt8.self)
            return (0..<4).map { bytes[$0] }
        }
        for (before, after) in zip(frames.rest, frames.converted(to: space).rest) {
            let old = try pixel(before), new = try pixel(after)
            #expect(old == new)
        }
    }

    private func bracket(_ values: [NSNumber], phase: Double) -> (Int, Int, Double) {
        let high = values.firstIndex { $0.doubleValue >= phase } ?? values.count - 1
        let low = max(0, high - 1)
        let start = values[low].doubleValue
        let span = values[high].doubleValue - start
        return (low, high, span > 0 ? (phase - start) / span : 0)
    }

    private func colors(_ track: ScreenBarGradientFrames.Track, phase: Double) -> [CGColor] {
        let (low, high, fraction) = bracket(track.times, phase: phase)
        let weight = CGFloat(fraction)
        if weight == 0 { return track.colors[low] }
        if weight == 1 { return track.colors[high] }
        return zip(track.colors[low], track.colors[high]).map { a, b in
            let channels = zip(a.components!, b.components!).map { $0 + ($1 - $0) * weight }
            return CGColor(colorSpace: ScreenBarGradientFrames.colorSpace, components: channels)!
        }
    }

    @Test("the audit bank keeps the floor and near-black opacity within one Delta E 2000",
          .enabled(if: MTLCreateSystemDefaultDevice() != nil))
    func perceptualParity() throws {
        let renderer = try #require(ScreenBarMetalRaster())
        let programs: [Program]
        if let path = ProcessInfo.processInfo.environment["JRBAR_AUDIT_PROGRAMS"] {
            programs = try JSONDecoder().decode([Program].self, from: Data(contentsOf: URL(fileURLWithPath: path)))
        } else {
            programs = [
                Program(leds: 8, program: "#10121F 250ms linear\n#000000 250ms linear\nrepeat", name: "black through floor"),
                Program(leds: 8, program: "#FF0000 #004455 300ms linear\nroll-left 1000ms linear\nrepeat", name: "colored roll"),
            ]
        }
        let transfer = try #require(CoreStripTransfer(channelGains: [0.3, 0.318, 1.3]))
        let perceptualBound = 1.0
        var programsCompared = 0
        var framesCompared = 0
        var sawHue = false
        var devicePixels = 0
        var maximumDeviceStep = 0
        var maximumDeviceDelta = 0.0
        var worst = 0.0
        var worstCase = "none (pixel-exact)"
        for entry in programs {
            let program = try LEDSProgram.parse(entry.program, ledCount: entry.leds)
            let sampler = LEDSSampler(program: program, ledCount: entry.leds,
                                      outputLedCount: ScreenBarGeometry.ledCount)
            guard let plan = ScreenBarLightTransfer.plan(sampler: sampler, transfer: transfer) else { continue }
            programsCompared += 1
            for width: CGFloat in [185, 220] {
                let original = ScreenBarGradientFrames.build(plan: plan, width: width, reduced: false)
                let locations = original.locations.map { CGFloat($0.doubleValue) }
                let tracks = [original.lead, original.loop].compactMap { $0 }
                let rows = tracks.map { $0.colors.count }.max() ?? 0
                let shared = ScreenBarGradientTile.partition(locations: original.locations, frames: rows)
                for track in tracks {
                    let solo = ScreenBarGradientTile.partition(locations: original.locations, frames: track.colors.count)
                    // A live lead and loop use the same clips. Once the lead
                    // expires a linked install can use the loop's own clips.
                    let layouts = solo == shared ? [shared] : [shared, solo]
                    let times = track.times.map(\.doubleValue)
                    let cuts = zip(times, times.dropFirst()).compactMap { $0 == $1 ? $0 : nil }
                    let steps = Array(stride(from: 0.0, through: 1.0, by: 1.0 / 16.0))
                    for phase in Set(steps + cuts).sorted() {
                        let colors = colors(track, phase: phase)
                        let (a, b, fraction) = bracket(track.opacityTimes, phase: phase)
                        let opacity = track.opacities[a].doubleValue * (1 - fraction) + track.opacities[b].doubleValue * fraction
                        for (extra, background, glow) in [(0.0, 0.0, 1.0), (3.0, 0.92, 0.16)] {
                            let frame = CGRect(x: 0, y: 0, width: width + extra, height: 2)
                            let expected = try renderer.draw(colors, locations: locations, frame: frame, tiles: nil,
                                                             opacity: opacity * glow, background: background)
                            if !sawHue && background == 0 {
                                // Split for CI's Swift 6.3.3, which gives up type-checking the inline form.
                                let tinted: (Int) -> Bool = { (index: Int) -> Bool in
                                    let red = expected[index], green = expected[index + 1], blue = expected[index + 2]
                                    return red != green || green != blue
                                }
                                sawHue = stride(from: 0, to: expected.count, by: 4).contains(where: tinted)
                            }
                            for tiles in layouts {
                                framesCompared += 1
                                devicePixels += expected.count / 4
                                let actual = try renderer.draw(colors, locations: locations, frame: frame, tiles: tiles,
                                                               opacity: opacity * glow, background: background)
                                if expected == actual { continue }
                                let difference = compare(expected, actual)
                                maximumDeviceStep = max(maximumDeviceStep, difference.deviceStep)
                                maximumDeviceDelta = max(maximumDeviceDelta, difference.deviceDelta)
                                if difference.pointDelta > worst {
                                    worst = difference.pointDelta
                                    worstCase = "\(entry.name), \(width) pt, phase \(phase), point \(difference.x)"
                                }
                            }
                        }
                    }
                }
            }
        }
        #expect(!programs.isEmpty && programsCompared == programs.count)
        #expect(framesCompared > 0)
        #expect(sawHue)
        #expect(worst < perceptualBound, "Delta E 2000 \(worst) at \(worstCase)")
        print("Screen Bar tile parity: \(programsCompared)/\(programs.count) programs, \(framesCompared) frames, \(devicePixels) device pixels, max code step \(maximumDeviceStep), pixel Delta E 2000 \(maximumDeviceDelta), 1 pt bound \(perceptualBound), maximum \(worst), worst \(worstCase)")
    }

    /// Compare each physical pixel, then the linear light in each 1 pt square
    /// on the 2x raster. Metal can distribute the same color's 8-bit rounding
    /// across nearby pixels differently on the two gradient paths.
    private func compare(_ expected: [UInt8], _ actual: [UInt8])
        -> (deviceStep: Int, deviceDelta: Double, pointDelta: Double, x: Int) {
        let rowBytes = expected.count / 2
        var result = (deviceStep: 0, deviceDelta: 0.0, pointDelta: 0.0, x: 0)
        for left in stride(from: 0, to: rowBytes, by: 8) {
            let pixels = [left, left + 4, left + rowBytes, left + rowBytes + 4]
            for pixel in pixels {
                for channel in 0..<3 {
                    let i = pixel + channel
                    result.deviceStep = max(result.deviceStep, abs(Int(expected[i]) - Int(actual[i])))
                }
                func rgb(_ data: [UInt8]) -> UInt32 {
                    UInt32(data[pixel + 2]) << 16 | UInt32(data[pixel + 1]) << 8 | UInt32(data[pixel])
                }
                result.deviceDelta = max(result.deviceDelta, ScreenBarColorDifference.difference(
                    ScreenBarColorDifference.lab(rgb(expected)), ScreenBarColorDifference.lab(rgb(actual))))
            }
            func light(_ data: [UInt8]) -> ScreenBarColorDifference.Lab {
                func channel(_ index: Int) -> Double {
                    pixels.reduce(0) { $0 + ScreenBarColorDifference.linear[Int(data[$1 + index])] } / 4
                }
                return ScreenBarColorDifference.lab(red: channel(2), green: channel(1), blue: channel(0))
            }
            let error = ScreenBarColorDifference.difference(light(expected), light(actual))
            if error > result.pointDelta {
                result.pointDelta = error
                result.x = left / 8
            }
        }
        return result
    }
}

/// Use the compositor's gradient shader. Core Graphics bitmap gradients
/// can round differently when the same stop lists are drawn in clips.
@MainActor
private final class ScreenBarMetalRaster {
    let queue: any MTLCommandQueue
    let texture: any MTLTexture
    let renderer: CARenderer

    init?() {
        guard let device = MTLCreateSystemDefaultDevice(),
              let commandQueue = device.makeCommandQueue(),
              let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        let descriptor = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm,
            width: 448, height: 8, mipmapped: false)
        descriptor.usage = [.renderTarget, .shaderRead]
        descriptor.storageMode = .shared
        guard let destination = device.makeTexture(descriptor: descriptor) else { return nil }
        queue = commandQueue
        texture = destination
        renderer = CARenderer(mtlTexture: destination, options: [
            kCARendererMetalCommandQueue: commandQueue, kCARendererColorSpace: space
        ])
        renderer.bounds = CGRect(x: 0, y: 0, width: 448, height: 8)
    }

    func draw(_ colors: [CGColor], locations: [CGFloat], frame: CGRect, tiles: [ScreenBarGradientTile]?,
              opacity: Double, background: CGFloat) throws -> [UInt8] {
        let pixels = Int(frame.width * 2)
        let output = CGRect(x: 0, y: 0, width: pixels, height: 8)
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = texture
        pass.colorAttachments[0].loadAction = .clear
        pass.colorAttachments[0].storeAction = .store
        pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0)
        let clear = try #require(queue.makeCommandBuffer())
        let encoder = try #require(clear.makeRenderCommandEncoder(descriptor: pass))
        encoder.endEncoding()
        clear.commit()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let root = CALayer()
        root.frame = renderer.bounds
        root.backgroundColor = CGColor(gray: background, alpha: 1)
        let parent = CAGradientLayer()
        parent.frame = output
        parent.opacity = Float(opacity)
        parent.startPoint = CGPoint(x: 0, y: 0.5)
        parent.endPoint = CGPoint(x: 1, y: 0.5)
        root.addSublayer(parent)
        let positions = locations.map { NSNumber(value: Double($0)) }
        if let tiles {
            let staged = ScreenBarGradientTiles(slices: tiles, locations: positions, rest: colors)
            staged.layout(in: output, scale: 1)
            parent.addSublayer(staged.root)
            staged.root.isHidden = false
        } else {
            parent.locations = positions
            parent.colors = colors
        }
        renderer.layer = root
        CATransaction.commit()
        defer { renderer.layer = nil }
        CATransaction.flush()
        renderer.beginFrame(atTime: CACurrentMediaTime(), timeStamp: nil)
        renderer.addUpdate(renderer.bounds)
        renderer.render()
        renderer.endFrame()
        let fence = try #require(queue.makeCommandBuffer())
        fence.commit()
        fence.waitUntilCompleted()
        try #require(fence.status == .completed)
        var bytes = Array(repeating: UInt8(0), count: pixels * 8)
        texture.getBytes(&bytes, bytesPerRow: pixels * 4, from: MTLRegionMake2D(0, 3, pixels, 2), mipmapLevel: 0)
        return bytes
    }
}
