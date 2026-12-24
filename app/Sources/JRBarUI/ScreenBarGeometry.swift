import AppKit
import JRBarCore

/// Constants from `screen_bar_design.py`, the reviewed Screen Bar design.
public enum ScreenBarDesign {
    public static let bandHeight: CGFloat = 4.0
    public static let glowHeight: CGFloat = 10.0
    public static let windowWidth: CGFloat = 260.0
    public static let minBandWidth: CGFloat = 180.0
    public static let maxBandWidth: CGFloat = 420.0
    public static let edgeInset: CGFloat = 8.0
    public static let verticalInset: CGFloat = 1.0
    public static let cornerRadius: CGFloat = 3.0
    public static let outlineAlpha: CGFloat = 0.24
    public static let haloAlpha: CGFloat = 0.16
    /// Minimum lit peak as a fraction of linear display light.
    public static let minGlow: CGFloat = 0.25
}

/// Ports of the geometry helpers in `virtual_device.py`. Lives in JRBarUI
/// so the pure halves — the wing and frame arithmetic — are unit-tested
/// (`ScreenBarGeometryTests`); the `NSScreen` members are thin measurers
/// over them.
/// Which side of the notch a content wing sits on.
public enum ScreenBarWingSide: Sendable, Equatable {
    case left, right
}

/// The slot-geometry facts a content wing was claimed with, so the view
/// can lay its chips out and the interaction can hit-test them without
/// re-measuring the screen.
public struct ScreenBarWingGeometry: Equatable, Sendable {
    /// The notch gap the window is centred on — the measured slot, or the
    /// `screen_bar_gap_width` override.
    public var notchWidth: CGFloat = 0
    public var notchDepth: CGFloat = 0
    /// The physical cutout's midpoint in view coordinates.
    public var notchCenterX: CGFloat?
    public var backingScale: CGFloat = 2
    public var followsCapsule: Bool = false
    /// Physical notch width anchoring the compact menu-row caps.
    public var menuRowStemWidth: CGFloat = 0
    /// The band's own span — the width the window would have with no
    /// content claim — so a notch-less chip hugs the band even when a
    /// manual `screen_bar_wing_length` widened it.
    public var bandSpan: CGFloat = 0
    /// Each side's measured claim (`contentWingExtent`/`notchlessWingClaim`);
    /// 0 means the side has no slot or no room — nothing draws there.
    public var leftExtent: CGFloat = 0
    public var rightExtent: CGFloat = 0

    public init(notchWidth: CGFloat = 0, notchDepth: CGFloat = 0, bandSpan: CGFloat = 0,
                leftExtent: CGFloat = 0, rightExtent: CGFloat = 0,
                menuRowStemWidth: CGFloat? = nil, notchCenterX: CGFloat? = nil, backingScale: CGFloat = 2,
                followsCapsule: Bool = false) {
        self.notchWidth = notchWidth
        self.notchDepth = notchDepth
        self.notchCenterX = notchCenterX
        self.backingScale = backingScale
        self.followsCapsule = followsCapsule
        self.menuRowStemWidth = menuRowStemWidth ?? notchWidth
        self.bandSpan = bandSpan
        self.leftExtent = leftExtent
        self.rightExtent = rightExtent
    }
}

/// The band coupled to our notch island: while the island is drawn the
/// strip stops floating — it runs the island's width under it and a
/// black housing continues the island's silhouette, so the pair reads as
/// one continuous shape with the LED strip inset. All rects are in view
/// coordinates (y grows upward; the window's top is the screen's top).
public struct ScreenBarCoupling: Equatable, Sendable {
    /// The LED strip: the island's full width less the few points its
    /// end caps need to stay inside the housing's corners — at the
    /// band's usual seat under the notch.
    public var band: CGRect
    /// The black housing continuing the island's silhouette: square where
    /// its top runs up into the island's face, the notch profile's radius
    /// on its bottom corners.
    public var housing: CGRect
    /// The housing's bottom corner radius — the notch profile's own.
    public var cornerRadius: CGFloat

    public init(band: CGRect, housing: CGRect, cornerRadius: CGFloat) {
        self.band = band
        self.housing = housing
        self.cornerRadius = cornerRadius
    }

    /// This seat on its way to `other`: 0 is this one, 1 the other.
    public func blended(toward other: Self, by amount: CGFloat) -> Self {
        func mix(_ a: CGFloat, _ b: CGFloat) -> CGFloat { a + (b - a) * amount }
        func mix(_ a: CGRect, _ b: CGRect) -> CGRect {
            CGRect(x: mix(a.minX, b.minX), y: mix(a.minY, b.minY),
                   width: mix(a.width, b.width), height: mix(a.height, b.height))
        }
        return Self(band: mix(band, other.band), housing: mix(housing, other.housing),
                    cornerRadius: mix(cornerRadius, other.cornerRadius))
    }
}

/// `screen_bar_notch_profile`: which MacBook's notch the tray's bottom
/// corners copy. `NSScreen` reports the slot's *size* (the safe-area
/// inset, the auxiliary areas) but never its corner radius, so the
/// radius comes from the machine: `auto` reads `hw.model`, the named
/// rows are the override when the guess is wrong — or when the desk runs
/// something Apple's table doesn't cover — and `custom` hands the
/// `screen_bar_notch_corner` slider outright.
public enum NotchProfile: String, CaseIterable, Sendable {
    case auto
    case macbookAir13 = "macbook_air_13"
    case macbookAir15 = "macbook_air_15"
    case macbookPro14 = "macbook_pro_14"
    case macbookPro16 = "macbook_pro_16"
    case custom

    /// Anything stored, and nothing, resolves to `auto`.
    public init(setting: String?) {
        self = setting.flatMap(NotchProfile.init(rawValue:)) ?? .auto
    }

    public var title: String {
        switch self {
        case .auto: return "Automatic"
        case .macbookAir13: return "MacBook Air 13″"
        case .macbookAir15: return "MacBook Air 15″"
        case .macbookPro14: return "MacBook Pro 14″"
        case .macbookPro16: return "MacBook Pro 16″"
        case .custom: return "Custom"
        }
    }

    /// The hardware cutout's bottom corner in points — measured ~8 on
    /// every notched MacBook (the top corners are ~4; only the bottom
    /// pair meets our tray). `custom` is the one case that differs: the
    /// `screen_bar_notch_corner` slider's value, clamped to sanity.
    public func cornerRadius(manual: CGFloat? = nil) -> CGFloat {
        if self == .custom {
            return manual.map { min(16, max(0, $0)) } ?? Self.standardCornerRadius
        }
        return Self.standardCornerRadius
    }

    /// The measured notch bottom corner, shared by every notched MacBook.
    public static let standardCornerRadius: CGFloat = 8
}

public enum ScreenBarGeometry {
    public static let ledCount = 8
    /// Automatic wings hug the notch tightly (`WING_AUTO_LENGTH`).
    public static let wingAutoLength: CGFloat = 14.0
    public static let wingSafetyMargin: CGFloat = 28.0
    public static let wingMinUsable: CGFloat = 24.0
    public static let fallbackNotchDepth: CGFloat = NotchHardware.simulatedDepth

    // MARK: Content wings (`screen_bar_notch_wings`)

    /// The most a side may reach past the notch's edge for a status slot.
    /// The space right beside the notch is the last the menu bar fills, so
    /// a modest chip there is safe on all but genuinely crowded menu bars;
    /// the cap keeps a wide-open flank from becoming a banner.
    public static let wingContentMaxExtent: CGFloat = 132
    /// A slot narrower than this truncates past usefulness — it collapses
    /// rather than overdraw the menu area.
    public static let wingContentMinUsable: CGFloat = 34
    /// Margin kept next to the notch when a flank's room is measured:
    /// the island's shoulder (12) draws there when the island is ours, so
    /// a claim that tight is not honestly usable. The drawn claim itself
    /// reaches the notch edge — `wingSlotRect` anchors it there.
    public static let wingContentInnerReserve: CGFloat = 16
    /// Room left at the window's outer edge.
    public static let wingContentOuterInset: CGFloat = 6
    /// The gap between a notch-less chip and the band's end.
    public static let wingSlotGap: CGFloat = 5
    /// A notch-less screen has no flank to measure, so a slot claims a
    /// fixed reach beside the band…
    public static let notchlessWingClaim: CGFloat = 120
    /// …but only draws a capsule this wide, hugging the band's end.
    public static let notchlessSlotMaxWidth: CGFloat = 84
    public static let notchlessSlotHeight: CGFloat = 18
    public static let wingSeatHeight: CGFloat = 20
    /// Clearance reserved by the Notch toy's card and notice layouts.
    public static let wingEarDrop: CGFloat = 2
    public static let wingMenuRowExtent: CGFloat = 19

    /// The screen the Screen Bar and the notch island belong on, by the
    /// Notch card's Display pick (`displayPick`): the notched built-in
    /// (else the built-in, else the menu-bar screen), the main display
    /// with the menu bar, or the display the pointer was seated on.
    /// Never `NSScreen.main`: that is whichever display holds the key
    /// window, so opening Settings on an external would carry the band
    /// there.
    public static func preferredScreen() -> NSScreen? {
        let screens = NSScreen.screens
        // The built-in check only matters when no screen has a notch.
        let anyNotch = screens.contains { $0.safeAreaInsets.top > 0 }
        let candidates = screens.map { screen in
            let id = displayID(of: screen)
            return ScreenCandidate(id: id, notched: screen.safeAreaInsets.top > 0,
                                   builtIn: !anyNotch && CGDisplayIsBuiltin(id) != 0)
        }
        return preferredIndex(in: candidates, pick: displayPick, seat: pointerSeat).map { screens[$0] }
    }

    /// One display as the pick reads it.
    public struct ScreenCandidate: Equatable, Sendable {
        public var id: CGDirectDisplayID
        public var notched: Bool
        public var builtIn: Bool

        public init(id: CGDirectDisplayID, notched: Bool, builtIn: Bool) {
            self.id = id
            self.notched = notched
            self.builtIn = builtIn
        }
    }

    /// The pure pick over `screens` in `NSScreen.screens` order, whose
    /// first is the main display (the one with the menu bar). A seat on
    /// a display that has gone falls back to the built-in rule.
    public static func preferredIndex(in screens: [ScreenCandidate], pick: NotchDisplay,
                                      seat: CGDirectDisplayID?) -> Int? {
        guard !screens.isEmpty else { return nil }
        let builtIn = screens.firstIndex { $0.notched } ?? screens.firstIndex { $0.builtIn } ?? 0
        switch pick {
        case .builtIn: return builtIn
        case .main: return 0
        case .pointer: return seat.flatMap { id in screens.firstIndex { $0.id == id } } ?? builtIn
        }
    }

    /// The Notch card's Display pick, synced by the notch toy the way
    /// `simulatedNotch` is. Written and read on the main thread only.
    nonisolated(unsafe) public static var displayPick: NotchDisplay = .builtIn
    /// For "Where the pointer is": the display the pointer was on when
    /// the Space or the screens last changed. The island never chases the
    /// pointer between those moments. Main thread only.
    nonisolated(unsafe) public static var pointerSeat: CGDirectDisplayID?

    /// Posted when the pick or the seat moves the island's display, so
    /// the Screen Bar and the island reseat together.
    public static let preferredScreenDidChange = Notification.Name("JRBarPreferredScreenDidChange")

    /// Set the pick, and seat the pointer's display when the pick wants
    /// it; posts `preferredScreenDidChange` when the answer moved.
    @MainActor
    public static func applyDisplayPick(_ pick: NotchDisplay, pointer: NSPoint = NSEvent.mouseLocation) {
        let before = preferredScreen().map(displayID(of:))
        let seat = seatsPointer(from: displayPick, to: pick, seat: pointerSeat)
        displayPick = pick
        if seat { seatPointer(at: pointer) }
        if preferredScreen().map(displayID(of:)) != before {
            NotificationCenter.default.post(name: preferredScreenDidChange, object: nil)
        }
    }

    /// Whether applying `new` over `old` seats the pointer afresh: each
    /// time "Where the pointer is" is picked, so a seat from hours before
    /// (then Built-in, then Pointer again) is never reused, and on the
    /// first pass with no seat yet. Every other settings pass keeps it.
    public static func seatsPointer(from old: NotchDisplay, to new: NotchDisplay,
                                    seat: CGDirectDisplayID?) -> Bool {
        new == .pointer && (old != .pointer || seat == nil)
    }

    /// Re-seat "Where the pointer is" on the display under the pointer —
    /// a Space change or a screen change calls this, a pointer move never
    /// does. Posts `preferredScreenDidChange` when the island moves.
    @MainActor
    public static func reseatPointer(at point: NSPoint = NSEvent.mouseLocation) {
        guard displayPick == .pointer else { return }
        let before = preferredScreen().map(displayID(of:))
        seatPointer(at: point)
        if preferredScreen().map(displayID(of:)) != before {
            NotificationCenter.default.post(name: preferredScreenDidChange, object: nil)
        }
    }

    @MainActor
    private static func seatPointer(at point: NSPoint) {
        if let screen = NSScreen.screens.first(where: { NSMouseInRect(point, $0.frame, false) }) {
            pointerSeat = displayID(of: screen)
        }
    }

    /// The display's Core Graphics id, 0 when AppKit does not say.
    public static func displayID(of screen: NSScreen) -> CGDirectDisplayID {
        (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? 0
    }

    public static func notchDepth(of screen: NSScreen) -> CGFloat {
        let depth = screen.safeAreaInsets.top
        return depth >= 1.0 ? depth : 0.0
    }

    // MARK: Simulated notch (`notch.simulateNotch`)

    /// The "Simulate notch" toggle, synced by the notch toy whenever
    /// its settings land. Every surface that hangs off the band — the
    /// island, the HUD's fallback anchor, the card presenter — reads
    /// through `islandSlot`/`islandDepth`, so a notch-less screen gets
    /// one consistent synthetic housing instead of three guesses.
    @MainActor public static var simulatedNotch = false

    /// The synthetic housing's width — a laptop notch's measure.
    public static let simulatedNotchWidth: CGFloat = NotchHardware.simulatedWidth

    /// The island's raw slot: the real aux-area band, or — `simulated` on
    /// a screen without one — a centered synthetic housing, unsnapped.
    /// The screen path is `notchHardware(of:)`, which snaps this to the
    /// pixel grid; this stays the plain arithmetic it is tested against.
    public static func islandSlot(auxLeft: CGRect?, auxRight: CGRect?,
                                  screenFrame: CGRect, simulated: Bool)
        -> (centerX: CGFloat, width: CGFloat)? {
        if let left = auxLeft, let right = auxRight, right.minX > left.maxX {
            return ((left.maxX + right.minX) / 2, right.minX - left.maxX)
        }
        guard simulated else { return nil }
        return (screenFrame.midX, simulatedNotchWidth)
    }

    /// The depth the island hugs: the real safe-area depth, or the
    /// fallback depth a simulated housing claims.
    public static func islandDepth(real: CGFloat, simulated: Bool) -> CGFloat {
        real > 0 ? real : (simulated ? fallbackNotchDepth : 0)
    }

    /// One display's top-edge numbers as AppKit reports them — the input
    /// `NotchHardware.resolve` is a pure function of.
    public static func notchMetrics(of screen: NSScreen) -> NotchScreenMetrics {
        NotchScreenMetrics(frame: screen.frame, safeAreaTop: screen.safeAreaInsets.top,
                           auxLeft: screen.auxiliaryTopLeftArea,
                           auxRight: screen.auxiliaryTopRightArea,
                           backingScale: screen.backingScaleFactor,
                           isBuiltIn: CGDisplayIsBuiltin(displayID(of: screen)) != 0)
    }

    /// The notch of `screen`, resolved: pixel-snapped, honoring
    /// `simulatedNotch`. Every notch surface reads this one answer.
    @MainActor
    public static func notchHardware(of screen: NSScreen) -> NotchHardware {
        NotchHardware.resolve(notchMetrics(of: screen), simulated: simulatedNotch)
    }

    /// The notch's slot off the screen, honoring `simulatedNotch`.
    @MainActor
    public static func islandSlot(on screen: NSScreen) -> (centerX: CGFloat, width: CGFloat)? {
        let hardware = notchHardware(of: screen)
        return hardware.hasSlot ? (hardware.centerX, hardware.width) : nil
    }

    /// The island's depth off the screen, honoring `simulatedNotch`.
    @MainActor
    public static func islandDepth(of screen: NSScreen) -> CGFloat {
        notchHardware(of: screen).depth
    }

    /// The screen's current space reserves no menu-bar strip — a
    /// fullscreen app is frontmost there (or the menu bar is set to
    /// always hide; the legacy `space_hides_menu_bar` heuristic read
    /// the same `visibleFrame` and accepted the ambiguity). While it
    /// holds, a pointer at the top edge is reaching for a hidden bar's
    /// strip, not for us — hover-open stays down.
    public static func spaceHidesMenuBar(_ screen: NSScreen) -> Bool {
        screen.frame.maxY - screen.visibleFrame.maxY < 1
    }

    public static func hasNotch(_ screen: NSScreen) -> Bool { notchDepth(of: screen) > 0 }

    /// The narrowest gap between the two menu-bar areas that is a camera
    /// cutout. Anything smaller is a screen mid-reconfiguration, not
    /// hardware. Cutouts differ a great deal: a classic notch is about
    /// 185 points at a 14-inch MacBook Pro's default size, about 125 in its
    /// Larger Text mode and about 220 in More Space, and the Dynamic Island
    /// cutout of the 2026 OLED MacBook Pro is far narrower than any of them.
    public static let minimumCutoutWidth: CGFloat = 16
    /// The widest slot the band is centred on.
    public static let maximumSlotWidth: CGFloat = 320

    /// The camera cutout's own width as the screen reports it: the gap
    /// between its two menu-bar areas, never clamped. nil where the screen
    /// has no cutout to measure. Everything that sits against the hardware's
    /// edges (the ears, the tray in the menu row) reads this.
    public static func hardwareSlotWidth(auxLeft: CGRect?, auxRight: CGRect?) -> CGFloat? {
        guard let auxLeft, let auxRight else { return nil }
        let width = auxRight.origin.x - auxLeft.maxX
        return width.isFinite && width >= minimumCutoutWidth ? width : nil
    }

    public static func hardwareSlotWidth(of screen: NSScreen) -> CGFloat? {
        hardwareSlotWidth(auxLeft: screen.auxiliaryTopLeftArea, auxRight: screen.auxiliaryTopRightArea)
    }

    /// The measured camera rectangle before the island adds seam bleed.
    public static func physicalCutout(of screen: NSScreen) -> CGRect? {
        let frame = screen.frame
        let depth = notchDepth(of: screen)
        guard depth > 0,
              let left = screen.auxiliaryTopLeftArea.map({ NotchHardware.globalAux($0, in: frame) }),
              let right = screen.auxiliaryTopRightArea.map({ NotchHardware.globalAux($0, in: frame) }),
              let width = hardwareSlotWidth(auxLeft: left, auxRight: right) else { return nil }
        return CGRect(x: left.maxX, y: frame.maxY - depth, width: width, height: depth)
    }

    /// The width the band is centred on: the cutout's own width, but never
    /// narrower than a readable band nor wider than `maximumSlotWidth`. A
    /// small cutout gets a band wider than itself, centred under it; the
    /// band is a light, not a ruler. With no cutout it is the design width.
    public static func slotWidth(hardware: CGFloat?) -> CGFloat {
        guard let hardware else { return ScreenBarDesign.windowWidth }
        return max(ScreenBarDesign.minBandWidth, min(maximumSlotWidth, hardware))
    }

    public static func slotWidth(of screen: NSScreen) -> CGFloat {
        slotWidth(hardware: hardwareSlotWidth(of: screen))
    }

    /// How far the glow may extend past each side of the notch
    /// (`wing_width_for_screen`), from the menu-bar areas' own numbers —
    /// pure so the geometry rules are testable without a screen.
    ///
    /// `manual` is `screen_bar_wing_length`: points of wing per side. A
    /// positive value wins outright — even on a screen that reports no
    /// auxiliary areas at all; nil, or a stored 0, is Automatic: the
    /// `wingAutoLength` cap applied to the room left once each area backs
    /// off `wingSafetyMargin` from its outer edge and, when the notch gap
    /// is set wider than the hardware slot, the overhang that eats into it.
    public static func wingWidth(auxiliaryLeft leftWidth: CGFloat, auxiliaryRight rightWidth: CGFloat,
                                 hardwareSlot: CGFloat, notchWidth: CGFloat, manual wingLength: CGFloat? = nil) -> CGFloat {
        if let wingLength, wingLength > 0 { return wingLength }
        guard leftWidth > 0, rightWidth > 0 else { return 0 }
        var overhang: CGFloat = 0
        if hardwareSlot > 0, notchWidth > hardwareSlot { overhang = (notchWidth - hardwareSlot) / 2.0 }
        let room = min(leftWidth - wingSafetyMargin - overhang, rightWidth - wingSafetyMargin - overhang)
        if room < wingMinUsable { return 0 }
        return max(0, min(wingAutoLength, room))
    }

    /// How far past the notch's edge a content wing may claim on one side,
    /// measured off that side's menu-bar area — the same bookkeeping
    /// `wingWidth` does for the glow, but sized for a status chip instead
    /// of capped at `wingAutoLength`. 0 means the flank cannot honestly
    /// host a slot: the window claims nothing there and the slot's content
    /// stays in the peek instead.
    public static func contentWingExtent(auxiliaryWidth: CGFloat, hardwareSlot: CGFloat, notchWidth: CGFloat) -> CGFloat {
        guard auxiliaryWidth > 0 else { return 0 }
        var overhang: CGFloat = 0
        if hardwareSlot > 0, notchWidth > hardwareSlot { overhang = (notchWidth - hardwareSlot) / 2.0 }
        let usable = auxiliaryWidth - wingSafetyMargin - overhang
            - wingContentInnerReserve - wingContentOuterInset
        guard usable >= wingContentMinUsable else { return 0 }
        return min(usable + wingContentInnerReserve + wingContentOuterInset, wingContentMaxExtent)
    }

    /// The side's measured claim off `screen`; 0 when the screen has no
    /// such menu-bar area (the notch-less path claims `notchlessWingClaim`
    /// instead — there is no safe area to ask).
    public static func contentWingExtent(of screen: NSScreen, side: ScreenBarWingSide, notchWidth: CGFloat) -> CGFloat {
        let left = screen.auxiliaryTopLeftArea, right = screen.auxiliaryTopRightArea
        guard let left, let right else { return 0 }
        let area = side == .left ? left : right
        return contentWingExtent(auxiliaryWidth: area.width,
                                 hardwareSlot: right.origin.x - left.maxX, notchWidth: notchWidth)
    }

    /// Join the tray to a narrower body below the native menu row.
    public static func shoulderConnector(tray: CGRect, body: CGRect,
                                         trayRadius: CGFloat, bodyRadius: CGFloat) -> CGPath? {
        let depth = tray.minY - body.minY
        guard depth > 0, body.width < tray.width else { return nil }
        let topRadius = max(0, min(trayRadius, tray.height, tray.width / 2))
        let radius = max(0, min(bodyRadius, body.height / 2, body.width / 2))
        let progress = max(0, min(1, (depth - radius) / max(1, 2 * radius)))
        let blend = progress * progress * (3 - 2 * progress)
        let sideBottom = max(body.minY + radius, tray.minY - 24)
        let bottom = body.minY + (sideBottom - body.minY) * blend
        let travel = tray.minY - bottom
        guard travel > 0 else { return nil }
        let path = CGMutablePath()
        var added = false
        for side: CGFloat in [-1, 1] {
            let startX = side < 0 ? tray.minX + topRadius : tray.maxX - topRadius
            let inset = radius * (1 - blend)
            let endX = side < 0 ? body.minX + inset : body.maxX - inset
            let gap = (startX - endX) * side
            guard gap > 0 else { continue }
            let bend = min(gap / 2, travel / 2)
            path.move(to: CGPoint(x: startX, y: tray.minY))
            let first = CGPoint(x: startX - side * bend, y: tray.minY)
            let second = CGPoint(x: endX + side * bend * (1 - blend),
                                 y: bottom + travel / 2 * blend)
            path.addCurve(to: CGPoint(x: endX, y: bottom), control1: first, control2: second)
            path.addLine(to: CGPoint(x: body.midX, y: bottom))
            path.addLine(to: CGPoint(x: body.midX, y: tray.minY))
            path.closeSubpath()
            added = true
        }
        return added ? path : nil
    }

    public static let restingLipDepth: CGFloat = 3
    public static let restingBandHeight: CGFloat = 2
    /// How far in from the light's own ends the garland's string is tied: far
    /// enough that the curve there has come back down to it.
    public static let restingBandInset: CGFloat = 4

    /// The raw cutout in view coordinates, before the island adds seam bleed.
    public static func restingNotchRect(in size: CGSize, geometry: ScreenBarWingGeometry) -> CGRect {
        let center = geometry.notchCenterX ?? size.width / 2
        let width = geometry.menuRowStemWidth
        return CGRect(x: center - width / 2, y: size.height - geometry.notchDepth,
                      width: width, height: geometry.notchDepth)
    }

    /// Resolve each ear against its own menu clearance, rounding the outer
    /// edge toward the notch so it can never encroach on a native item.
    public static func restingEarRect(_ side: ScreenBarWingSide, in size: CGSize,
                                    geometry: ScreenBarWingGeometry, limit: CGFloat?,
                                    preferredWidth: CGFloat, minimumWidth: CGFloat) -> CGRect? {
        let slot = restingNotchRect(in: size, geometry: geometry)
        let scale = NotchPixelGrid.sanitized(geometry.backingScale)
        let extent = side == .left ? geometry.leftExtent : geometry.rightExtent
        let width = min(preferredWidth, extent, wingMenuRowExtent)
        guard slot.height >= wingSeatHeight, slot.minY >= 0, slot.width > 0, width > 0,
              slot.minX >= 0, slot.maxX <= size.width else { return nil }
        let inner = NotchPixelGrid.nearest(side == .left ? slot.minX : slot.maxX, scale: scale)
        let outer: CGFloat
        if side == .left {
            let bound = max(0, inner - width, limit ?? 0)
            outer = (bound * scale - 1e-4).rounded(.up) / scale
        } else {
            let bound = min(size.width, inner + width, limit ?? size.width)
            outer = (bound * scale + 1e-4).rounded(.down) / scale
        }
        let available = (outer - inner) * (side == .left ? -1 : 1)
        guard available >= minimumWidth - 1e-4, available > 0 else { return nil }
        let y = NotchPixelGrid.nearest(slot.midY - wingSeatHeight / 2, scale: scale)
        return CGRect(x: min(inner, outer), y: y, width: available, height: wingSeatHeight)
    }

    /// The tray ends in the native row. Each edge follows its own ear.
    public static func restingTrayRect(in size: CGSize, geometry: ScreenBarWingGeometry,
                                       left: CGRect?, right: CGRect?) -> CGRect {
        let notch = restingNotchRect(in: size, geometry: geometry)
        let scale = NotchPixelGrid.sanitized(geometry.backingScale)
        let leftEdge = left?.minX ?? NotchPixelGrid.nearest(notch.minX, scale: scale)
        let rightEdge = right?.maxX ?? NotchPixelGrid.nearest(notch.maxX, scale: scale)
        let floor = (notch.minY * scale - 1e-4).rounded(.up) / scale
        return CGRect(x: leftEdge, y: floor, width: rightEdge - leftEdge, height: size.height - floor)
    }

    /// Snap the panel and make room for the full hardware span even if
    /// the settings have clamped it to a narrower band width.
    public static func pixelAlignedFrame(_ proposed: CGRect, over notch: CGRect?,
                                         scale: CGFloat) -> CGRect {
        let frame = notch.map { proposed.union($0) } ?? proposed
        return NotchPixelGrid.snapOut(frame, scale: scale)
    }

    /// What the resting light sits under: the cutout, widened to the outer
    /// edge of each ear that is drawn. An ear already stops short of the
    /// menu title or status item beside it, so the light does too.
    public static func restingLightSpan(under notch: CGRect, left: CGRect?, right: CGRect?) -> CGRect {
        let minX = min(notch.minX, left?.minX ?? notch.minX)
        let maxX = max(notch.maxX, right?.maxX ?? notch.maxX)
        return CGRect(x: minX, y: notch.minY, width: maxX - minX, height: notch.height)
    }

    /// The light under the resting notch, or under the wings when they are
    /// drawn, and its black seat. The seat runs up behind the round corners
    /// (`cornerRadius`), where the light follows them (`footRibbon`).
    /// It sits on whole pixels at `scale`; nil leaves it where it is, for a
    /// foot still on the move, which rounding would make tick along.
    public static func restingBand(under notch: CGRect, scale: CGFloat?, cornerRadius: CGFloat) -> ScreenBarCoupling {
        var left = notch.minX, right = notch.maxX, floor = notch.minY
        if let scale = scale.map(NotchPixelGrid.sanitized) {
            left = (left * scale - 1e-4).rounded(.up) / scale
            right = (right * scale + 1e-4).rounded(.down) / scale
            floor = (floor * scale - 1e-4).rounded(.up) / scale
        }
        let bottom = floor - restingLipDepth
        let inset = min(restingBandInset, max(0, right - left) / 2)
        return ScreenBarCoupling(
            band: CGRect(x: left + inset, y: floor - restingBandHeight,
                         width: max(0, right - left - 2 * inset), height: restingBandHeight),
            housing: CGRect(x: left, y: bottom, width: max(0, right - left),
                            height: restingLipDepth + cornerRadius),
            cornerRadius: cornerRadius)
    }

    /// Both notch ears keep one width, capped by the tighter measured flank.
    public static func symmetricEarRects(in size: NSSize, geometry: ScreenBarWingGeometry,
                                         leftLimit: CGFloat? = nil, rightLimit: CGFloat? = nil,
                                         preferredWidth: CGFloat = wingMenuRowExtent, minimumWidth: CGFloat = 12)
        -> (left: CGRect?, right: CGRect?) {
        guard geometry.notchDepth > 0, size.height >= geometry.notchDepth + wingEarDrop,
              let left = wingSlotRect(.left, in: size, geometry: geometry),
              let right = wingSlotRect(.right, in: size, geometry: geometry) else { return (nil, nil) }
        let leftRoom = leftLimit.map { left.maxX - $0 } ?? left.width
        let rightRoom = rightLimit.map { $0 - right.minX } ?? right.width
        let measuredWidth = min(left.width, right.width)
        let clearance = min(leftRoom, rightRoom)
        let width = min(preferredWidth, measuredWidth, clearance)
        guard width >= minimumWidth else { return (nil, nil) }
        let top = size.height - (geometry.notchDepth - wingSeatHeight) / 2
        return (
            CGRect(x: left.maxX - width, y: top - wingSeatHeight, width: width, height: wingSeatHeight),
            CGRect(x: right.minX, y: top - wingSeatHeight, width: width, height: wingSeatHeight)
        )
    }

    /// The connected tray reaches at most nineteen points beyond each
    /// physical notch edge and rounds only its bottom corners.
    public static func trayPath(_ tray: CGRect, stemWidth: CGFloat,
                                notchDepth: CGFloat, radius: CGFloat) -> CGPath {
        wingSurfacePath(tray, stemWidth: stemWidth, notchDepth: notchDepth, radius: radius)
    }

    /// Clip any housing or shoulder path against the actual view's menu row.
    public static func menuSafePath(_ path: CGPath, in size: NSSize,
                                    stemWidth: CGFloat, notchDepth: CGFloat) -> CGPath {
        guard notchDepth > 0 else { return path }
        let mask = CGMutablePath()
        guard size.width > 0, size.height > 0 else { return mask }
        let floor = max(0, size.height - notchDepth)
        if floor > 0 {
            mask.addRect(CGRect(x: 0, y: 0, width: size.width, height: floor))
        }
        let width = stemWidth > 0 ? min(stemWidth + 2 * wingMenuRowExtent, size.width) : 0
        if width > 0 {
            mask.addRect(CGRect(x: (size.width - width) / 2, y: floor,
                                width: width, height: size.height - floor))
        }
        return path.intersection(mask)
    }

    private static func wingSurfacePath(_ rect: CGRect, stemWidth: CGFloat,
                                        notchDepth: CGFloat, radius: CGFloat) -> CGPath {
        let path = CGMutablePath()
        guard rect.width > 0, rect.height > 0 else { return path }
        guard notchDepth > 0 else {
            let ledgeTop = max(rect.minY, rect.maxY - 1)
            let width = max(0, min(stemWidth, rect.width))
            if width > 0 {
                path.addRect(CGRect(x: rect.midX - width / 2, y: ledgeTop,
                                    width: width, height: rect.maxY - ledgeTop))
            }
            let ledge = CGRect(x: rect.minX, y: rect.minY, width: rect.width,
                               height: ledgeTop - rect.minY)
            if ledge.height > 0 {
                let corner = max(0, min(radius, ledge.height / 2, ledge.width / 2))
                path.addRoundedRect(in: ledge, cornerWidth: corner, cornerHeight: corner)
            }
            return path
        }
        let width = stemWidth > 0 ? min(stemWidth + 2 * wingMenuRowExtent, rect.width) : 0
        guard width > 0 else { return path }
        let body = CGRect(x: rect.midX - width / 2, y: rect.minY,
                          width: width, height: rect.height)
        let corner = max(0, min(radius, body.height / 2, body.width / 2))
        guard corner > 0 else {
            path.addRect(body)
            return path
        }
        path.move(to: CGPoint(x: body.minX, y: body.maxY))
        path.addLine(to: CGPoint(x: body.maxX, y: body.maxY))
        path.addLine(to: CGPoint(x: body.maxX, y: body.minY + corner))
        path.addArc(tangent1End: CGPoint(x: body.maxX, y: body.minY),
                    tangent2End: CGPoint(x: body.maxX - corner, y: body.minY), radius: corner)
        path.addLine(to: CGPoint(x: body.minX + corner, y: body.minY))
        path.addArc(tangent1End: CGPoint(x: body.minX, y: body.minY),
                    tangent2End: CGPoint(x: body.minX, y: body.minY + corner), radius: corner)
        path.addLine(to: CGPoint(x: body.minX, y: body.maxY))
        path.closeSubpath()
        return path
    }

    /// A slot's capsule rect inside a window of `size` — view coordinates
    /// (origin bottom-left). `geometry` is the claim `windowFrame` was
    /// built with; an unclaimed side gets no rect. Notched caps need
    /// twelve points of room and never reach past nineteen points.
    /// The chip never outgrows the measured claim — a manual `screen_bar_wing_length` widening the window does
    /// not widen the wing into unmeasured room. On a notch-less screen
    /// the chips flank the band at its own height, hugging its ends.
    public static func wingSlotRect(_ side: ScreenBarWingSide, in size: NSSize,
                                    geometry: ScreenBarWingGeometry) -> CGRect? {
        let extent = side == .left ? geometry.leftExtent : geometry.rightExtent
        guard extent > 0 else { return nil }
        if geometry.notchDepth > 0 {
            guard size.height >= geometry.notchDepth + wingEarDrop else { return nil }
            let stemWidth = max(0, geometry.menuRowStemWidth)
            guard stemWidth > 0, size.width >= stemWidth else { return nil }
            let physicalSideExtent = (size.width - stemWidth) / 2
            let usable = min(wingMenuRowExtent, physicalSideExtent, extent)
            guard usable >= 12, geometry.notchDepth >= wingSeatHeight else { return nil }
            let y = size.height - (geometry.notchDepth + wingSeatHeight) / 2
            switch side {
            case .left:
                return CGRect(x: physicalSideExtent - usable, y: y,
                              width: usable, height: wingSeatHeight)
            case .right:
                return CGRect(x: size.width - physicalSideExtent, y: y,
                              width: usable, height: wingSeatHeight)
            }
        }
        let band = bandRect(in: size, preferredSpan: geometry.bandSpan > 0 ? geometry.bandSpan : nil)
        let height = notchlessSlotHeight
        let y = min(max(1, band.midY - height / 2.0), max(1, size.height - height - 1))
        switch side {
        case .left:
            let width = min(notchlessSlotMaxWidth, max(0, band.minX - wingSlotGap - wingContentOuterInset))
            guard width >= wingContentMinUsable else { return nil }
            return CGRect(x: band.minX - wingSlotGap - width, y: y, width: width, height: height)
        case .right:
            let width = min(notchlessSlotMaxWidth, max(0, size.width - band.maxX - wingSlotGap - wingContentOuterInset))
            guard width >= wingContentMinUsable else { return nil }
            return CGRect(x: band.maxX + wingSlotGap, y: y, width: width, height: height)
        }
    }

    /// The x each ear may not reach past, in screen x: the status-item
    /// limits (`earItemLimitLeft`/`Right`) merged with the frontmost
    /// app's menu titles, the one thing on the flanks the item listing
    /// never sees. On each side the edge nearest the notch wins. Menus
    /// normally end left of the notch, where a long menu bar's last
    /// titles run under the left ear; an app with more menus than fit
    /// continues them right of the notch, and the right ear meets the
    /// first spilled title at the bezel and collapses. `menuTitles` are
    /// screen rects; a title counts only on `screen`, and only its x is
    /// read — side by its centre against `notchMidX`.
    public static func earLimits(itemLeft: CGFloat?, itemRight: CGFloat?, menuTitles: [CGRect],
                                 screen: CGRect, notchMidX: CGFloat) -> (left: CGFloat?, right: CGFloat?) {
        var left = itemLeft
        var right = itemRight
        for title in menuTitles where title.width > 0 && screen.contains(CGPoint(x: title.midX, y: title.midY)) {
            if title.midX < notchMidX {
                left = max(left ?? title.maxX, title.maxX)
            } else {
                right = min(right ?? title.minX, title.minX)
            }
        }
        return (left, right)
    }

    /// `screen_bar_runtime._window_height_for_notch_depth`.
    public static func windowHeight(notchDepth: CGFloat) -> CGFloat {
        max(max(0, notchDepth) + ScreenBarDesign.bandHeight, ScreenBarDesign.bandHeight + ScreenBarDesign.glowHeight + 2.0)
    }

    // MARK: Island coupling (our notch island drawn under the band)

    /// Black the housing keeps above the strip while a grown island's face
    /// is already behind it — the lip never shows; it only guarantees the
    /// housing meets the island's own black. The island's layout owns
    /// the number: it keeps the notice line above this black.
    public static let coupledLip: CGFloat = NotchIslandLayout.housingLip
    /// Black the housing keeps under the strip: one point seats the
    /// light inside the shared silhouette. Every point here is a point
    /// of app content the wrap covers under the menu bar.
    public static let coupledChin: CGFloat = 1
    /// Slack the coupled window keeps under the housing's bottom edge so
    /// the silhouette's corner curve never clips the window's bounds.
    public static let coupledSlack: CGFloat = 1

    /// The height the coupled window needs: the strip rides the island's
    /// own bottom edge (`islandBottom` is that edge's distance from the
    /// screen's top) plus the housing's chin and a point of slack.
    public static func coupledWindowHeight(islandBottom: CGFloat) -> CGFloat {
        max(0, islandBottom) + ScreenBarDesign.bandHeight + coupledChin + coupledSlack
    }

    /// The notch width the caller's settings resolve to — the
    /// `screen_bar_gap_width` override when it is set, else the measured
    /// slot. `windowFrame` derives the same value internally; the view
    /// needs it to place the wing slots.
    public static func resolvedNotchWidth(slotWidth measuredSlot: CGFloat, gapWidth: CGFloat? = nil) -> CGFloat {
        if let gapWidth, gapWidth > 0 { return gapWidth }
        return measuredSlot
    }

    /// The panel's frame from measured values (`virtual_window_frame_for_screen`),
    /// pure for tests. `gapWidth` is `screen_bar_gap_width`: the manual
    /// width of the notch gap the band is centred on — nil or 0 measures
    /// the slot. `wingLength` is `screen_bar_wing_length`, per `wingWidth`.
    /// `contentExtent` is the content wings' per-side claim
    /// (`contentWingExtent`, or `notchlessWingClaim` where there is no
    /// safe area to measure); it widens the window without widening the
    /// band. While a capsule is followed the flanks belong to it, so the
    /// claim is ignored. `chin` is `wingEarDrop` while a wing claims
    /// room: the tray hangs that far below the bezel, growing the window
    /// so the band drops clear of it. A claimed wing seats the strip in
    /// a housing under the tray even with no island up, so the window
    /// always grows to hold the housing's chin and the halo — at a zero
    /// drop too. `coupledIsland` is our notch island's live frame while
    /// it is drawn: the window then grows to reach the island's side
    /// edges (the housing spans them) and to seat the housing under the
    /// band — toward the island, never smaller.
    public static func windowFrame(screenFrame frame: CGRect, slotWidth measuredSlot: CGFloat, notchDepth: CGFloat,
                                   auxiliaryLeft leftWidth: CGFloat, auxiliaryRight rightWidth: CGFloat, hardwareSlot: CGFloat,
                                   wrapMenuBar: Bool, gapWidth: CGFloat? = nil, wingLength: CGFloat? = nil,
                                   capsule: AlcoveCapsule? = nil, contentExtent: CGFloat = 0,
                                   chin: CGFloat = 0, coupledIsland: CGRect? = nil) -> CGRect {
        let notchWidth = resolvedNotchWidth(slotWidth: measuredSlot, gapWidth: gapWidth)
        let wing = wrapMenuBar
            ? wingWidth(auxiliaryLeft: leftWidth, auxiliaryRight: rightWidth, hardwareSlot: hardwareSlot,
                        notchWidth: notchWidth, manual: wingLength)
            : 0
        let side = capsule == nil ? max(wing, max(0, contentExtent)) : wing
        let base = AlcoveGeometry.windowFrame(screenFrame: frame, notchWidth: notchWidth, wing: side,
                                              notchDepth: notchDepth, capsule: capsule,
                                              windowHeight: { windowHeight(notchDepth: $0) + chin })
        guard let coupledIsland, coupledIsland.width > 0 else {
            guard notchDepth > 0, capsule == nil, chin > 0 || contentExtent > 0 else { return base }
            let height = max(base.height, coupledWindowHeight(islandBottom: notchDepth + chin))
            return CGRect(x: base.minX, y: base.maxY - height, width: base.width, height: height)
        }
        let width = min(frame.width, max(base.width, coupledIsland.width))
        let centerX = min(frame.maxX - width / 2.0, max(frame.minX + width / 2.0, coupledIsland.midX))
        let silhouetteBottom = max(frame.maxY - coupledIsland.minY, notchDepth + chin)
        let height = max(base.height, coupledWindowHeight(islandBottom: silhouetteBottom))
        return CGRect(x: centerX - width / 2.0, y: frame.maxY - height, width: width, height: height)
    }

    /// The panel's frame in screen coordinates, measured off `screen`.
    /// With a `capsule` the band follows Alcove instead of the notch
    /// (`AlcoveGeometry.windowFrame`); with a `coupledIsland` the window
    /// grows to the island's side edges and seats the housing.
    public static func windowFrame(for screen: NSScreen, wrapMenuBar: Bool, gapWidth: CGFloat? = nil,
                                   wingLength: CGFloat? = nil, capsule: AlcoveCapsule? = nil,
                                   contentExtent: CGFloat = 0, chin: CGFloat = 0,
                                   coupledIsland: CGRect? = nil) -> NSRect {
        let left = screen.auxiliaryTopLeftArea, right = screen.auxiliaryTopRightArea
        return windowFrame(screenFrame: screen.frame, slotWidth: slotWidth(of: screen), notchDepth: notchDepth(of: screen),
                           auxiliaryLeft: left?.width ?? 0, auxiliaryRight: right?.width ?? 0,
                           hardwareSlot: left != nil && right != nil ? right!.origin.x - left!.maxX : 0,
                           wrapMenuBar: wrapMenuBar, gapWidth: gapWidth, wingLength: wingLength, capsule: capsule,
                           contentExtent: contentExtent, chin: chin, coupledIsland: coupledIsland)
    }

    /// `screen_bar_design.rounded_band_bounds`: a centered, bounded band that
    /// never degenerates into a hairline.
    public static func roundedBandBounds(totalWidth: CGFloat, preferredWidth: CGFloat? = nil, edgeInset: CGFloat = ScreenBarDesign.edgeInset) -> (left: CGFloat, right: CGFloat) {
        let width = max(0, totalWidth)
        let inset = max(0, edgeInset)
        let available = max(0, width - 2.0 * inset)
        if available <= 0 { return (width / 2.0, width / 2.0) }
        var requested = preferredWidth.map { max(0, $0) } ?? available
        if available >= ScreenBarDesign.minBandWidth { requested = max(ScreenBarDesign.minBandWidth, requested) }
        let bandWidth = min(available, min(ScreenBarDesign.maxBandWidth, requested))
        let left = (width - bandWidth) / 2.0
        return (left, left + bandWidth)
    }

    /// The rounded status band inside a window of `size` (`_rounded_status_band`).
    /// `preferredSpan` is the width the band's own window would have had
    /// (notch plus the glow wings) — passing it keeps the band hugging the
    /// notch when the window is wider because a content wing claimed the
    /// flanks. `underBezel` is the notch's depth while the window may be
    /// taller for the ears' lobes: the band's seat is the bezel's bottom
    /// edge (its last point overlapped), not the window's floor.
    public static func bandRect(in size: NSSize, preferredSpan: CGFloat? = nil, underBezel bezelDepth: CGFloat = 0) -> NSRect {
        let (left, right) = roundedBandBounds(totalWidth: size.width,
                                              preferredWidth: preferredSpan.map { max(0, $0 - 2.0 * ScreenBarDesign.edgeInset) })
        let bandWidth = max(0, right - left)
        let bandHeight = min(ScreenBarDesign.bandHeight, max(1.0, size.height - ScreenBarDesign.verticalInset))
        let y: CGFloat
        if bezelDepth > 0 {
            y = max(0, size.height - bezelDepth - bandHeight + ScreenBarDesign.verticalInset)
        } else {
            y = min(ScreenBarDesign.verticalInset, max(0, size.height - bandHeight))
        }
        return NSRect(x: left, y: y, width: bandWidth, height: bandHeight)
    }

    /// The coupled band and its housing inside a window of `size`, given
    /// the island's `island` rect in the same view coordinates. The strip
    /// runs across UNDER the island — seated at the island's own
    /// bottom edge, so it is the resting bezel's underlight and the grown
    /// card's footlight alike, never a bar clipped across the island's
    /// face — and spans the island's width, its end caps tucked just
    /// inside the corners. The housing is the strip's black seat: its top runs up
    /// behind the island's bottom corner (`cornerRadius`), or just
    /// `coupledLip` above the strip when a grown island's face is already
    /// there, and its bottom edge — `coupledChin` under the strip —
    /// carries the profile's radius, so island and band read as one
    /// continuous black shape with the LED strip inset. The strip's ends
    /// stop where that corner arc would cut them (`stripEndInset`).
    public static func coupledBand(in size: NSSize, island: CGRect,
                                   cornerRadius: CGFloat) -> ScreenBarCoupling {
        let radius = max(0, cornerRadius)
        let islandBottom = size.height - island.minY
        let stripTop = max(0, islandBottom)
        let stripBottom = stripTop + ScreenBarDesign.bandHeight
        let housingTop = max(0, min(islandBottom - radius, stripTop - coupledLip))
        let housingBottom = stripBottom + coupledChin
        let inset = min(stripEndInset(cornerRadius: radius), max(0, island.width) / 2)
        return ScreenBarCoupling(
            band: CGRect(x: island.minX + inset, y: size.height - stripBottom,
                         width: max(0, island.width - 2 * inset), height: stripBottom - stripTop),
            housing: CGRect(x: island.minX, y: size.height - housingBottom,
                            width: max(0, island.width), height: housingBottom - housingTop),
            cornerRadius: radius)
    }

    /// The last points of a fold, over which the light under the island
    /// moves into its resting seat. The resting light is thinner and sits higher,
    /// so it and the garland under it used to jump as the card landed.
    public static let settleDepth: CGFloat = 16

    /// How far the light has moved into its resting seat while the island
    /// still hangs `depth` below the notch: 1 at rest, 0 from `settleDepth`.
    public static func restingBlend(depth: CGFloat) -> CGFloat {
        let t = min(1, max(0, depth / settleDepth))
        return 1 - t * t * (3 - 2 * t)
    }

    /// The light along the island's foot: `height` thick under the straight
    /// edge, following the corners (`radius`) and thinning to nothing up each
    /// side. `foot` is the island's bottom edge: its span, and its y in `minY`.
    public static func footRibbon(foot: CGRect, height: CGFloat, radius: CGFloat) -> CGPath {
        let r = max(0, min(radius, foot.width / 2))
        let left = foot.minX, right = foot.maxX, top = foot.minY, bottom = foot.minY - height
        let path = CGMutablePath()
        path.move(to: CGPoint(x: left, y: top + r))
        path.addArc(center: CGPoint(x: left + r, y: top + r), radius: r, startAngle: .pi, endAngle: -.pi / 2, clockwise: false)
        path.addArc(center: CGPoint(x: right - r, y: top + r), radius: r, startAngle: -.pi / 2, endAngle: 0, clockwise: false)
        path.addArc(center: CGPoint(x: right - r, y: bottom + r), radius: r, startAngle: 0, endAngle: -.pi / 2, clockwise: true)
        path.addArc(center: CGPoint(x: left + r, y: bottom + r), radius: r, startAngle: -.pi / 2, endAngle: .pi, clockwise: true)
        path.closeSubpath()
        return path
    }

    /// How far each end of the coupled strip sits in from the housing's
    /// side so its rounded end cap stays on black: the least inset that
    /// keeps the cap inside the housing's bottom corner arc of `radius`.
    /// A strip run edge to edge poked past the arc — about a point past
    /// the resting 8 pt corner, ~19 pt past a grown card's 28 — and lit
    /// bare content beside the notch. Clamping the corner to the lip
    /// instead would square the grown card's foot into a slab and cap
    /// the Notch profile corner at 5 pt; seating the strip keeps every
    /// radius and follows the morph continuously (2.7 pt at rest).
    /// The radius of the lit strip's rounded end caps, as the band and
    /// outline layers draw them on `band`: the design's corner, never more
    /// than half the strip's height or width.
    public static func bandCapRadius(_ band: CGRect) -> CGFloat {
        min(ScreenBarDesign.cornerRadius, band.height / 2.0, band.width / 2.0)
    }

    public static func stripEndInset(cornerRadius radius: CGFloat) -> CGFloat {
        // The band layer's corner radius, as Core Animation draws it on
        // a strip this thin: half its height.
        let cap = min(ScreenBarDesign.cornerRadius, ScreenBarDesign.bandHeight / 2)
        // The cap's centre, measured up from the housing's bottom edge.
        let capCentre = coupledChin + cap
        guard radius > capCentre else { return 0 }
        let reach = radius - cap
        let rise = radius - capCentre
        return reach - sqrt(reach * reach - rise * rise)
    }
}
