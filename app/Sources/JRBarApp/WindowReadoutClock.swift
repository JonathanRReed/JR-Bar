import Foundation
import Observation
import SwiftUI

@MainActor
@Observable
final class WindowReadoutClock {
    var now = Date()
}

/// Keep the one-second observation on the view that prints the reading.
struct ClockedReadout<Content: View>: View {
    let clock: WindowReadoutClock
    @ViewBuilder let content: (Date) -> Content

    var body: some View { content(clock.now) }
}
