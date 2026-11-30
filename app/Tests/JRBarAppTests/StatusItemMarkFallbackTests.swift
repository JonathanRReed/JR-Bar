import AppKit
import Testing
@testable import JRBarApp
import JRBarUI

/// On a crowded bar the Menu Bar utility's seat can fall below a wide
/// face (the usage meters, the agents' dots). The item then wears the
/// plain mark instead of going missing, and wears the chosen face again
/// once the seat has room. The chosen style itself never changes.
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

    @Test("the chosen face is worn exactly when it fits")
    func wearsChosenFace() {
        #expect(StatusItemController.wearsChosenFace(seat: nil, faceWidth: 43))
        #expect(StatusItemController.wearsChosenFace(seat: 43, faceWidth: 43))
        #expect(!StatusItemController.wearsChosenFace(seat: 42, faceWidth: 43))
        #expect(StatusItemController.wearsChosenFace(seat: 17, faceWidth: 17))
    }
}
