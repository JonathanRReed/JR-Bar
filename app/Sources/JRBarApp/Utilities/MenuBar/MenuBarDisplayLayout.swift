import AppKit

struct MenuBarDisplayLayout: Equatable {
    struct Display: Equatable {
        let frame: CGRect
        let scale: CGFloat
        let notchRight: CGFloat?
    }

    let main: CGDirectDisplayID
    let displays: [CGDirectDisplayID: Display]

    /// AppKit also posts the screen-parameters notice for changes that
    /// leave the displays in place. The divider uses the display IDs,
    /// arrangement, scale and notch. The Dock and menu bar can change
    /// the visible frame without changing any of those.
    @MainActor
    static func current() -> Self {
        var displays: [CGDirectDisplayID: Display] = [:]
        for screen in NSScreen.screens {
            guard let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")]
                as? NSNumber else { continue }
            displays[number.uint32Value] = Display(
                frame: screen.frame, scale: screen.backingScaleFactor,
                notchRight: screen.auxiliaryTopRightArea?.minX)
        }
        return Self(main: CGMainDisplayID(), displays: displays)
    }
}
