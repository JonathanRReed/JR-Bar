import AppKit
import QuartzCore
import SwiftUI
import Testing
@testable import JRBarApp

@MainActor
struct NotchCompositorParityTests {
    private func raster(_ layer: CALayer, in size: CGSize) throws -> [UInt8] {
        let width = Int(size.width * 2)
        let height = Int(size.height * 2)
        let context = try #require(CGContext(data: nil, width: width, height: height,
            bitsPerComponent: 8, bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.scaleBy(x: 2, y: 2)
        layer.render(in: context)
        return Array(UnsafeRawBufferPointer(start: context.data, count: width * height * 4))
    }

    @Test("the opacity track reproduces the original face at twelve phases")
    func breathPhases() throws {
        let size = CGSize(width: 24, height: 12)
        let layer = CALayer()
        layer.frame.size = size
        layer.backgroundColor = NSColor.white.cgColor
        let track = NotchBreathLayer.phases()
        var matched = 0
        for phase in 0..<12 {
            let seconds = Double(phase) * 2.6 / 12
            let swell = (1 - cos(seconds * .pi * 2 / 2.6)) / 2
            layer.opacity = Float(0.85 + 0.15 * swell)
            let expected = try raster(layer, in: size)
            layer.opacity = Float(track[phase * 10])
            let actual = try raster(layer, in: size)
            if actual == expected { matched += 1 }
        }
        #expect(matched == 12)
    }

    @Test("the playing layers match the capsule path at twelve phases")
    func barPhases() throws {
        let config = DecorativeBarLayers.Config(count: 6, color: .white, width: 2.4, spacing: 1.5,
                                                 height: 10, interval: 1.0 / 12)
        let size = CGSize(width: 22, height: 10)
        let layer = CAShapeLayer()
        layer.frame.size = size
        layer.fillColor = config.color.cgColor
        var matched = 0
        for step in 0..<12 {
            let phase = Double(step) * DecorativeBarLayers.period / 12
            for index in 0..<config.count {
                let height = 3 + 7 * Swift.abs(sin(phase * 3.2 + Double(index) * 1.9))
                let rect = CGRect(x: CGFloat(index) * 3.9, y: (10 - height) / 2, width: 2.4, height: height)
                layer.path = Capsule(style: .continuous).path(in: rect).cgPath
                let expected = try raster(layer, in: size)
                layer.path = DecorativeBarLayers.path(index: index, phase: phase, config: config)
                let actual = try raster(layer, in: size)
                if actual == expected { matched += 1 }
            }
        }
        #expect(matched == 72)
    }
}
