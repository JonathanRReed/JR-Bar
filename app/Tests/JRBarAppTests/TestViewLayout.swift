import SwiftUI
@testable import JRBarApp

/// Run SwiftUI layout and resolve preferences without opening or rasterizing a window.
@MainActor
func testViewLayout<Content: View>(_ view: Content, width: CGFloat, height: CGFloat? = nil) -> CGSize {
    let renderer = ImageRenderer(content: view.environment(\.renderSnapshot, true))
    renderer.proposedSize = ProposedViewSize(width: width, height: height)
    var size = CGSize.zero
    renderer.render { measured, _ in size = measured }
    return size
}
