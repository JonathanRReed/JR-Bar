import AppKit
import JRBarTestSupport
import JRBarUI
import Testing
@testable import JRBarApp

@Suite("Status item divider render proof", .renderProofAppearance)
@MainActor
struct StatusItemDividerRenderProofTests {
    @Test("native overflow replaces the chevron except on the invisible icon",
          arguments: StatusIconStyle.allCases)
    func affordance(style: StatusIconStyle) {
        let first = StatusItemController.showsBoundaryChevron(
            style: style, spacer: 64, nativeOverflowOwnsReveal: true)
        #expect(first == (style == .hidden))
        #expect(StatusItemController.showsBoundaryChevron(
            style: style, spacer: 64, nativeOverflowOwnsReveal: false))
        #expect(!StatusItemController.showsBoundaryChevron(
            style: style, spacer: 0, nativeOverflowOwnsReveal: false))
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"))
    func dividerStates() throws {
        let path = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF_DIR"] ?? "/tmp/jrbar-divider"
        let directory = URL(fileURLWithPath: path, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let renderer = StatusIconRenderer()
        let rows = StatusIconStyle.allCases.map { style in
            let meters = ["A", "B", "C", "D", "E"].enumerated().map { index, label in
                StatusMeter(id: label, name: label, glyph: .text(label), fraction: Double(index + 1) / 6)
            }
            let spec = StatusIconSpec(style: style, ringFraction: 0.42, meters: meters, dot: .idle,
                                      sessions: [SessionDot(id: "one", state: .working),
                                                 SessionDot(id: "two", state: .done)])
            return (style, renderer.image(for: spec))
        }
        let size = NSSize(width: 390, height: 30 * rows.count + 16)
        let appearance = try #require(NSAppearance(named: .aqua))
        for old in [true, false] {
            let sheet = NSImage(size: size)
            sheet.lockFocus()
            appearance.performAsCurrentDrawingAppearance {
                NSColor.windowBackgroundColor.setFill()
                NSRect(origin: .zero, size: size).fill()
                for (i, row) in rows.enumerated() {
                    let (style, image) = row
                    let y = size.height - Double(i + 1) * 30
                    let spacer: CGFloat = 64
                    let mark = old || StatusItemController.showsBoundaryChevron(
                        style: style, spacer: spacer, nativeOverflowOwnsReveal: true)
                    let folded = StatusItemController.folded(image, spacer: spacer, chevron: mark,
                                                            hintTint: image.isTemplate ? nil : .labelColor)
                    let label = NSAttributedString(string: style.rawValue, attributes: [
                        .foregroundColor: NSColor.labelColor,
                        .font: NSFont.systemFont(ofSize: NSFont.smallSystemFontSize),
                    ])
                    label.draw(at: NSPoint(x: 12, y: y + 4))
                    StatusItemController.labelTitle("«").draw(at: NSPoint(x: 153, y: y + 4))
                    folded.draw(at: NSPoint(x: 174, y: y), from: .zero,
                                operation: .sourceOver, fraction: 1)
                    if style == .glyphLabel {
                        StatusItemController.labelTitle("3 active").draw(at: NSPoint(
                            x: 178 + folded.size.width, y: y + 4))
                    }
                }
            }
            sheet.unlockFocus()
            let tiff = try #require(sheet.tiffRepresentation)
            let bitmap = try #require(NSBitmapImageRep(data: tiff))
            let png = try #require(bitmap.representation(using: .png, properties: [:]))
            try png.write(to: directory.appendingPathComponent(old ? "divider-before.png" : "divider-after.png"))
        }
    }
}
