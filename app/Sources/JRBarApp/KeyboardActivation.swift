import SwiftUI

extension View {
    /// Give a gesture-backed control the same keyboard and VoiceOver
    /// activation as its pointer action, without changing its layout.
    func keyboardActivation(_ enabled: Bool = true, action: @escaping () -> Void) -> some View {
        modifier(KeyboardActivation(enabled: enabled, action: action))
    }
}

private struct KeyboardActivation: ViewModifier {
    let enabled: Bool
    let action: () -> Void
    @FocusState private var focused: Bool

    @ViewBuilder func body(content: Content) -> some View {
        if enabled {
            content
                .focusable(interactions: .activate)
                .focused($focused)
                .onKeyPress(keys: [.space, .return]) { _ in
                    guard focused else { return .ignored }
                    action()
                    return .handled
                }
                .accessibilityAction { action() }
                .accessibilityAddTraits(.isButton)
        } else {
            content
        }
    }
}
