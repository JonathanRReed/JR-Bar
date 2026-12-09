import AppKit
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Notch card hit areas")
@MainActor
struct NotchCardHitAreaTests {
    @Test("a grown hit area lays out at the mark's own size")
    func nothingMoves() {
        let mark = Color.clear.frame(width: 20, height: 20)
        let grown = NSHostingView(rootView: mark.notchHitArea(horizontal: 2, vertical: 4))
        #expect(grown.fittingSize == NSSize(width: 20, height: 20))
        let wide = NSHostingView(rootView: Color.clear.frame(width: 12, height: 12).notchHitArea())
        #expect(wide.fittingSize == NSSize(width: 12, height: 12))
    }

}
