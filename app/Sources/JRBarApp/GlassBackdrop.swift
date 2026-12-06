import AppKit
import JRBarUI

/// Rounds a glass window's shadow along with its glass.
///
/// A borderless, clear window takes its shadow from its content's
/// alpha, and an `NSGlassEffectView` hosted as the content view hands
/// the window server its whole rectangle: every glass panel cast a
/// square shadow whose dark outline showed past the rounded corners
/// (measured 2026-09-22 with a scratch panel — the same glass inside a
/// rounded, clipped container casts a rounded shadow, with or without
/// `invalidateShadow`). Windows host the container; the backdrop fills
/// it and follows every resize.
@MainActor
enum GlassBackdrop {
    struct DisplayOptions: Equatable {
        var reduceTransparency: Bool
        var increaseContrast: Bool

        static var current: Self {
            let workspace = NSWorkspace.shared
            return Self(reduceTransparency: workspace.accessibilityDisplayShouldReduceTransparency,
                        increaseContrast: workspace.accessibilityDisplayShouldIncreaseContrast)
        }
    }

    static func adaptive(around content: NSView, frame: NSRect, cornerRadius: CGFloat,
                         plainMaterial: NSVisualEffectView.Material? = nil,
                         displayOptions: @escaping () -> DisplayOptions = { .current }) -> NSView {
        AdaptiveGlassView(content: content, frame: frame, cornerRadius: cornerRadius,
                          plainMaterial: plainMaterial, displayOptions: displayOptions)
    }

    static func rounded(_ backdrop: NSView, cornerRadius: CGFloat) -> NSView {
        let container = NSView(frame: backdrop.frame)
        container.wantsLayer = true
        container.layer?.cornerRadius = cornerRadius
        container.layer?.cornerCurve = .continuous
        container.layer?.masksToBounds = true
        backdrop.frame = container.bounds
        backdrop.autoresizingMask = [.width, .height]
        container.addSubview(backdrop)
        return container
    }
}

/// Keeps the same hosting view and window when the system changes the plate.
@MainActor
private final class AdaptiveGlassView: NSView {
    private let content: NSView
    private let radius: CGFloat
    private let plainMaterial: NSVisualEffectView.Material?
    private let readOptions: () -> GlassBackdrop.DisplayOptions
    private var backdrop: NSView?
    private var reduceTransparency: Bool?

    init(content: NSView, frame: NSRect, cornerRadius: CGFloat,
         plainMaterial: NSVisualEffectView.Material?, displayOptions: @escaping () -> GlassBackdrop.DisplayOptions) {
        self.content = content
        radius = cornerRadius
        self.plainMaterial = plainMaterial
        readOptions = displayOptions
        super.init(frame: frame)
        wantsLayer = true
        layer?.cornerRadius = cornerRadius
        layer?.cornerCurve = .continuous
        layer?.masksToBounds = true

        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(refresh), name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification,
            object: nil
        )
        NotificationCenter.default.addObserver(
            self, selector: #selector(refresh), name: NSColor.systemColorsDidChangeNotification, object: nil
        )
        refresh()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { nil }

    isolated deinit {
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        NotificationCenter.default.removeObserver(self)
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        refresh()
    }

    @objc private func refresh() {
        let options = readOptions()
        if reduceTransparency != options.reduceTransparency {
            reduceTransparency = options.reduceTransparency
            installBackdrop(opaque: options.reduceTransparency)
        }
        effectiveAppearance.performAsCurrentDrawingAppearance {
            layer?.backgroundColor = options.reduceTransparency ? NSColor(JRBarTokens.Ink.content).cgColor : nil
            layer?.borderColor = options.increaseContrast ? NSColor.separatorColor.cgColor : nil
            layer?.borderWidth = options.increaseContrast ? 1 : 0
        }
    }

    private func installBackdrop(opaque: Bool) {
        let responder = window?.firstResponder as? NSView
        let restoreFocus = responder?.isDescendant(of: content) == true
        if let glass = backdrop as? NSGlassEffectView { glass.contentView = nil }
        content.removeFromSuperview()
        backdrop?.removeFromSuperview()

        let plate: NSView
        if opaque {
            plate = NSView(frame: bounds)
        } else if let plainMaterial {
            let effect = NSVisualEffectView(frame: bounds)
            effect.material = plainMaterial
            effect.blendingMode = .behindWindow
            effect.state = .active
            plate = effect
        } else {
            let glass = NSGlassEffectView(frame: bounds)
            glass.style = .regular
            glass.cornerRadius = radius
            plate = glass
        }
        plate.autoresizingMask = [.width, .height]
        addSubview(plate)
        backdrop = plate
        if let glass = plate as? NSGlassEffectView {
            glass.contentView = content
        } else {
            plate.addSubview(content)
        }
        content.translatesAutoresizingMaskIntoConstraints = false
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: plate.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: plate.trailingAnchor),
            content.topAnchor.constraint(equalTo: plate.topAnchor),
            content.bottomAnchor.constraint(equalTo: plate.bottomAnchor),
        ])
        if restoreFocus { window?.makeFirstResponder(responder) }
    }
}
