import JRBarLEDS
import QuartzCore

/// What the Screen Bar is showing, for things that keep time with it.
enum ScreenBarLight: Equatable {
    /// One frame: a steady light, Reduce Motion's still, or a tick of the
    /// frame clock.
    case frame([RGB])
    /// A whole programme on Core Animation, and when it began.
    case playing(LEDSKeyframePlan, anchor: CFTimeInterval)

    static let dark = ScreenBarLight.frame([])
}

@MainActor
protocol ScreenBarLightFollower: AnyObject {
    func screenBarLightChanged(_ light: ScreenBarLight)
    /// The lit strip moved or changed width. No window notification says so
    /// when an ear grows inside a window that keeps its frame.
    func screenBarBandMoved()
}

/// The Screen Bar's word to whatever decorates it. It costs nothing while
/// nobody follows.
@MainActor
final class ScreenBarLightFeed {
    static let shared = ScreenBarLightFeed()

    private(set) var light = ScreenBarLight.dark
    private struct Follower { weak var object: (any ScreenBarLightFollower)? }
    private var followers: [Follower] = []

    func follow(_ follower: any ScreenBarLightFollower) {
        followers.removeAll { $0.object == nil || $0.object === follower }
        followers.append(Follower(object: follower))
        follower.screenBarLightChanged(light)
    }

    func leave(_ follower: any ScreenBarLightFollower) {
        followers.removeAll { $0.object == nil || $0.object === follower }
    }

    func publish(_ light: ScreenBarLight) {
        guard light != self.light else { return }
        self.light = light
        for follower in followers { follower.object?.screenBarLightChanged(light) }
    }

    func bandMoved() {
        for follower in followers { follower.object?.screenBarBandMoved() }
    }
}
