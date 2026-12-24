import AppKit

/// The borderless, click-through panel that carries the Screen Bar.
@MainActor
final class ScreenBarPanel: NSPanel {
    /// Just short of solid, by less than one step of an 8-bit colour. The bar's
    /// window grows over the whole notch card as the card opens, and
    /// macOS then took the card for covered and left it undrawn for a second or
    /// two, though the bar is clear there. A window that is not fully solid
    /// never counts as covering what is under it.
    static let neverCovers: CGFloat = 0.999

    init(frame: NSRect) {
        super.init(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        alphaValue = Self.neverCovers
        hasShadow = false
        ignoresMouseEvents = true
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        becomesKeyOnlyIfNeeded = true
        isExcludedFromWindowsMenu = true
        animationBehavior = .none
        isMovable = false
        // Borderless panels draw no title; setting one names the window in
        // the accessibility tree instead of leaving it "window".
        title = "JR-Bar Screen Bar"
        // Set last: `isFloatingPanel` and friends rewrite the level. Two above
        // NSStatusWindowLevel: one for the Python Screen Bar while both are
        // alive during the migration, and one so the wings stand over the
        // menu bar's covers (+1) when a hidden item's slot is the wing's —
        // a covered item is already invisible, the wing is what should show.
        level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 2)
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    /// `screen_bar_show_in_full_screen` (default on, matching how the
    /// panel is created): `.fullScreenAuxiliary` keeps the band over
    /// full-screen spaces and videos; off, it stays on ordinary ones.
    var showsInFullScreen = true {
        didSet {
            if showsInFullScreen {
                collectionBehavior.insert(.fullScreenAuxiliary)
            } else {
                collectionBehavior.remove(.fullScreenAuxiliary)
            }
        }
    }

    /// AppKit keeps ordinary windows below the menu bar; this one lives in it.
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect {
        frameRect
    }
}
