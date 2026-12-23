import AppKit
import Testing
@testable import JRBarApp
import JRBarUI

/// On a crowded bar the Menu Bar utility's seat can fall below a wide
/// face. The usage meters are then drawn slimmer; every other wide face
/// gives way to the plain mark instead of going missing. The chosen face is
/// worn again once the seat has room. The chosen style itself never changes.
@MainActor
@Suite("Status item — the plain mark stands in on a narrow seat")
struct StatusItemMarkFallbackTests {
    @Test("the face follows the seat; the style and the width the hider asks for do not",
          arguments: StatusIconStyle.allCases)
    func faceFollowsTheSeat(style: StatusIconStyle) {
        let controller = StatusItemController(desktop: DesktopServices())
        controller.setIconStyle(style, mark: .init())
        let mark = StatusIconRenderer.markSize.width
        #expect(controller.minimumBoundaryGlyphLength == mark, "recovery's floor is the plain mark")
        let chosen = controller.desiredBoundaryGlyphLength
        #expect(chosen >= mark)

        controller.setBoundaryLength(155, revealed: false)
        #expect(controller.boundaryGlyphLength == chosen)

        controller.setBoundaryLength(mark + 8, revealed: false)
        let expected = chosen <= mark + 8 ? chosen : mark
        #expect(controller.boundaryGlyphLength == expected, "\(style)")
        #expect(controller.iconStyle == style)
        #expect(controller.desiredBoundaryGlyphLength == chosen, "the hider's wanted width is the chosen face's")

        controller.setBoundaryLength(155, revealed: false)
        #expect(controller.boundaryGlyphLength == chosen, "room back: the chosen face again")
    }

    @Test("the usage meters stay meters on a narrow seat; the mark never stands in for them")
    func metersStayMeters() throws {
        _ = NSApplication.shared
        let item = R10HiderTests.ButtonStatusItem()
        let controller = StatusItemController(desktop: DesktopServices(makeStatusItem: { _ in item }))
        defer { controller.tearDown() }
        controller.setIconStyle(.meters, mark: .init())
        controller.meters = StatusItemController.sampleMeters
        let mark = StatusIconRenderer.markSize.width
        #expect(controller.desiredBoundaryGlyphLength > mark)
        let label = item.button?.accessibilityLabel()
        controller.setBoundaryLength(mark, revealed: false)
        let narrow = try #require(item.button?.image)
        let renderer = StatusIconRenderer()
        let plain = renderer.image(for: StatusItemController.faceSpec(style: .mark, markCap: .neutral))
        #expect(narrow.size.width == mark)
        #expect(narrow.tiffRepresentation != plain.tiffRepresentation)
        #expect(item.button?.accessibilityLabel() == label, "VoiceOver still hears the meters")
    }

    @Test("the chosen face is worn exactly when it fits")
    func wearsChosenFace() {
        #expect(StatusItemController.wearsChosenFace(seat: nil, faceWidth: 43))
        #expect(StatusItemController.wearsChosenFace(seat: 43, faceWidth: 43))
        #expect(!StatusItemController.wearsChosenFace(seat: 42, faceWidth: 43))
        #expect(StatusItemController.wearsChosenFace(seat: 17, faceWidth: 17))
    }
}
