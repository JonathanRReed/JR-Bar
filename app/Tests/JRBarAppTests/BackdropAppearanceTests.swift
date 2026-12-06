import AppKit
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Open glass backdrops follow display settings")
@MainActor
struct BackdropAppearanceTests {
    enum Surface: String, CaseIterable {
        case palette, paletteHUD, setup, whatsNew
    }

    @Test(arguments: Surface.allCases)
    func existingBackdropsFollowLightDarkContrastAndTransparency(_ surface: Surface) throws {
        var options = GlassBackdrop.DisplayOptions(reduceTransparency: true, increaseContrast: false)
        let frame = NSRect(x: 0, y: 0, width: 360, height: 100)
        let content: NSView
        let plate: NSView
        let panel: NSPanel?
        switch surface {
        case .palette:
            let palette = PalettePanel(content: Text("Synthetic command"), displayOptions: { options })
            panel = palette
            plate = try #require(palette.contentView)
            content = try #require(plate.subviews.first?.subviews.first)
        case .paletteHUD:
            panel = nil
            content = NSView(frame: frame)
            plate = GlassBackdrop.adaptive(around: content, frame: frame, cornerRadius: PaletteHUD.height / 2,
                                           displayOptions: { options })
        case .setup, .whatsNew:
            panel = nil
            let hosting = NSViewController()
            hosting.view = NSView(frame: frame)
            content = hosting.view
            let controller = WindowContentLifecycle.glassPlate(around: hosting, size: frame.size,
                                                               displayOptions: { options })
            plate = controller.view
        }
        defer { withExtendedLifetime(panel) {} }
        plate.appearance = try #require(NSAppearance(named: .darkAqua))
        #expect(try brightness(of: plate) < 0.5)
        plate.appearance = try #require(NSAppearance(named: .aqua))
        #expect(try brightness(of: plate) > 0.9)

        options.increaseContrast = true
        Self.displayOptionsChanged()
        #expect(plate.layer?.borderWidth == 1)
        #expect(plate.layer?.borderColor != nil)
        options.reduceTransparency = false
        Self.displayOptionsChanged()
        #expect(plate.layer?.backgroundColor == nil)
        #expect(content.isDescendant(of: plate))
        options.increaseContrast = false
        options.reduceTransparency = true
        Self.displayOptionsChanged()
        #expect(plate.layer?.borderWidth == 0)
        #expect(try brightness(of: plate) > 0.9)
        #expect(content.isDescendant(of: plate))
    }

    private func brightness(of view: NSView) throws -> CGFloat {
        let background = try #require(view.layer?.backgroundColor)
        let color = try #require(NSColor(cgColor: background)?.usingColorSpace(.sRGB))
        return color.redComponent
    }

    private static func displayOptionsChanged() {
        NSWorkspace.shared.notificationCenter.post(name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification,
                                                   object: nil)
    }
}
