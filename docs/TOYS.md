# Toys

Toys are the things in JR-Bar that are fun first. They don't track agents
and they don't manage usage. They live in one Settings page ("Toys") so the
rest of the app stays serious, and each one can be turned off without
touching anything else.

This document is the contract every toy is built against. It is written
before the code; the code follows it.

## Where toys live

- Settings sidebar page `.toys`, title "Toys", symbol `party.popper.fill`,
  tint a warm magenta (`Color(red: 0.93, green: 0.30, blue: 0.62)`), placed
  right after Lighting and before Notifications & Focus.
- Page header: the shared `SettingsPageHeader` (the page's `party.popper.fill`
  tile at 44pt, the title, and a one-line intro in Jonathan's voice). No
  paragraphs of preamble.
- Below the header, one `ToyCard` per toy, in this order: Fold, Aquarium,
  Notch Buddy, Confetti. (Notch is a utility — it lives on the Utilities
  page. The external-app rows and "Add an app…" were removed entirely —
  the `externalApps` key in an old state file decodes as an ignored
  unknown key.)

## Persistence

App-side toys persist in `AppState` (`~/.local/state/jrbar/app-state.json`),
never `UserDefaults` (cfprefsd refuses writes on the owner's Mac; see
`AppState.swift`). `AppState` gains one field:

```swift
public var toys: ToysState   // default ToysState()
```

`ToysState` is `Codable, Equatable, Sendable` with tolerant decoding
(missing/mistyped keys fall back to defaults, unknown keys ignored), in
`app/Sources/JRBarCore/ToysState.swift`:

```swift
public struct ToysState {
    public var fold: FoldSettings
    public var aquarium: AquariumSettings
    public var notchBuddy: NotchBuddySettings
    public var confetti: ConfettiSettings
    public var notch: NotchSettings       // also decodes the legacy `alcove` key
    public var hushDuringQuiet: Bool = true   // "Quiet the toys during Focus, quiet hours and calls"
}
public struct FoldSettings { enabled: Bool = false; anchor: FoldAnchor = .movement;
                             activationAngle: Double = 65;
                             perspective: Double = 0.6; blur: Double = 0.6; shade: Double = 0.67;
                             jitterTolerance: Double = 1.5; provider: FoldProvider = .jrbar;
                             frost: Double = 0; holdStrength: Double = 1;
                             dwellTimeout: Double = 0; restoreSound: Bool = false;
                             look: FoldLook = .duo; fadeLength: Double = 0.55 /* 0.2…1 */;
                             wallpaperFallback: Bool = true; hingeVoice: HingeVoice = .off }
// (the decoder keeps every slider-backed field inside its slider: activation angle
//  60…160, perspective / blur / shade / frost / hold strength 0…1, jitter 0…5,
//  release when parked 0…10 s, goes dark over 0.2…1; a value that is not a
//  finite number falls back to its default)
// (`holdPicture` is read once to seed `holdStrength`: on → 1, off → 0; a
//  file with no `look` moves to Duo and anchor `.movement`, keeping its
//  blur, shade and activation angle)
// (the Tilt/Dusk/Fog style picker is retired — `style` is decoded only to
//  recognize old default sets for migration; nothing reads it)
public enum FoldProvider: String { case jrbar, bendy, lidPlane }  // who renders the fold
public enum FoldAnchor: String { case angle, movement }  // fixed angle, or wherever the lid rests
public enum FoldLook: String { case duo, room }  // the iPhone Duo's held picture, or the portal room
public enum HingeVoice: String { case off, creak, rustle }  // the lid's speed plays a creak or a paper rustle
public enum DayNightMode: String { case realTime, cycle, sun, appearance, alwaysDay, alwaysNight }
// the clock / the four-minute breathe / sunrise and sunset for the zone's city /
// macOS Dark mode / always the bright tank / always the night tank
public struct AquariumSettings { enabled: Bool = false; showLabels: Bool = true; density: Double = 1.0;
                                 speciesOverrides: [String: String] = [:]  /* provider id → species */;
                                 dayNight: DayNightMode = .realTime;
                                 /* and the card's own settings: swimPace (calm, natural, lively), swimSpeed 0.5…1.6,
                                    fishScale 0.6…1.6, labelStyle (always, hover, never), sound = false,
                                    maxFish (0 = all, 6, 10, 16, 24), keepResidents = true, bubbles 0…2,
                                    scenery (full, light, bare), visitors = true, idleFillMinutes,
                                    ambientDisplay, saverClock = true */ }
public struct NotchBuddySettings { enabled: Bool = false; character: String = "dot";
                                   presentation: String = "character" /* or "mini" */;
                                   buddyName: String = ""; care: BuddyCare;
                                   freePosition: BuddySpot?; tucked: Bool = false;
                                   showCaption: Bool = true; scale: Double = 1.0 /* 1…3, floating only */;
                                   wearsStripColor: Bool = true; walkabout: Bool = true;
                                   wearing: String? /* a ShopItem raw value */;
                                   walkEvery: Double = 12 /* minutes between walks, 3…40 */ }
public struct BuddySpot { x: Double; y: Double }                    // parked screen point
public enum BuddyCharacter: String { case dot, cat, ghost, robot, owl, slime,
                                     axolotl, crab, mushroom, ufo }
public struct BuddyCare { lastInteractionAt: Double; lastTreatAt: Double; lastCrumbAt: Double;
                          /* epoch seconds; 0 = never */
                          petCount: Int; treatsGiven: Int; crumbsEaten: Int;
                          firstMetAt: Double; firstMetIsFloor: Bool;
                          crumbsByProvider: [String: Int]; longestAskSeconds: Double }
public struct ConfettiSettings { enabled: Bool = false; landing: ConfettiLanding = .rest;
                                 density: Double = 1.0 /* Amount, 0.5…2 */;
                                 duration: Double = 1.0 /* Hang time, 0.7…1.5 */;
                                 palette: ConfettiPalette = .provider; shapes: ConfettiShapes = .mixed;
                                 triggers: ConfettiTriggers; firedKeys: [String] /* dedup ring, 64 deep */;
                                 settledResets: [String: Double] /* reset settlement times, 24 hours, at most 4096 */;
                                 whenHeld: ConfettiHeldBurst = .later; sound: Bool = false;
                                 origin: ConfettiOrigin = .notch; intensity: ConfettiIntensity = .standard;
                                 seasonal: Bool = false; screens: ConfettiScreens = .all;
                                 momentStyles: Bool = false }
public struct ConfettiTriggers { sessionCompleted: Bool = false; quotaReset: Bool = true;
                                 perProviderReset: Set<String> /* provider ids, lowercase */;
                                 codexBankedReset: Bool = false; allClear: Bool = false;
                                 milestones: Bool = false /* an Aquarium achievement or tank level, or the daemon's odometer */ }
public enum ConfettiHeldBurst: String { case later, drop }     // replay it smaller when the room clears, or let it go
public enum ConfettiLanding: String { case rest, fall, fade }   // lie on window tops & the Dock / shower off the bottom / dissolve mid-air
public enum ConfettiPalette: String { case provider, toys, party, gold, pastel, mono, everyone }  // "rainbow" decodes as party
public enum ConfettiShapes: String { case mixed, streamers, flecks, glyphs, stars }
public enum ConfettiOrigin: String { case notch, icon, corners, rain }
public enum ConfettiIntensity: String { case subtle, standard, big }
public enum ConfettiScreens: String { case all, main }
public struct NotchSettings { enabled: Bool = false; provider: NotchProvider = .jrbar;
                              islandEnabled: Bool = true; showUsage: Bool = true;
                              expandOnHover: Bool = true; capsuleNotifications: Bool = true;
                              mediaEnabled: Bool = true; capsuleKinds: AlcoveCapsuleKinds;
                              pullGestures: Bool = true; hapticTick: Bool = true;
                              mediaHUD: Bool = true; alerts: Bool = true;
                              soundEffects: Bool = true; simulateNotch: Bool = false;
                              mirror: Bool = false; audioVisualizer: Bool = false;
                              replaceSystemHUD: Bool = false; shelfShakeToSummon: Bool = true;
                              /* and the rest of the notch's own settings: hudDuration 1…6 s (2), calendar,
                                 reminders, lyrics (opt-in), holdNewsWhileQuiet, meetingAlerts, timerLights,
                                 hoverOpenDelay 0…1 s (0.12), notchDisplay (builtIn, main, pointer), and the
                                 shelf's own switches (shelfEnabled, shelfDragOut, shelfRemoveAfterDragOut,
                                 shelfNewestFirst, shelfShakeSensitivity, shelfShakeExcludedBundleIDs,
                                 shelfYieldToRivals) */ }
public struct AlcoveCapsuleKinds { ask: Bool = true; completed: Bool = true;
                                   failed: Bool = true; quotaReset: Bool = true;
                                   charging: Bool = true }
public enum NotchProvider: String { case jrbar, alcove, boringNotch }   // who owns the notch
```

## The `Toy` shape

Every toy card renders from one small protocol so the page never special-
cases a toy:

```swift
@MainActor protocol Toy: AnyObject, Observable {
    var id: String { get }                 // "fold", "aquarium", …
    var name: String { get }
    var switchLabel: String { get }        // the switch's outcome when it differs from `name`
    var blurb: String { get }              // one line, Jonathan's voice
    var symbol: String { get }             // SF Symbol
    var isOn: Bool { get set }
    var status: ToyStatus { get }          // what the chip says
    @ViewBuilder var controls: AnyView { get }   // the card's disclosure body
    func cost(at now: TimeInterval) -> String?   // "Drawing 30 fps · none when covered"; nil hides the line
    var searchRows: [ToySearchRow] { get }       // the titled rows Settings search can land on
}
enum ToyStatus: Equatable { case off, on, paused(String), needsPermission(String), external(String),
                            unavailable(String), limited(String), note(String) }
```

`ToyCard` shows: symbol tile (each toy has its own hue: Fold orange,
Aquarium cyan, Notch Buddy green, Confetti red), name, blurb, status chip,
toggle, and a disclosure with `controls`. Status copy is a fact, never a
promise ("Needs Screen Recording", "lid closed" under Paused, "Bendy is
rendering it", "No lid-angle sensor on this Mac").

`ToysStore` (`@Observable`, app target) owns the toy objects, reads/writes
`AppState.toys` (saves are debounced by 300 ms), and is created once in `AppDelegate` next to
`SettingsStore`. `SettingsStore` gets `weak var toys: ToysStore?` so the
page can reach it.

## Power and heat

Decorative motion eases off when the Mac asks for restraint. Under Low Power
Mode or a serious thermal state the tank (its plants, light and live pass),
the island's breathing, the playing bars and the buddy's walk run at half
their frame rate, and at a critical thermal state the passes that only
decorate stand still while the fish and the buddy keep moving at half rate.
They go back to full rate on their own when the Mac recovers, and at normal
power nothing changes. Nothing functional is affected: alerts, counts,
readings and the Fold's screen warp never read the power state, and Reduce
Motion keeps its own slow heartbeat. The rule is one small policy,
`PowerPolicy` in `JRBarUI`, fed by the system's Low Power Mode and thermal
notifications, with no timer of its own.

On battery the tank's ornaments rest. The policy also carries whether the
Mac runs on its battery, from the system's power-source change
notification (`IOPSNotificationCreateRunLoopSource`), and only the
ornaments that choose to rest read it: the tank's plants, light, bubbles,
plankton and glows hold their place, and the live wallpaper and the
screensaver show their still frame. The fish, pets and visitors keep
swimming, so the game still reads. The chip says "Resting on battery", and
the card's **Rest on battery** switch (on by default) keeps them going
instead. Plugging in starts them again. The battery does not change the
budget, so the notch, the buddy and the bars run as they do on mains.

## Fold (native)

Closing the lid folds the desktop. Two looks, picked on the card:

- **Duo** (the default) is the iPhone Duo's fold: the picture stays put in
  space while the glass swings through it. A seated eye sees the desktop
  neither move nor shrink; only the glass silhouette drops, the picture
  goes soft and dark toward the top of the glass while the hinge row stays
  at full brightness, and the hinge band stays lit until the eye loses the
  glass edge-on. No sheen, no seam, a pure black void.
- **Room** is the earlier portal: windows float as cards in a lit space,
  the wallpaper recedes behind them, and the whole thing blurs, fogs and
  dissolves toward the hinge, with Frost and the seam light.

Both fold from wherever the lid rests by default (the Duo reacts from the
first degree), or from a set angle. Clean-room; no Lid Plane (GPL-3) or
Bendy code. Apple has published no numbers for the Duo's transition, so
the Duo's are estimates. The darkening and the classic blur come from
chuspeeism/iphone-duo (MIT), an independent animation study that guessed
them against the community's 3D model of the device, not anything Apple
released. The blur's shape since 0.10.1 follows a third-party replay of
the shaders on Apple's iPhone Duo product page (bravohenry's motion study)
and a frame-by-frame review of real footage (jal-co/iphone-duo). Credits
and commits are in [PRIOR-ART.md](PRIOR-ART.md).

- **Sensor** `LidAngleSensor` (`JRBarApp/Toys/Fold/LidAngleSensor.swift`):
  IOKit HID, match usage page `0x20` (Sensor), usage `0x8A` (Orientation),
  vendor `0x05AC`, product `0x8104`. Read feature report ID 1; bytes 1–2
  little-endian UInt16 are degrees. Every HID touch runs on a serial
  queue (`SensorPump`) — a feature report is a kernel call and a hung
  one must never stall the main runloop. Measured at 240 Hz, the report
  is a 10 Hz sensor: it changes value only every ~100 ms (integer
  degrees — 9–13° per update on a moderate close, dead steady at rest),
  and each read costs ~0.5 ms. The poll runs at 10 Hz — the sensor's own
  cadence — while the lid moves above the arming band
  (`activation + 12°`, with a set angle), and 120 Hz inside it, where a
  dense poll timestamps each sensor edge to ±8 ms. Wherever the lid
  rests has no band: it steps up to 120 Hz while the capture is armed, in
  both looks. A lid that has been still for a second is read 7 times a
  second, or twice when it has far to travel, so a fast close still arms
  in time; Low Power Mode or a hot Mac makes that twice a second for any
  still lid. A shut lid (≤ 5° or clamshell) is read twice a second. A
  screen no fold can show on (asleep, locked, mirrored, gone, or another
  user's) is read every two seconds, because a notification ends that
  pause and the lid is read at once when it does. All but the 120 Hz rate
  run at utility QoS. A reopen steps back up when the
  reconcile that lifts the pause restores the band, as the 0.5 s resume
  quiet starts, so the band is back before the fold can draw. The same queue re-reads
  `AppleClamshellState` once a second and rides it out on each
  `Sample{angle, at, clamshell}` so no per-frame path ever touches IOKit.
  Missing device → `status = .unavailable("No lid-angle sensor on this Mac")`
  and the Simulate slider still works. A Mac without the sensor stops
  polling for it: after 50 failed reads in a row (about 5 s at 10 Hz)
  the pump rests and looks for the device again once a minute
  (`SensorProbePolicy`). A raised fold lets go of its last reading after
  3 s without a sample (`FoldSensorSilence`), and a reading outside
  0–180° is thrown away as corrupt.
- **Motion** `FoldMotion` (`FoldMotion.swift`): one path from the sensor
  to the angle that is drawn, replacing the jitter filter, the edge
  interpolator, the slew tracker and the delta chase that used to be
  stacked (about 150 ms of added lag between them, and a slow close that
  stalled and lurched: the filter dropped the first edges, then released a
  2° jump the interpolator played in 100 ms). The sensor is a 10 Hz
  sample-and-hold of whole degrees, so each change of the reading is read
  as a timed measurement: a one-degree step means the true angle just
  crossed the half-degree between the two readings.
  - `FoldLidTracker` keeps a speed estimate from those edges and carries
    the angle forward on it until the next reading is due (a sensor period
    at speed; up to 1.3° of travel when slow). Its gain follows the size of
    the surprise, as the one-euro filter's cutoff follows speed: small
    residuals are trusted lightly (0.3 position, 0.1 speed), a real change
    of pace fully (0.9, 0.9), and the carry is trimmed to a fifth after a
    surprise so a lid that is slowing into a stop is not carried past it.
    The first edges after a rest trust the readings more and fade to the
    calm gains. A first step of 3° or more is a fast start and begins
    moving at once; a one-degree first step guesses nothing and waits for
    the second edge. A plain one-euro filter (1 Hz min cutoff, β 0.05) into
    the spring was simulated first and could not meet the bar: 22–97 %
    speed ripple at 5–90°/s with 100–180 ms of lag.
  - `FoldAngleSpring` is one critically damped spring (ω 25 rad/s) on that
    target, solved exactly in the target's own moving frame: a steady close
    is followed with no lag, a stop settles without overshoot, any frame
    time is stable, and a `maxDt` clamp makes a slept display a stall, never
    a teleport. The visible speed is capped at 240°/s.
  - The rest guard lives in `FoldMotion.feed`: after 0.6 s inside one
    spot's window the lid counts as parked, and readings inside the range it
    flickered over (plus the Jitter setting's slack beyond one degree) are
    held at the door. The first reading outside the range ends the rest
    and nothing is dropped from there on, so a slow close streams every
    edge (a crawl under ~3°/s steps by a degree at a time: the second
    reading outside the parked range is the one that moves it). A
    Jitter of 0 holds nothing.
  - Measured on recorded-style traces replayed through it (`FoldMotionTests`,
    120 Hz ticks, steady stretch of a close): 5°/s ripples 2 % peak to
    peak with no plateau and trails 60 ms (0.3°); 10°/s trails 110 ms
    (about a degree), the slowest case; 20°/s ripples 10 % and is 8 ms
    ahead; 40°/s ripples 5 % and trails 15 ms; a 90°/s slam ripples under
    1 % and trails 8 ms. The cost is at the ends: a slam that stops dead
    carries up to ~5° past the stop before the next reading says so (a
    hand's own deceleration stays under 3°), and the first 0.8 s of a fast
    close trails by up to 6°, the sensor's first edges not yet saying how
    fast.
  - `FoldGateEase` is the one other stage. The displayed delta is the lid's
    exactly while the fold deepens or the lid opens (a falling target no
    faster than 5 rad/s is followed exactly, so a real reopen retraces the
    close and the same angle always draws the same image); only a gate
    that snaps shut under a fold in flight — the anchor re-seated, the
    dwell pause handing the desktop back — makes the target leap, and that
    eases out over a quarter second (smoothstep). `FoldEntryFade` is the
    last: see Gesture.
  - The simulate slider and Try it go straight to the spring
    (`feedDirect`), being smooth already.
- **Gesture** `FoldMath.deltaRadians`: the fold is the real lid travel —
  `(activationAngle − angle)` in radians, clamped at 1.25 rad (~72°),
  the arc the projection is stable over. It is not a normalized
  gesture: the held plane counter-rotates by exactly what the hinge
  moved, which is what makes the desktop appear to stay put. At 0 the
  shader is the identity — activating is invisible. The activation gate
  reads the raw angle so an extrapolated lead can never open the overlay
  early, and a jitter-suppressed sample can never hold it open.
  `FoldAnchor` picks what the travel measures from: `angle` is the
  fixed `activationAngle`; `movement` is `MoveAnchor` — wherever the
  lid has rested ≥ 400 ms while flat becomes the reference, so the fold
  starts from wherever it was parked (delta is positive only; opening
  back through the anchor is 0). Parked mid-fold never re-seats — that
  would collapse a held fold — but the dwell pause re-seats it at the
  parked angle when it hands the desktop back, and so does a reopen that
  stops short of the old rest: back up more than 3° (more at a high Jitter
  setting: twice the tolerance) from the lowest
  point of the close and still for 1 s, that spot is the new anchor and
  the fold unwinds from the reference it was drawing (a lid that rested
  at 110°, dipped to 80° and came back to 104° used to keep a 6° fold,
  and the capture, until it opened past 107°). Movement mode arms the
  streams on the first move off the anchor and holds the delta at 0
  until the first complete frame — the warm-up keeps the room from
  opening black. Both looks arm the capture on the first move down that cannot be
  flicker: a parked lid's one-degree flicker is absorbed into the anchor
  and never arms, the second whole degree of a close does (about 2° of
  travel, where it used to take about 5°; a wider Jitter setting waits
  for as much more), a fast close arms on its first reading, and tilting
  the screen back arms nothing: neither look folds on the way up. The
  capture's first frame still lands a quarter second later. When it
  lands with the lid already well down, the delta is the lid's real
  delta, never a timed catch-up from 0: the overlay's opacity fades in
  over the lid's next 8° of travel, or a fifth of a second for a lid
  parked right there, whichever finishes first (`FoldEntryFade`; a fold
  under 2° in needs none, the opacity's own two-degree ramp covers it).
  The Duo's travel is not clamped: its geometry goes to black on its own.
- **Capture** `FoldCapture`: the Duo runs ONE stream (`dual: false`), the
  whole desktop minus JR-Bar, except JR-Bar's own menu-bar windows (the
  Screen Bar, kept through `exceptingWindows`) so the
  whole bar folds together; no far stream and no window-list poll. It
  films the display's real backing pixels (`contentRect ×
  pointPixelScale`, `captureResolution = .best`): 3024×1964 on a 14-inch
  Retina panel, the overlay's own drawable size, so the first degrees of
  a fold are the desktop pixel for pixel (`FoldCapture.streamSize`; until
  0.10.1 it filmed the display in points, a 1512×982 picture on that
  panel). Every stream films in the panel's colour space, Display P3 on
  a wide-gamut panel and sRGB otherwise (`FoldColour`); the overlay's
  layer and the wallpaper stand-in use the same one, so nothing shifts
  when the overlay comes in. The full-size picture costs memory only
  while a fold is armed: about 32 MB of pyramid plus the stream's
  buffers, released when the fold parks. The
  Room runs TWO ScreenCaptureKit streams on the
  built-in display (`CGDisplayIsBuiltin`), 60 fps, BGRA, no audio,
  no cursor, complete frames only, in points capped at 2560 px: a near stream
  (`excludingApplications` JR-Bar itself) for the window cards, and a
  wallpaper-only stream (the display with every application excluded,
  on the same 60 fps configuration) for the
  portal's far wall. Between them a `CGWindowList` poll (4 Hz, only
  while the Room's two streams are alive) gives each window card its on-screen rect; cards
  crop their pixels out of the near frame and sort by front-to-back
  window order (`PortalDepth`). `FoldArming` owns the lifecycle: armed
  inside `activation + 12°` (`FoldArming.margin`) — or, in movement
  mode, from the first deviation off the `MoveAnchor` — and a 2 s linger
  once the lid rises above that band, so lingering at the edge doesn't
  flap the purple indicator — outside the
  band everything is stopped and nothing is captured. (The 1°
  `hysteresis` belongs to the fold gate that lets the overlay draw, not
  to the capture.) A capture that lands no frame in 5 s is recycled, and
  failed starts back off 1, 2, 4, 8, 16 then 30 s (`FoldCaptureRetry`).
  **Still capture (hidden, off):** `defaults write com.jonathanreed.jrbar jrbar.foldStillCapture -bool YES`
  makes the Duo take one `SCScreenshotManager` still when the fold arms
  instead of a 60 fps stream, so the renderer uploads and builds the blur
  pyramid once instead of on every captured frame (`FoldCaptureMode`). The
  fold then folds a held picture, so live video behind it stops. It is off
  because whether a one-shot still lights the purple Screen Recording
  indicator on macOS 27, how long the still takes to land, and whether its
  buffer is the kind the renderer can wrap have not been checked on
  hardware. The Room ignores it.
  The permission check is cached for 30 s. Both SCStreams
  are stopped and released when the machine idles. Permission via
  `CGPreflightScreenCaptureAccess()`; request with
  `CGRequestScreenCaptureAccess()`; deep link
  `x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture`.
  Denied → `.needsPermission("Needs Screen Recording")` and nothing else
  runs, but only when "Wallpaper without Screen Recording" is switched
  off. It is on by default, so a Mac without the grant folds the
  wallpaper alone (no window cards, `FoldWallpaperSource`) and the chip
  reads "Wallpaper only".
- **Render** `FoldOverlayWindow` + `FoldRenderer`:
  borderless non-activating `NSPanel`, `.screenSaver` level, `ignoresMouseEvents =
  true`, `sharingType = .none`, covers the built-in screen only, `MTKView`
  (`framebufferOnly`, paused for good: it has no clock of its own),
  one pipeline per look in one runtime-compiled library. **One draw
  clock**: a `CADisplayLink` on the built-in screen
  (`FoldTickDriver`) ticks at the time the frame will be shown, and that
  one tick moves the motion, writes the uniforms and calls
  `FoldOverlayWindow.drawFrame`, so the params and the pixels are one frame
  and nothing draws on a second timer. The link exists only while the fold
  is armed and something moves or shows (`FoldTickPolicy.wantsTick`); at rest
  there is no link, no timer and no draw, and a recorded close and reopen
  followed by ten seconds of rest is a test (`FoldDrawClockTests`). A frame
  asked for while two are on the GPU is owed, not dropped
  (`FoldDrawGate`): the next to finish draws once from the newest params,
  and a frame that would change nothing on screen is not drawn. The
  window's alpha (the opacity ramp and the entry fade) is still the
  window's own, written in that same tick. The library
  compiles once per launch, off the main thread, as soon as the toy is
  on (`FoldShaderCache`), so the first fold never waits on it.
  - **Duo** (`duoFragment`, `FoldDuoModel`): each captured frame lands
    in a 10-level Gaussian pyramid (`MPSImageGaussianPyramid`; plain
    mipmaps where MPS can't run). The pyramid is sRGB-encoded
    (`bgra8Unorm_srgb`), so MPS's filter and every read mix light rather
    than encoded numbers: a black-and-white checker blurs to about
    184/255, the average of its light, where blurring the numbers gave
    135 and greyed bright detail out. The shader encodes the result back
    and adds a fixed ±1-step triangular dither wherever the fold changed
    the picture, so long dark ramps come out as grain, not bands; the
    resting frame stays the desktop's own bytes and black stays black. Units are screen heights in the lid's
    side view, hinge at the origin. The seated eye sits at (2.6, 2.0)·(1.6
    − Perspective): 2.6 H toward you, 2.0 H up at the default. Each glass
    pixel, on a lid drawn at θref − Hold·(θref − θ), casts a ray from the
    eye and shows the point it hits on the resting plane θref: the exact
    front-view hold, the identity at rest, the hinge row pinned. Below
    edge-on (37.6° for the default eye) the pixel is black.

    The shading and the front follow the replay of Apple's own
    product-page renderer, ported to a lid (docs/PRIOR-ART.md). One clock
    drives both: the wipe `w = 0.55·δ / (fadeLength·(θref − 5°))`
    (`FoldDuoModel.wipe`), linear in degrees and never capped, so at the
    default Fade length the lid's whole travel is the page's whole fold
    and nothing completes early.

    In the picture's own rows (e = 0 at the hinge row, 1 at the far edge)
    the blur is a **front** (`FoldDuoModel.pageSigma`): a row's frost is
    a = min(1, (0.0909 + 0.818·e)·w / 0.3) and its σ =
    0.233·Blur·(2^(8a) − 1)/255 H. The pyramid level, which is log2 σ, so
    rises in a straight line with distance and travel. The front reaches
    the hinge row itself: hinge text is soft by about 68° off a 110° rest,
    as the far content stays soft on the device until it is nearly flat.
    The far edge is fully frosted at 0.14 H (default Blur) once w reaches
    0.33. At rest a is 0 and σ is exactly 0. A reopen clears as a front
    from the hinge outward. Under 0.82 px of blur the base is read as it
    is, so the first degrees are the desktop itself. σ is read as one
    pyramid level through a cubic B-spline (≈ 0.82·2^L px, MPS's
    decimation offset undone; `FoldRendererTests` pins it within 6/255 of
    a Gaussian, so no ghost copies).

    The darkening is a gain on linear light, applied before the encode
    (`FoldDuoModel.pageGain`), with k = Shade / 0.67:
    `(1 − clamp(S(h)·w·1.5·k)) · mix(1, S(1 − e), clamp(S(w / 0.55)·k)) ·
    D(a)²`, where S is a smoothstep, h is the height on the glass and e
    the picture row. The first term darkens the glass toward its top; the
    second, the page's inner shadow, darkens the picture from the hinge
    row outward and phases in over the first of the travel; D dims a fully
    frosted row to 0.71. The hinge row keeps full brightness in all
    three, and the top of the glass only ever darkens as the lid closes.
    The picture's hinge edge is never feathered. The end fade runs from
    clear at edge-on + 10.5° to black at edge-on + 0.5° (48.1° to 38.1°
    for the default eye), so the hinge band stays lit until the seated eye
    loses the glass. The overlay's alpha ramps over the first 2° of
    travel. Reduce Motion: no warp, no blur, shading only.

    The look through 0.10.2 is kept behind a hidden default for a
    side-by-side: `defaults write com.jonathanreed.jrbar jrbar.foldClassicShading
    -bool YES`. It leaves the hinge-side 7 % sharp
    (`FoldDuoModel.frontSigma`), darkens the encoded value by
    min(1, 3·Shade·motion·((e − 0.2)/0.8)^1.35) with `motion` a smoothstep
    done by half-closed, and fades the whole glass from edge-on + 22° to
    edge-on + 2°.
  - **Room** (`foldFragment`, `FoldPortalModel`): the model is a room,
    not a picture: the wallpaper is the far wall, each window a card
    floating in front of it at a depth from its stacking order, so the
    contents parallax as the lid moves. With the fold the space scales
    toward the hinge, the matte fog swallows the far end and the whole
    composite dissolves over the last ~20°. Perspective sweeps the eye
    from orthographic to close-up, Blur is the fog (Vogel-disc LOD reads
    off the GPU-mipped textures), Shade the room's darkness, Frost the
    milk of the cover.
  - **Hold picture in place** is a 0–100 % strength (default 100 %) in
    both looks: 100 % keeps the desktop where a seated eye saw it while
    the glass tilts over it, 0 % glues it to the lid. (Until 2026-09-24 it
    was a switch that sent Perspective to a shader that read it
    backwards, so "on" held the picture less than "off".)
  - The overlay is ordered out whenever `delta ≤ 0.002` or no frame has
    landed, so at rest nothing runs.
- **Safety**: pause (hide overlay, stop capture, keep sensor) when the
  lid reads ≤ 5°, when `AppleClamshellState` on `IOPMrootDomain` says
  closed — the daemon's `closed_lid.holding` is the keep-awake
  assertion, NOT lid state, and it arrives cached on the sensor's 1 Hz
  beat — when the built-in display is missing or mirrored (cached,
  refreshed on the screen-parameters notification plus a 2 s backstop),
  on screen sleep, when the screen is locked, or while another user is
  signed in (the chip says which: "lid closed", "no built-in display",
  "display is mirrored", "screen asleep", "screen locked", "another user
  is signed in"); resume 0.5 s after all clear. Never pick an
  external display. Reduce Motion: the fold still follows the lid (it's
  a function of angle, not an animation) but the blur is skipped, and
  the Duo drops its warp too. **Duo closed hold** (`FoldBlackout`): a
  close that reaches the shut line with the fold on screen keeps the
  overlay up as a flat black pass — no texture, capture stopped, the
  anchor kept — instead of ordering it out onto the sharp desktop. It
  lets go on a 3 s watchdog (restarted once when the lid reopens), on
  screen sleep, lock, a session switch or a lost/mirrored built-in
  screen, or when the lid is back past 15° with a picture to fold. The
  last picture stays in the renderer's memory across the hold (it is
  released the moment the hold ends or the fold stands down, and nothing
  is captured meanwhile), so a reopen needs no new capture and no
  resume quiet: the fold takes over from the black at the lid's real
  angle and follows it up to full open, black until the glass passes
  edge-on, coming up with the lid, gone as the lid reaches its rest,
  with no clock in it (`FoldBlackout.releases(angle:pictureReady:)`). A
  watchdog that fires on a lid reopened under 15° with a picture in hand
  hands over to the fold the same way, with the overlay kept up (the fold
  draws black there too), so the desktop never shows through a fresh
  order-in. The capture still starts on a reopen, and a fresh frame
  replaces the held one when it lands. One reference holds for as long as
  the overlay is up, so the reopen, and the dwell pause's unwind, draw
  from the lid they started from. The card reads "Holding black across the close" for the
  whole hold. It sits at the overlay's own level, so never above the
  lock screen, and uses no private SkyLight spaces.
- **Swap**: `FoldProvider.bendy` / `.lidPlane`: detect via
  `NSWorkspace.shared.urlForApplication(withBundleIdentifier:)` (Lid Plane's
  bundle id is in its repo `Info.plist`; Bendy's is read from
  `/Applications/Bendy.app/Contents/Info.plist` when present, else offer
  the storefront link). Choosing an external provider stops our renderer,
  launches that app, and the chip reads "Bendy is rendering it". When the
  chosen app isn't installed the picker row says so and links to it.
- **Controls**: On/Off, Look (Duo / Room), Fold from (Set angle /
  Wherever the lid rests), Starts folding at 60–160° (Set angle only; in
  the Duo set it near where your lid rests), Release when parked (0–10 s;
  at 0 it reads "Auto", a one-second release, when the fold starts from
  wherever the lid rests, and "Off" with a set angle), Jitter
  0–5°, Perspective / Shade / Blur, Goes dark over 20–100 % (Duo) or
  Frost (Room; a Settings search that lands on the other look's row draws
  it switched off, saying which look has it), Hold picture in place
  0–100 %, Click on return, Hinge
  voice, "Simulate a fold" slider (drives the angle while held), Try it
  (a close and reopen 50° below the fold's own reference), live angle
  readout ("104°" or "no sensor"), Render with (JR-Bar / Bendy / Lid
  Plane), Wallpaper without Screen Recording (on by default), and the
  Allow Screen Recording and Open Settings buttons while the grant is
  missing. The lid readout shows "—" before the first reading. The card's cost
  line quotes the sensor's reads per second and whether it is capturing.

## Aquarium (native)

Every live session is a fish — and the provider picks the species.
Claude swims as a clownfish with bold white bars and rounded fins. Codex and
Grok are sharks, Antigravity and OpenClaw are spotted puffers, Hermes is an upright
seahorse, opencode/kiro/t3code as flowing-finned bettas, devin as a
tang, cursor & pi as little tetras; anything new is a minnow
(`FishSpecies` in `AquariumModel.swift`, so the mapping is testable).
The fish are drawn chunky and friendly (`AquariumFishArt` /
`CartoonFish`), and they are lit by the tank, not inked. No outline
carries a fish. Its volume is a four-stop body gradient, a pale crescent
of surface light along the back, a warm bounce off the sand under the
belly and one soft catch of light on the brow; fins are translucent and
thin toward the water; the eyes are dark and bright, with one catchlight.
Each keeps a translucent tail that articulates a beat behind the head,
swept dorsal and pectoral fins and a gill line, with the session label on
a small floating tag tethered under it.

Each species wears its own coat (`CartoonFish.coat(for:)` in
`AquariumFishCoat.swift`), chosen to stand off blue water: an orange
clownfish with white bars, a slate shark with a pale belly, a cream
angelfish with blue sails, a yellow puffer, a coral seahorse, a crimson
betta under violet veils, a blue tang with a yellow tail, a silver tetra
with its neon stripe, a sea-green minnow. The provider still shows,
because the provider picks the species; two sessions of one provider
differ by a few degrees of hue. Deeper lanes wash toward the floor's
colour, and at night every fish sinks a quarter of the way into the dark.

A fish within a few body lengths of the pointer turns its eye to it
(`AquariumView.gaze`); the rest look where they are going.

A fish says what its session is doing without a label:

- **Working**: it swims with a brisk tail and trails small bubbles.
- **Waiting on you**: it rises to the glass and lights amber, the app's
  one colour for "this needs you", with a glow that breathes and an amber
  speech bubble with three dots over its head. A permission ask keeps its
  lock buoy there instead.
- **Done**: the rim of light on its back turns gold and five gold
  sparkles twinkle round it as it leaves.
- **Failed**: its colour drains, its eye shuts with a droop and it sinks.
  The pattern stays, so the species still reads.
- **Idle**: a sleepy lid sits over the top of its eye, by day as well as
  at night.

It's also an idle game (`JRBarCore/AquariumGame.swift`, the
`GameStore` on `AquariumStore`): while sessions work, the tank earns
**pearls**; a completion drops a bonus. Lifetime pearls raise the
**tank level** (`AquariumProgression`, twenty levels), and the Shop's
pricier shelves unlock by tier as it climbs.

**The reef** (`JRBarCore/AquariumReef.swift`) is the engine. Four
builders each turn one real fact into pearls, pearls grow the builders,
a grown builder pays more and its next level costs more, so the rate
keeps climbing and there is always a next thing to buy:

| Builder | Eats | Opens | Level 1 pays | Each level adds | First price | Each price |
| --- | --- | --- | --- | --- | --- | --- |
| Kelp bed | agent-hours of work (1 + 0.25 for each extra worker, at most 3) | from the start | 12 an agent-hour | 4 | 20 | × 1.15 |
| Oyster bed | finished runs | from the start | 5 a run | 2 | 35 | × 1.17 |
| Anemone | asks that closed while their session lived | tank level 2 | 3 an ask | 1.5 | 60 | × 1.18 |
| Tide pool | quota resets and new streak days | tank level 4 | 6 a unit | 3 | 120 | × 1.20 |

A builder's whole yield doubles at levels 10, 25, 50 and 100. A tank that
is looked after pays more: 5 % for each fish raised to full size (up to
six), 2 % for each day of the streak (up to fifteen) and 1 % for each
decor piece on the sand (up to twenty-five). A builder cannot pass
5 + 3 × the tank level, so the reef grows with the tank.

The kelp and oyster beds' first levels are the tank's old income, and
that still goes straight into the wallet: a pearl for every five minutes
of agent work and five for a finished run. Everything the reef adds on
top waits as a **harvest**. A chip in the HUD says how much is ready, and
one tap brings it in with a tenth more for collecting by hand; a snail
brings it in at the plain rate while the tank is closed. A harvest never
decays and has no cap, so nothing is lost by not looking.

The kelp bed stands in the tank itself (`AquariumViewReef.swift`), on
the front sand: its blades are as tall and as many as the bed's level,
and each carries a pod. The pods are dim buds while the reef holds
nothing and swell and glow as a harvest builds, one more for each
doubling. A tap on the bed brings the harvest in, and a pearl flies home
to the counter from every lit pod.

The reef never rewards keeping agents busy. Agent-hours and finished
runs count in full up to four agent-hours and twelve runs a day, by half
up to twice that and by a quarter beyond. Starting a session pays
nothing, an answered ask pays the same however long it took, and nothing
the tank does can answer an agent: it only reads. An ask counts when it
is gone and its session is still listed and neither ended nor failed
(`AquariumToy.settledAsks`), once per ask.

The sheet behind the bag button has three pages: **Reef** (the harvest,
each builder's level, what it pays in words, its next price, and which
one pays its price back soonest), **Shop** and **Goals**. Pearls spend in the Shop
(a popover from the bag button) on decor (a leafy plant, a rock, a
treasure chest, a little castle, a shipwreck, ruins, a volcano,
driftwood, an anemone bed, a bubble wall, a moon-jelly lamp, a statue,
an amphora and a coral garden), **pets** (a snail, a jellyfish, a
hermit crab, a sea turtle, an octopus, a cleaner shrimp, a tetra
school, an axolotl, the occasional manta), hats and a second
wearables slot of **accessories** (sunglasses, a monocle, a top hat,
headphones, a bow tie, a scarf, and a tiny laptop that only shows
while its fish's session is working), alternate **substrates**
(white sand, black gravel), a **backdrop** wall or two, and five
more **themes** — dawn, kelp forest, abyss, sunset and blackwater —
alongside the original five. A day with a finished session keeps the
**streak**; a daily **goal** (three completions, ten feedings, ninety
work minutes or five collected pearls — a different chore each day)
pays fifteen pearls when met; twenty **achievements** pay out once
each, sixteen from first pearl to tank level 9 and four from the
fleet's own facts (a school of sub-agents, a clean week, under budget,
banked credits); and every ninety minutes or
so a **treasure chest** surfaces half-buried in the sand — three taps
dig it up for a payout. Patient work occasionally draws a **visitor**
across the back layer: two unbroken hours brings the whale, ten
completions in a day brings the diver, and a quota reset brings the
submarine. Big moments land as a small card top-right rather than the
quiet toast. Everything the game owns lives in
a separate `aquarium-save.json` (`AquariumSave`, beside the app state in
`~/.local/state/jrbar`) — resetting settings
never wipes your tank — while the tank's own toggles stay in
`app-state.json` like every toy. A damaged save never costs the launch:
a bad value loads clamped (counters, owned counts and stored seconds are
capped, a stage stays within its range) and a single mistyped entry drops
only itself. A file the app cannot read starts a fresh tank, and the first
write over it, or over one this build would drop anything from, keeps the
old bytes beside it as `aquarium-save.recovery-<id>.json` (private, 0600).
A clock set back is tolerated too: a treasure, a visitor or a buried-chest
stamp in the future is pulled back to now, so nothing waits out the
difference. Feeding is the active toy: tap to
drop pellets and the nearest fish dart over — and now and then a
tapped fish answers with a trick, a barrel roll or a blown bubble
ring. Ten pellets a fish a day count toward its growth, the pearls and
the day's feeding goal; past that a pellet still feeds it. Nothing in the
game ever touches your agents.

Sessions stay fish. A fish you have raised to stage 1 or beyond keeps
swimming after its session leaves the roster — a **resident**, idling
midwater under its remembered name in its provider's species, up to
`AquariumRules.maxResidents` of them, best-raised first. Residents
carry no plan and no status bubble; feeding is the only thing that
nourishes them, and starvation still costs stages, so a tank left
alone for days quietly empties again. The name and provider are
remembered on the care record (`identify`) whenever the session is
listed; records from before the field stay nameless until their
session is seen again. A resident whose session returns is simply that
session's fish once more, same swim.

Sub-agent sessions join as fry — about half size, the school's
species — schooling on their parent's flank, up to eight a school
(extra workers merge visually rather than crowding the tank). A school
is a small flock (`SchoolFlock`, Reynolds' boids): each fry keeps off
its siblings, swims the way they swim and drifts to their middle, so
the school bunches as the parent turns and spreads again after. It
steps on a fixed 1/30 s clock, counts at most six neighbours a fish and
pays for at most four steps a frame; Reduce Motion holds each fry in a
still spot round its parent.
A worker whose parent isn't listed drifts to the largest
same-provider fish, or free-swims when there isn't one. Fry carry no
labels or status bubbles; a failed worker just fades & sinks a
little, and a parent that sinks or drifts off takes its whole school
with it.

The tank is dressed like a real one: a seeded set from
`AquariumModel.decorSet` — clusters of broad ruffled kelp blades
swaying in a slow S behind the fish (narrow root, full translucent
mid-blade, lit margin) and two dark near-glass fronds drifting in
front for parallax, sea-grass tufts, shaded pebble piles, a coral
branch or a
grooved brain coral, scattered shells, a starfish, sometimes a sunken
bottle, and a treasure chest with brass bands that burps the
occasional bubble — so the layout is the same every launch. Owned
shop decor joins it at seeded `DecorSlot` positions spread across two
depth rows so nothing overlaps: the shipwreck, statue, columns,
amphora and volcano sit back behind the fish lane (the volcano's lava
glows and breathes embers after dark), while driftwood, the coral
garden, an anemone bed whose tentacles sway, a bubble wall's rising
curtain, a moon-jelly lamp pulsing every six seconds and the alien
beacon, just right of the castle, hold the front row — each pooled
under its own shadow on the dune line like the originals. Nothing
bought keeps its middle behind the castle's keep, so the volcano's
crater clears the round tower and the beacon's light stands in front
of the side tower. Bought pets swim their own errands on the mover pass:
the turtle glides midwater and climbs to sip the surface, the octopus
keeps house in the amphora (or a rock's lee) and crawls out every few
minutes, the cleaner shrimp hops aboard an idle fish every half a
minute or so, the tetra school flocks after one wandering target and
parts round a fish in its way, the pink
axolotl ambles the sand with waving gill frills, and the manta
crosses the back every few minutes as a wide dim shadow. Alternate
substrates recolour the whole bed — white sand brightens and
strengthens the caustics, black gravel darkens it and deepens the
fish shadows — and a bought backdrop (a coral-nubbed reef wall,
stacked boulders) draws behind everything. Every
piece sits on the dune line under a soft pooled shadow. A jellyfish
pulses through the mid-water every ~40 s (and stays on as the
resident drifter while the tank is empty, under a small quiet caption
low on the left) and a snail works the sand — it fetches pearls while
you watch. Turning Aquarium off stops its game clock, session reads,
saves and ambient panels. Turning it on rebuilds them from the saved game. Behind it all: a
multi-stop gradient from a bright green surface band to a deep
blue-green floor, seven soft god rays (fewer in some themes) breathing a couple of degrees
and pooling as wandering caustic light on the dune crest, a slow
sheen drift through the column, animated caustic bands and a bright
meniscus at the waterline, plankton motes in two parallax layers,
wobbling ambient bubbles off the chest and the sand, a dune floor of
overlapping rounded humps with a light-catching crest, faint ripple
contours down the face and seeded grains, a corner vignette and a
faint diagonal glass highlight.

Deeper lanes hold smaller, dimmer, slower fish. Movement is
steering-based (`AquariumSteering`): wander, arrive, seek-food and
flee compose into smooth paths — fish arc gently, stay level, and
turn back in one U-turn (the head leads, a beat head-on, the tail
kicks out) instead of mirror-flipping, and new sessions swim in from an edge; a recently updated session's tail beats faster. An
idle session holds midwater on a slow drift and rises to sip the
surface every half-minute or so. An ask rises to the glass — a little
closer to the viewer — trailing small bubbles, bobs there with a
bubble riding overhead, and pulses a soft glow ring off its nose like
a tap on the pane. A failed session goes grey, sinks nose-down onto
the sand, rolls onto its side for a beat, then fades. A completion
corkscrews up and out the top-right, dropping two or three food
pellets behind it: the nearest live fish dart over to eat them while a
gold star glints at the spot. Three or more finishes inside five
seconds pop the treasure chest in a fast bubble plume off its lid.
Hovering or tapping a fish floats a name tag above it — fry included,
which is how a worker's name shows. A slow day/night wash deepens the
water — following the local clock by default (dark from nine to six,
dawn and dusk blending the edges, which is also when the volcano glows)
or breathing on the old four-minute cycle if you pick it. The tank is a resizable window
(`AquariumWindowController`) drawn in five passes
(`AquariumFrameRates`): the still bed (water, sand, every decor piece
that doesn't sway) renders on a slow tick into `.drawingGroup` bitmaps,
far and near; the plants sway on their own 20 fps pass; an additive
`Canvas` carries the rays, caustic pools & sheen at 12 fps; and a
`TimelineView(.animation)` capped at 30 fps + `Canvas` draws only what
moves — fish labels resolve once and are cached. Under Low Power Mode or
a serious thermal state every rate halves (see "Power and heat"). It reads `core.state.sessions` (mains AND workers) and
stops its timelines while occluded. Controls: see "The card" below.
Reduce Motion:
rays, shimmer & kelp hold still, tails don't wag, the jellyfish
freezes, the snail skips its walk and is simply at each pearl, the
manta and the visitors skip their pass (a queued
visitor is still marked seen and its caption tells the story), tapped
fish do no tricks, and the sips, spirals, rings & bursts hold at a
still pose — poses stay.

### Swimming

A fish cruises in gentle arcs: the wander bends its path at a turn
*rate* (`AquariumSteering`), a weak spring holds it near its own depth,
its climb stays under about 26° and its drawn pitch is eased and
clamped, so it never noses straight up or down. Turning back is its own
behaviour — a committed U-turn (`SwimTurn`) — started by the glass seen
far enough ahead that the turn fits, by food or a tap behind it, or by a
whim that has lasted a beat (never with food, a scare or work to see
to); a turn is followed by a cooldown, and a fish that wants to turn
back before it is up levels off and slows while it waits, so a cruising
fish reverses about twice a minute at Natural, mostly at the glass, with
the odd mid-tank change of mind. A fish at a
work station swims to it and hovers once it is close, nosing at the
point instead of circling it; its fins lift and sink it with the point,
so it only turns back when the point is well behind it, after a longer
wait — at most about three times a minute at the kelp, the survey or the
wreck. Food and work both outrank the school's pull.

The turn itself (`AquariumTurn`) is a U-turn in depth, after the classic
2D turn strip: the fish stays level, drifts forward about a fifth of a
body and comes back, its head swings round ahead of its tail (a
per-point warp along the body that can never fold), and for four or five
frames in the middle it is drawn head-on (`AquariumFishFront.swift`) — a
proper face built from each species' kit, both eyes on you, the
pectorals out, the tail tips sweeping behind, a white collar on a banded
fish, a translucent fan for the betta's veil, spines on the puffer. The
facing only flips inside that head-on frame, so no fish ever mirrors
where you can see it, and the head-on frame keeps one mirror from the
cut in to the cut out, so a monocle or a scarf's end never hops sides
mid-face. The eyes stop at the silhouette as the head comes round. No
turn is shorter than 0.4 s, however quick the settings. The tail kicks
out of the turn. Hats sit square on the crown head-on, glasses cover
both eyes, the bow tie knots at the middle of the chin and the laptop
sits the frame out. The seahorse, which stands upright, flicks round
through a narrow side view instead.

Everything else that used to mirror in one frame turns too: fry and
tetras squash through zero whenever their school turns, a completing fish facing left
turns round before it corkscrews out, the fish that come for a finished
run's pellets are picked once, when the run finishes, from where every
fish really is, and each swims over through its own turn and eats its
pellet when its mouth gets there, the turtle comes round over 1.4 s with
a small dip, each tetra turns on its own beat, the axolotl ambles back
with a turn instead of jumping home, the octopus eases its peeks over
the rim and crosses over as it leaves home and comes back, and the
cleaner shrimp springs over when its client changes. An ask holds the turn about a third of the way round, level, both
eyes on you, whatever the fish was doing when it came; answering swims
it back down from the glass. Every change of state starts from where the
fish was last drawn — its place, its turn, its size, its tail and its
roll — and settles over about half a second. The bubbles, rings, the z's
and the station's work hang off the nose as the turn carries it. The
glad swimmer's flourish is a true barrel roll, decided as it begins: one
due mid-turn or by the surface is let go, and one begun finishes. Reduce
Motion only ever shows a turn's two ends.

Three settings shape it (`AquariumSwimRows`, in the card's Fine-tune
section): **Swim pace** — Calm, Natural (the default) or Lively — sets
how hard the wander bends, how long a fish waits between turns, how long
a turn takes and how fast it cruises; **Swimming speed** (0.5–1.6×)
speeds swimming and turning together, so the paths keep their shape and
only run faster — moving it changes how fast everything swims from that
moment, never where a fish or a fry is; **Fish size** (0.6–1.6×) scales every fish, and the
hover box with it, and a big fish swims and asks far enough under the
surface that no fin pokes out of the tank.

### The card

`AquariumControlsView` (`Toys/Aquarium/AquariumControls.swift`). The main
body is five rows:

- **In the tank** — a still swatch of the water and floor, and a fact
  line (fish, fry, pearls on the sand).
- **Look** — a menu of Classic plus every owned water, floor and back
  wall, each a checked pick (`useClassic` always works, so buying a
  theme is never a one-way door), and **Open the shop…**, which brings
  the tank up with its shop showing (`ToysStore.wantsAquariumShop`).
- **Labels** — Always (a chip under each main fish), On hover (only the
  name tag under the pointer — what "Show labels" off always really
  did), or Never (the selected fish still names itself).
- **Day & night** — the clock, the sun, **Follow Light & Dark** (eases
  over two seconds when macOS flips — the water, back wall and sand
  redraw quickly until it lands, so the whole tank dims together), the
  four-minute cycle, **Always day** or **Always night**.
- **Sound** — off by default. A plop when food lands, a gulp when a fish
  eats, a clink for a pearl or coin, a chime for a purchase or a reward
  card, a whoosh for a visitor (`AquariumSound`, synthesized, no asset).
  Only for a tap or a window event, only in the open, uncovered window,
  never on the wallpaper or the screensaver, at the Sounds page's
  volume. It stays quiet during a Focus, quiet hours or a call whether
  or not the Toys page hushes the toys, and, while the Sounds page
  keeps quiet on calls, whenever another app has the microphone
  (`AquariumSound.held`).

A folded **Fine-tune** holds the numbers. The three swim rows come
first (**Swim pace**, **Fish size** and **Swimming speed**,
`AquariumSwimRows`; see "Swimming" above), then **Fish at once** (All, 6, 10,
16, 24 — past it, residents rest first, least raised first, then quiet
sessions, then working ones; an ask, a failure or a finish always shows,
a finished fish frees its place once it has swum off, and fry go with
their parent: `AquariumModel.cap`), **Raised fish stay**, **Plankton**
(0 clears the water), **Bubbles** (0 turns the stream off; the two share
one 0–2 track), **Scenery**
(full, light or bare seeded dressing — what you bought always stays;
the fish's work stations use the same share), **Visitors** (off stops
any visitor from queuing, the alien included, and sends away one already
waiting) and **Reset fine-tune**, which resets the swim rows too.
A Settings search that lands on one of these rows opens Fine-tune
(`ToysStore.revealRow`). **Outside the window** keeps Fill screen, Live
wallpaper, Screensaver and its clock.

An older settings file keeps its tank: `showLabels: false` reads as On
hover, and the old `density` becomes Plankton, seeds Bubbles, and picks
light scenery below 1. `showLabels` is still written for older builds.

### The Arcade tank

Three shop items, look only — the economy doesn't change:

- **Arcade** (themes, 60, level 1): bright cyan-to-royal water with a
  drawing style of its own. `TankStyle` rides on each theme's water —
  haze, ink, vivid, bubble size, dark — so a theme can change how the
  tank is drawn, not only its colours. Arcade keeps deep fish nearly as
  bright as shallow ones, pushes their colour, inks their outlines
  heavier and blows big bubbles with a hard crescent glint. Its pearls
  come as **coins** that spin as they fall and turn slowly at rest; a
  gold-trimmed fish's drop is a cyan **gem** (worth the same). The pearl chip
  and the flight home follow.
- **Candy gravel** (substrates, 35): a light tan bed under round beads
  in pink, lemon, cyan, lime and violet, with candy pebbles. Baked on the
  still pass like every floor; the shop tile and the card's swatch show
  the beads on the tan.
- **Toy reef** (back wall, 110, level 3): a painted stage set that
  changes with the tank level — a bubble cave (levels 0–2), pink ruins
  (3–5), a coral city whose windows glow at night (6–8) and a star
  cavern with glowing crystals (9).

Nothing in the set is named after or traced from the game it tips its
hat to.

### Drops, the snail, the oyster and the alien

- **Drops fall and stay put.** The tank pins each pearl where it first
  sees it — under its fish — lets a fresh one fall 1.4 s to the sand
  with a little wobble, and rests it there for good, however the fish
  swims on. A drop found already old (a relaunch) just rests.
- **The snail fetches** (`SnailSim`). With the window open it hustles to
  the oldest resting pearl and picks it up (`snailCollected`); the tick
  only sweeps up drops older than 120 s as a backstop. With the window
  closed the tick collects after 10 s as before. A pearl that rests past
  the end of its bed (a leaving fish's, dropped at the glass) is fetched
  from the end it can reach. With no pearls it
  creeps end to end and naps after five quiet minutes; an hour with no
  pearl warms its shell toward red and it huffs. It turns by squashing
  through zero over 0.6 s — never a one-frame flip — and the hermit crab
  walks back with the same turn instead of jumping to the start of its
  lap.
- **Oyster** (pets, 70, level 1): half an hour of the tank's work grows
  a 3-pearl pearl; it opens with the pearl glinting (a coin in Arcade)
  and waits for a tap, first in the tap chain.
- **Alien beacon** (decor, 90, level 3): a failed run the tank hasn't
  seen before calls the **alien**, once a day at most. A round,
  one-eyed, cheerful thing bobs along the upper third for 25 s; five
  taps shoo it off for 8 pearls, once a visit. Left alone it simply
  leaves. It never eats a fish, never takes a pearl, and never touches
  the failed session or its review.
- **Put away.** In the shop, owned decor and pets have an **In tank**
  switch: put away, a piece stays owned but isn't drawn, and the snail,
  the oyster and the beacon only answer while they're in the tank.

### Housekeeping

- An older build keeps shop items it doesn't know (`unknownInventory`),
  so a downgrade never eats a purchase.
- The care records are pruned with the window closed too (from the
  session refresh, at most once a minute), passers-by first — small
  nameless fish, then small named ones, then the oldest — never a live
  fish or a resident. Nothing is pruned until the core has sent its
  session list: before that every live session would look gone.

- Importing a settings file that turns the tank on or off does what its
  switch does: the window opens or closes and the game timer follows.
- The shop names itself for VoiceOver: the pearl count ("12 pearls"),
  each buy button ("Buy <item> for <price> pearls"), and the In tank and Wear
  controls.

## Notch Buddy (native)

A tiny creature in the `NotchHUD` panel that lives by the agent state:
asleep under a flopped nightcap when nothing runs, paces while sessions
work, bounces in place when three or more work at once (a gathering —
busy is exciting, not calm), waves amber when an ask is open, tumbles
into a slump when something failed, does one hop on a completion. Drawn
in SwiftUI shapes; `BuddyCharacter` is the roster — `dot`, `cat`,
`ghost`, `robot`, `owl`, `slime`, `axolotl`, `crab`, `mushroom`, `ufo`
— and every member shares the one
skeleton (pose, blink, effects) and differs only in the body. The card's
Character picker is a strip of tiles (tap one to pick it; the tile under
the pointer paces, the rest stand in their patrol pose). Under Mini the
strip is hidden and the label says why. The Size and Time between walks
sliders both snap in their bindings and show no tick marks.

Its eyes follow the pointer. Within about 160 points (wider as the floating
buddy grows) the pupils ease toward it over a fifth of a second, capped
inside the eye, in the moods that look around: pacing, gathering and the
hop. An ask keeps its eyes on the "!", a slump stays downcast and sleep
stays shut. `BuddyGaze` listens to the shared `PointerWatcher` only while
the buddy is on screen, awake and moving and not in Mini, so a still
pointer or a hidden buddy costs nothing; the ease is drawn by the buddy's
own frame clock from three stored values, with no timer. Reduce Motion
keeps the eyes centred. Without Accessibility the watcher hears nothing and
the eyes keep the mood's own look.

The bodies: Dot is the original soft blob, gradient-lit with eyes and
mouth punched through to the capsule. Cat adds ears that prick for asks
and flatten for the slump, whiskers, a tail that wags on the good moods
and flops out along the ground on a failure, and a ω mouth that drops
its tongue on the hop. Ghost is a translucent scalloped sheet that
hovers and never quite touches its shadow. Robot is brushed metal under
a glass visor — LED pixel eyes, a glowing LED mouth, a side antenna
whose lamp pulses while an ask is up, and a thrown gear where everyone
else throws a sparkle. Owl is all eyes: two huge discs whose pupils ride
the look amplified so they visibly track the "!", feather tufts that
prick like the cat's ears, wings that lift on the hop, a beak that parts
for the ask, and eyes that squint into happy arcs when it sleeps. Slime
is a gooey translucent drop whose tip wobbles on a lag after every
landing, melts wider in the slump, sheds a droplet off its crown at the
hop's apex, and carries a sheen up-left. Axolotl fans three pink gill
fronds off each cheek — they sway, droop in the slump and perk for
asks — over a wide soft head that never grew up. Crab carries its eyes
on stalks, walks its patrol sideways, and claps a pair of pincers while
an ask is up or a hop lands. Mushroom is a spotted cap on a pale stalk,
permanently drowsy — the lids ride heavier and the cap nods on its own
slow clock. UFO never lands: a metal disc with rim lights chasing, a
glass dome over a small green pilot whose almond eyes track and blink,
and a beam that brightens while an ask is up.

It's not just cute: while two or more sessions are working a pill badge
by its feet carries the count in the busiest provider's colour (in Mini,
a plain number beside the dot), an open
ask's "!" wears the count past one ("!2"), and hovering the buddy reads
the state back — "Dot is watching · 3 working · 1 waiting · Codex,
Claude", then the caption line, with "· misses you" when it has not been
petted in a while (asleep, it reads "Dot is asleep."). The providers appear only when there is more than one. In the
character body the "!" is a one-shot, popped on odd asks and gone after
about a second; in Mini the "!N" capsule stays up while the ask does. All
of it comes from `core.sessions`; the daemon is never asked for more.

It is also a small pet. The pill takes taps while the buddy holds it
(toasts stay click-through): a tap counts as a pet and cycles a trick —
hop, spin, wave, blush — and while an ask is open a tap on the "!"
badge over its crown opens the session doing the asking; a pat
anywhere else stays a pat, so petting can't pull the front app away
mid-ask. The card can name it (blank keeps the
character's own name) and feed it ("Give treat" → hearts off the crown,
a hop, and a `fed` glow for a while); each completed session lands as a
crumb it "eats" with a "+1" (while JR-Bar is quiet or a Focus is on the
crumb still counts, but the hop stays put). When the Fold's lid sensor
reads the lid on its way down (between 5° and 60°) it pulls its nightcap
on, unless something asks or failed. A day without a pat droops it (only a buddy
that has been petted at least once) — the
`BuddyCare` log in `app-state.json` is the whole mechanism. `mood(at:)`
reads it for the droop and the fed glow; the About card and the growth
stage read it too. "About <name>…" opens a small card with how it
feels, "Together since" the day you met, the pets, treats and crumbs, the
agent whose crumbs it likes most and the longest ask it sat through. The
crumbs also grow it: a hatchling (under 30 crumbs, a touch smaller),
grown from 30, an elder from 400 (a longer nightcap with a gold pom). A
clock set back is read as a step, not as time that never passed: its
wave, slump, hop and treat timers move back by the same amount, and a
treat stamped in the future counts as neither fed nor missed. Turning
the buddy off, tucking it, or importing settings that turn it off
closes the rename field and the About card with it. To VoiceOver it is
"Notch Buddy, <name>", with its value reading the waiting, failed and
working counts, a default action that pats it, and an "Open asking
session" action while an ask is open.

And it is not nailed to the notch. Click-hold past ~4pt on the pill
lifts it out of the slot — it dangles from the cursor, tipped toward
the travel direction with its feet up — and a drop parks it anywhere on
screen in its own little panel (`BuddyPanel`, a `NotchHUDPanel`
sibling: borderless, nonactivating, status-bar-level, mouse-accepting
so it stays draggable). The parked point persists as
`NotchBuddySettings.freePosition` and clamps back into the visible
frame on restore; a drop back on the notch slot, or the menu's "Dock at
the notch", sends it home. Toasts never fight it: docked, the buddy
still steps aside for a toast; parked, the toast keeps the notch panel
to itself. Right-click (or a long press, 0.55 s) opens its menu — Pet it, Give
treat, Rename…, Change character →, About <name>…, Wear → (once the tank's
shop has sold a buddy piece: Beanie, Bow or Flower), Feed the tank (while the tank has fish),
Open “<session>” while an ask is up, Dock at the notch / Float free, Caption on
hover, Take walks (floating only), Tuck away. Tucked is a nap: off the
screen until the next session event or a card re-enable. Under the
pointer, docked or floating, it wears a quiet one-line caption naming
what it is watching — "Claude · rename-the-fish — working", or "… —
waiting on you" — the `BuddyFocus` pick: an open ask first, then
failed, then the freshest working session, a done row only when
nothing live remains; its name while nothing runs. "Caption on hover"
(the card and the menu) turns it off in both homes; off, the floating
panel is the pet alone, with nothing unseen beside it to catch clicks.

The floating pet is sizable: the card's Size slider sets
`NotchBuddySettings.scale` (1…3, default 1), which the free panel reads
as a `scaleEffect` on the 18pt figure — vector all the way down, so
strokes, eyes and the badge stay crisp — with its padding and caption
(up to ~11pt) growing with it; it floats bare, no pill behind it. The
readout beside the slider names the stop exactly (1.25×, not 1.2×). The panel
re-measures off the hosting view on every present, so the slider drags
the pet bigger live and a parked 3× buddy still clamps fully on-screen;
the docked pill ignores the dial entirely — the notch slot is fixed.
Docked is the same 18pt figure, not a lesser one: poses, tricks, hearts
and crumbs all show in the slot. The card's Mini toggle
(`presentation: "mini"`) swaps the body for the bare status dot wherever
the buddy sits. While the daemon publishes a `screen_bar` LED program
the docked buddy wears the band's colour ("Wear the Screen Bar's
colour", on by default): the seam's brightest still colour, never its
pulse, so it is a creature dressed like the band rather than a second
light keeping its time. Asks, failures and hops keep their own amber,
red and green.

Floating, it takes the odd calm walk — neko's manners, not the goose's
(`BuddyStroll`). While agents work and nothing asks, now and then it
hops up onto the top edge of the frontmost window with room (or the
bottom of the screen), walks along it, turns round on the spot at the
far end — the edge's end when the edge is short — wanders half the way
back, and hops home to where you parked it. "Take walks" turns it off;
"Time between walks" (`walkEvery`, 3–40 minutes, 12 by default, the
cadence it always had) sets roughly how many minutes pass between one
walk and the next while agents are working (two thirds of that must pass
first, then each minute carries a chance), so further right is rarer. It only ever
moves its own panel. A press on it holds it still under the pointer
(the walk picks up on release), its menu holds it too, a carry ends the
walk, and an ask, a failure, idle agents, a window that moved or "Take
walks" turned off send it straight home from where it stands. Resizing
or re-parking it mid-walk does the same instead of teleporting it.
Reduce Motion never walks.

Nothing it does pops. A change of heading on a walk eases over 0.35 s
(`BuddyTurn`): the eyes cross first, the body follows, the lean passes
through upright and the body narrows a touch at the midpoint; stepping
from its patrol into the walk and back blends the two poses over the
same beat. A mood change (a completion hop, an ask, a slump, waking)
hands the old pose over to the new one over 0.24 s (`BuddyHandoff`), so
the patrol's three-point swing never jumps, and a second change inside
that beat carries on from the blend on screen; the new mood's own
entrance still plays. The parts each body shapes by mood swing over the
same beat (the crab's claws, the axolotl's fronds, the cat's ears and
tail, the owl's tufts and wings, the slime's melt, the mushroom's slump,
the saucer's beam, the missing-you droop), the nightcap fades in as it
falls asleep, and falling asleep holds the full frame rate until the
handoff has played. The carried dangle follows the cursor on a short
lag, so a change of direction swings it through upright; a carry lifts
it off its feet over 0.12 s, and the drop sets it down and eases out
whatever lean it had over the landing's third of a second. Dragged out of the notch it takes over in place:
no blink, and at 2× it grows from the docked size over 0.3 s instead of
doubling in a frame. Docked again (a drop on the slot, the menu, the
card), the floating one fades out with its figure still in it while the
notch's fades in, and switched off it fades the same way. "Tuck away"
ducks it out over a quarter second — up under the notch when docked,
down to its feet when floating — and it pops back up when it wakes;
woken while still ducking out, it grows and brightens back from where
it had got to.
Reduce Motion takes every one of these moves in a single step: the tuck
goes at once, and nothing grows, turns or swings; only the panels'
short fades stay.

The skeleton is a soft body, two pupils under lids, a mouth and a ground
shadow — at 18pt the silhouette does the work, so the craft lives in the
animation. Pacing is an eased walk with a per-step bob and a pause at
each end where the eyes turn before the body follows, the lean swinging
through upright to the way back; the gathering trades the walk for
quick happy micro-hops in place. The wave and the
hop both crouch first, stretch on the way up and land flat. Asks
alternate deterministically: odd asks wave with a popped "!", even asks
just lean in holding eye contact — wide pupils, a slight loom, no bang.
The hop throws a sparkle on one side and pops a small green check on the
other. Sleeping breathes, droops the nightcap's tip on a lag, and drifts
"z"s; a failure rolls in on its side, catches its balance, and settles
into the half-lidded slump that keeps slowly deflating. Every awake mood
blinks on a jittered ~2.5–6s cadence. While it paces or gathers it wears
the working provider's accent when one provider owns the work
(`ProviderStyle.style(for:).accent`); ask stays amber, failed red, the
hop green.

It must never cover the HUD's toasts: when a toast shows, a docked
buddy steps aside (a parked one has its own panel and is already out of
the way). Reduce Motion swaps the moving poses for still ones (the
blink stays — a shut-eye frame is a pose too) and the drag is a plain
carry: no dangle, no landing squash. Off by default.

## Confetti (native)

When a selected trigger arrives, including any confirmed provider quota
reset by default, the notch pops. Light spills out of its lower
lip, a puff flares at each lower corner, and a burst of confetti in that
provider's colours sprays out from under it, wide and fast, then
flutters down. Nothing is fired up into the notch, so the burst is seen
from its first frame (on a notched Mac the notch is a hole in the
screen). One overlay per free screen, the whole screen, each on its own
timer.

**Motion** is closed form (`ConfettiPhysics`): a *spray* under linear
drag (`v0·τ·(1 − e^(−t/τ))`, so the spread grows with the launch speed
and scales with the screen's width) and a *settle* whose fall ramps up to
a flutter speed (`vt·(t − tf·(1 − e^(−t/tf)))`), with a falling-leaf
sway, a dip at each end of the swing and a lean into the drift. The lip
fires a mix of sub-bursts (`ConfettiEmitter`): a flat wide volley from
the lip's corners, a mid volley out and down, a drop that leads the
shower, and a slow puff that lingers near the top — so no hollow cone and
no single sheet. Flutter speeds overlap across shapes, so a falling burst
never sorts into layers. The whole burst is worked out when it fires
(`ConfettiBurst`): each piece's end is known, a piece too slow to finish
inside the landing's deadline is nudged just fast enough, and the window
closes the moment the last piece is gone.

**Look.** Each piece is a paper plane tumbling in 3D: a random axis
through Rodrigues' rotation, drawn through the rotation's top-left 2×2
(the exact orthographic projection, whose determinant is R22), lit by a
Lambert shade from the upper left (0.7–1, never muddy) with a specular
glint, its back a deeper, richer shade of its front. About 30% sit on a
far layer drawn first: smaller, slower, a little hazy, no blur. Rects
(9–15 pt), dots, diamonds, stars, twisted ribbon streamers whose ripple
runs along them, and the provider's real mark — the same bundled logo
the tiles, the panel and the ears draw, rastered to a template once per
burst and tinted per fleck. The colours are resolved once per burst in
eight steps of light, so a frame never mixes one; 60 fps at most.

**The card** (`ConfettiCard.swift`) has three runs. **Look**: a live
preview (the top middle of the screen at half size, with the notch over
it) that plays one burst for about two seconds after any pick or on
hover, then holds still; Try it (the focused session's colour, the same
one `jrbar://confetti` picks); **Origin** — Notch (the lip; the menu
bar's bottom centre on a screen without one), Icon (under JR-Bar's
menu-bar icon, only on its screen), Corners (two cannons crossing over
the middle, Raycast's look) or Rain (a curtain that fades in just under
the menu bar and never crosses it, the calmest); **Size** — Subtle, Standard or Big (about 90 / 180 / 300
pieces on a 1512 × 982 screen, scaled by each screen's area, 0.8–1.8×;
Big throws a second volley and a softer second pop); **Palette** —
Provider (base, a lighter step, a gold- or cyan-leaning accent, white,
gold, pale), Toys tint, Everyone working (each working provider's colour
and glyph, a glyph always in its own provider's colour), Party, Gold, Pastel, Mono (the tint alone); an older file's
Rainbow reads as Party; **Shapes** — Mixed, Streamers, Flecks, Glyphs,
Stars; **Landing** (below); **Seasonal** (off: on New Year, Valentine's,
Lunar New Year, Easter, Halloween and Christmas, that day's colours and
fleck, read off the Mac's calendar); and under **Adjust**, Amount
(density, 0.5–2× on top of the Size) and Hang time (0.7–1.5×: how slowly
pieces fall and how long they rest — never the pop or the spray); a
Settings search for either opens Adjust, once per search. The preview
redraws only when what it shows changes, not on every daemon document.
**When**: the triggers, and **Moment styles** (off: a milestone bursts
gold, big and from the corners; "All caught up" is a gentle rain).
**Manners**: the quiet switch and the held burst, Sound, and **Screens**
(every free screen, or the main one only).

**Landing.** Rest (the default) lands every piece on something real:
the first surface it is over at the moment it comes down to it. That is
the highest window top edge showing there (read once from the window
list — bounds only, no permission — through `OnScreenWindows`, shared
with the buddy). Every window in front counts, so a maximised window
hides the edges behind it, though it holds no pieces itself, and a
piece never lies past the end of an edge. Else it is the Dock's top,
only across the Dock (its tiles read from the Dock's accessibility list;
without Accessibility the Dock's top stands for the whole width), else
the bottom edge. A piece squash-bounces, eases flat onto its ledge,
lies about 1.2 s and fades; the window list is read again once a second,
and a piece whose window moved or closed fades early. Fall is a quick
shower off the bottom, fading over the last 12% of the screen and done
in about 4.3 s (it used to drizzle for 9.6 s); the slow pieces are
hurried, each to its own deadline, so the last ones trail off instead of
landing in a line. Fade dissolves pieces on their way down, between 35%
and 55% of the screen's height (one thrown up from the corners that
peaks lower dissolves over the same depth from its peak), with a little
shrink; a rising piece always shows in full. A Standard burst is gone
within 5 s in every landing on screens 900–1329 pt tall.

**Triggers** are judged by `ConfettiTriggerPolicy` in JRBarCore: a
session completing (`completed` events), any connected provider's confirmed
quota window resetting (`quota_reset`, on by default), selected providers'
resets when the main reset trigger is off, Codex's banked-credit balance growing, the last open ask
clearing, and Milestones (an Aquarium achievement or tank level, or the
daemon's odometer). Event triggers dedup on `event:<cursor or id>`
against the persisted `firedKeys` ring (64 deep); a `quota_reset` dedups
on `event:<event_id>` instead, the daemon's own fact id, which survives a
restart where a journal cursor does not. State edges are folded by
`ConfettiEdgeTracker`, whose first document only seeds the baseline. A
daemon reconnect reseeds it the same way, so the banked-credit and
all-clear edges never fire on what changed while the link was down.

The legacy `weeklyReset` choice seeds `quotaReset` on upgrade. Explicitly
disabled choices stay disabled. Settled reset IDs have a separate persisted
24-hour record, capped at 4096 entries, so completion events cannot evict
them while the daemon might replay a lost receipt. Cursor-free durable
reoffers carry `notify: false`; duplicates go directly to Confetti for a
receipt check without repeating other event effects.

Up to 64 held facts merge into one burst. Each keeps its own hold age and
is checked against the current trigger choices before playing. An expired
or overflowed fact stays replayable. Turning off its trigger closes it.

A reset is never lost quietly. The key is written only when the burst is
on screen or let go for good, never while the room is only holding it, so
a quit during a call leaves the reset owed. The daemon offers every
confirmed reset of the last 24 hours again on connect until the toy has
delivered or dropped it (a held or expired answer leaves it on offer), so
a reset missed while the app was away celebrates once, on connect. A reset
older than that (`eventFreshnessWindow`) is
history that a restart never re-fires. Every verdict — delivered
(`presented`, or `after_hold`), held (with the hush reason), dropped
(with the word: `toy_off`, `trigger_off`, `already_celebrated`, `stale`,
`no_lane`, `room_hushed`, `replaced`) or expired (`held_too_long`) — is one
line on the unified log's `confetti` category (`log show --info
--predicate 'subsystem == "devin.jrbar" AND category == "confetti"'`; the
line is at info level, so the system may not keep it) and in the app's
log tail, which is the lasting copy,
and goes back to the daemon as `reset_receipt`, which records it on the
event in `provider-reset-events.json`. That file stays small: finished
deliveries are trimmed to the newest 48, while a delivery still inside its
window and one the app has not closed are always kept, waiting
candidates are held to the newest 64, the file is held under about 96 KB
on write, and a file from an older build that outgrew the old 128 KB read cap is
read and trimmed rather than dropped. A reset the daemon saw late (the
source kept quoting the ended window, so the new window was noticed hours
after its boundary) is stamped when it is confirmed, so it still
celebrates, and so does a weekly refill smaller than 50 points: when the
old window had already ended on the daemon's clock, a new reading of 90 %
remaining or more counts once a second read, at least a minute later and
naming the same reset time, confirms it.
A burst no provider owns — All caught up, a completed event without one,
an unknown provider — wears the Toys tint (`burstTint`), never the
unknown-provider grey; a colour set in `colors.agent_colors` wins. From
outside, `jrbar confetti` (a daemon `confetti` event: the toy must be
on, one per 3 s; `--provider` or `--session` picks the colours, never
both, `--from-hook` reads the session from a Stop hook's JSON and never
fails the hook, `--why` says what earned it for History) and `jrbar://confetti?provider=|session=` (an explicit
ask, like Try it and the palette's Fire Confetti) both fire a burst.
`jrbar confetti` minds the room like a trigger; an explicit ask fires at
once on every screen the Screens pick allows, a fullscreen one included.

**Manners.** While JR-Bar is quiet, a Focus is on or a call has the mic
or camera, a burst is held and replayed smaller once the room clears (a
half-density replay, floored at a quarter, so it is smaller even at the
lowest Amount) or let go; anything held over 30 minutes is let go, and a
screen a fullscreen app owns is skipped (both only while the page's
quiet switch is on). The overlay is invisible to
screen capture and sharing. Reduce Motion gets one soft glow at the lip
(or the icon) and nothing moving. The optional pop and rustle is
synthesized once per pitch step (seven, ±6% in 2% steps), cached as WAVs in the caches folder and played
through `SoundPlayer.playSynthesized` on the app's one player (the event
sounds' own): Settings › Alerts & Sounds' volume, the
alert device when that's picked (on an alert-device player of its own,
so it plays beside a session's completion sound instead of cutting it
off), held while another app has the
microphone (when the Sounds page keeps quiet on calls), a touch higher or lower each burst (±6%), and panned toward
the icon when it fires from there. Its cost line in Settings › Advanced quotes the last
burst's measured frame time (an `os_signpost` interval wraps each draw).
Off by default; every key decodes tolerantly to its default.

Blurb: "A burst in the provider's colours when the moment earns it."

## Notch (island)

The notch island is JR-Bar's own Dynamic-Island-style capsule: a black
shape flush with the notch whose lip carries the working providers'
dots (plus amber for asks, red for failures) and a live count —
"3 working · 1 waiting" — breathing slowly while anything works.
Anything that comes out of the notch must feel like part of the notch,
so hover — or a click on the band — grows the island itself into the
card, Dynamic-Island style: solid black, contiguous with the notch,
corners from `NotchProfile`, top edge pinned while the bottom edge
travels. The card's content is the shared `NotchCardView` in its
`.island` style: focus header, live session rows in the panel's
precedence, media, battery, tray, timers, calendar, the providers'
headline usage meters when `showUsage` is on, and the Agent Overview
button; its width is the notch slot plus shoulders, clamped to
320–380 pt. The glass card — `NotchCardView` in a `NotchCardPanel`,
owned by `NotchCardPresenter` — is the fallback: it shows under the
band only while the toy is off or an external provider owns the notch,
driven by the band's peek and pin as before. There is never both: the
band's hover arms nothing while the island is drawn, and its
pin/dismiss route to the toy's expand and fold. The window
(`NotchIslandWindow`) is a non-activating panel at `statusBar` level,
under the Screen Bar's `statusBar + 2`, so the bar's tray and ears draw
over the island's notch-deep top. The tray ends at the bezel, so the
island's content may start right under the notch, and the LED strip
seats at the island's bottom edge. The strip's black housing climbs up
behind the island's bottom corners, so content keeps above that climb:
the notice sizes itself with `NotchIslandLayout.noticeSize(…,
underHousing:)` and centres above `NotchIslandLayout.housingClimb`
(`NotchToy.noticeClimb`), and the card reserves
`NotchCardView.islandBottomContentInset`. The bar's click-through
window never steals a hover. Screenshots and screen sharing show it like
any window, and Fold leaves it out of its own capture by name
(`FoldCapture.notchWindowIDs`). At rest its frame is exactly the drawn
shape, so nothing invisible swallows a menu-bar click; while it moves the
window is a stage around the shape for a fraction of a second
([docs/TOP-OF-SCREEN.md](TOP-OF-SCREEN.md), "Motion"). While Fold's
overlay is up, the island lets clicks fall through it.

"Render with" picks who owns the notch, Fold-style: **JR-Bar** draws
the island itself (settings: Show the island, Card on hover, Usage
meters), or an external app — **Alcove** (bundle
`com.henrikruscon.Alcove`, detected via `NSWorkspace`) or **Boring
Notch** (no pinnable bundle id — read off the app's own Info.plist in
/Applications or ~/Applications, the way `FoldToy.bendyURL` resolves
Bendy). Picking an external provider parks the island and opens the
app; the status chip tells the truth per provider — "rendering it"
only while it actually runs, "isn't installed" / "isn't running"
otherwise. The `screen_bar_follow_alcove` toggle and the capsule-width
fact live under the Alcove provider, where they're meaningful.
`NotchIsland` in JRBarCore owns the pure summary/meter/layout math;
`NotchIslandTests` covers it.

Three Alcove-parity behaviours ride the same window. **Event capsules**
(`capsuleNotifications`, per-kind switches in `capsuleKinds`): an
`ask_opened` / `completed` / `failed` / `quota_reset` event morphs the
island into a compact notice capsule — the kind's glyph and tint
(amber ask, green done, red failed, the provider's accent for a reset)
and one truncating "Claude · rename-the-fish needs you" line — for
~2.4 s, then the island settles back (an ask is the exception: it stays
until it is answered, opened or swiped away). `AlcoveEventPolicy` shapes the notice and
`AlcoveCapsuleQueue` owns the pipeline — one showing, at most one
waiting (newest wins), a 30 s cooldown per kind+session, a 1.2 s
minimum gap — all pure and covered by `AlcoveEventsTests`; the toy only
runs the timers. A capsule outranks a closed card, but while the card
is open its rows already tell the story, so events then earn nothing;
a hover during a capsule still lands its expand when it steps down.
A fifth kind, `charging`, is synthesized locally: `AlcovePowerMonitor`
watches the shared `AlcovePowerFeed`, which polls IOKit's power-source
list every 5 s (only while the island is shown and both capsule switches
are on) and `AlcovePower.notice` turns
a real transition — charger in, on battery, fully charged — into a
bolt-tinted "Power · Charging · 84%" capsule. The first poll is a
baseline and percent drift never speaks.
**Now Playing** (`mediaEnabled`): while a track is up, the idle capsule
carries the artwork, "Title — Artist" and three visualizer bars
(animated only while actually playing — dressing, not a spectrum), and
the card gains a transport row. Since macOS 15.4 `mediaremoted`
refuses unentitled readers, so the data path is a child process:
`/usr/bin/perl` (a platform binary with the now-playing entitlement)
loads the embedded `jrbar_mediaremote` dylib — built once and shipped
as bytes in `AlcoveMediaAdapterAsset.swift` — which calls MediaRemote
inside that process and streams JSON lines (`AlcoveMediaAdapter`).
If the helper can't run, the in-process MediaRemote bridge covers the
older releases where reads were never gated, and Music's own
`com.apple.Music.playerInfo` payload fills in wherever it posts. A
helper that dies or stays silent is restarted after 5, 30 and then 120
seconds and then left alone until Media is toggled or the island is
shown again; one that stayed up for a minute starts the count over, and
a parked island never holds a restart.
Transport commands go through `MRMediaRemoteSendCommand`, which was
never gated, and down the helper's stdin for good measure.
**Lyrics** (opt-in, from LRCLIB): a track's synced lyrics are looked up
once and remembered, and a song LRCLIB truly has none for is remembered
as having none. A lookup that could not be answered (offline, a timeout,
a 429 or a 5xx, or a page that is not LRCLIB's) is not remembered as no
lyrics: the next play, pause or seek after a two-minute cool-down asks
again.
**Swipes**: a horizontal two-finger swipe on the capsule is
next/previous while media shows (on the grown card it turns the page); a
downward swipe dismisses the capsule or folds the card, and on the plain
island it opens the card, while an upward swipe folds or dismisses —
all of it behind the "Pull & swipe gestures" switch, read off the hosting view's scroll phases,
normalised for the user's scroll-direction setting so it means the same
flick either way. Reduce Motion swaps the morph for a quiet crossfade;
a parked island holds no listener and runs no clock.

Blurb: "Who's working, up in the notch. Alcove or Boring Notch can
draw it instead."

## Seasonal touches

On a holiday the toys dress for it. **Seasonal touches** sits under the
toys on Settings › Utilities & Toys. It is off by default; turned on, every
holiday has its own switch, all on to start, so Hanukkah or Easter can be
turned off alone.

- **The sets.** Seventeen: New Year, Lunar New Year, Groundhog Day,
  Valentine's Day, St. Patrick's Day, Ramadan & Eid, Easter, Earth Day,
  Pride (all of June), Independence Day, Halloween, Día de los Muertos,
  Thanksgiving, Hanukkah (a candle more each night), Christmas, Kwanzaa (a
  candle a day) and Birthdays. Memorial Day, Veterans Day, Good Friday, Ash
  Wednesday, Yom Kippur, Ashura, MLK Day, Juneteenth, Election Day, Tax
  Day and daylight saving stay plain on purpose. When two fall on one day,
  a birthday wins, then a single day, then the shorter span.
- **Where they show.** Closed, a garland hangs from the Screen Bar's lit
  strip, in a click-through window of its own. The Screen Bar tells it
  when the strip moves or changes width (`ScreenBarLightFeed`), because an
  ear can grow inside a window that keeps its frame. The window is the
  strip's width and 10 points more at each end for the last lamps' glow,
  and the string runs from the centre of one rounded end cap to the other
  (`SeasonalGarlandSpan`, with the cap radius the band layer itself uses),
  every piece hung inside that span; the open card's strip finds the band under the card the way
  the band seats itself there (`ScreenBarGeometry.coupledBand`), so both
  stay aligned at any notch width or display. Open, the strip under the
  Now · Shelf · Agent Overview row carries the garland, with the set's
  centrepiece at the bottom right and a word when there is one ("Night 3",
  "Alex's birthday"). Both are overlays: the notch's sizes, shapes and
  motion don't change, and the release-parity tests are untouched. The
  tank plants one or two props on the sand and drifts a few slow
  particles (snow, leaves, petals, hearts, confetti, bats, stars, coins).
  The buddy wears the set's piece in place of its wardrobe for the day,
  seated like the beanie; on the crab a hat sits on the shell and a band
  with ears or boppers balances on its eye stalks. Settings shows the
  set's mark beside the Utilities & Toys header.
- **How it moves.** The garland keeps time with the Screen Bar. The feed
  hands over the programme the bar plays, and `SeasonalRhythm` works out
  each lamp's brightness (quick to warm, slow to cool) and each piece's
  swing, like a pendulum the light pushes. Core Animation plays the result
  from the programme's own start, so nothing in the app ticks. Under Reduce
  Motion, in Low Power Mode, out of sight, or under a steady light it holds
  still. A dark bar leaves the garland softly lit.
- **Dates.** From the person's calendars when they list the day: the
  holiday calendars (any calendar named for holidays) and Birthdays, read
  through the app's one EventKit store (`ShelfCalendarReader`), the same
  one the notch's glance, its meeting heads-up and the Dock's calendar
  preview read, under the same Calendar grant. Seasonal touches never asks for it. Any holiday the calendars
  don't list, and all of them while access is off, follow JR-Bar's own
  rules: the Easter computus, Foundation's Hebrew, Umm al-Qura and
  Chinese calendars for Hanukkah, Ramadan and Eid, and Lunar New Year,
  and fixed dates otherwise (Thanksgiving, Independence Day and Groundhog
  Day follow the region). Settings says which.
- **Birthdays.** Everyone, the person included, is picked from the
  Birthdays calendar's list in Settings: the person's own birthday shows
  there when it's on their contact card, and they tag it like anyone
  else's. Only tagged people count, and names stay on this Mac. JR-Bar
  doesn't read Contacts and never asks for it; the list comes from the
  same Calendar read.
- **Cost.** Off, nothing listens and nothing is read. On, one read, then
  again only on `NSCalendarDayChanged` or `EKEventStoreChanged`; switching
  a holiday or a person recomputes from what was read. Drawings are still
  except the tank's particles, which ride its live pass on a clock that
  holds under Reduce Motion and while resting on battery, and stop with
  the pass when the window is covered.

## Copy

Every string on the page is in Jonathan's voice (see the jr-writing
skill): plain, short, a bit informal, `&` is fine, no em dashes in new
copy (a few older card strings still carry them), no marketing words. Examples:

- Page intro: "Stuff that's just fun. None of it touches your agents or
  your usage, & every bit of it can be turned off."
- Fold blurb: "Your desktop folds into the screen as the lid comes
  down."
- Aquarium blurb: "Every session is a fish. Asks come up for air."
- Notch Buddy blurb: "A little guy in the notch who lives by what your
  agents are doing."
- Confetti blurb: "A burst in the provider's colours when the moment
  earns it."
- Notch blurb: "Who's working, up in the notch. Alcove or Boring Notch
  can draw it instead."

## Tests

- `ToysState` decode/encode round trip and tolerant decode
  (`JRBarCoreTests/ToysStateTests.swift`). `BuddyCharacter` raw values
  decode and stay stable, unknown names resolve to Dot
  (`JRBarCoreTests/BuddyCharacterTests.swift`); the roster's pose render
  proof writes PNGs to `/tmp/buddy-proof`
  (`JRBarAppTests/BuddyRenderProofTests.swift`). The roaming half is
  pure and pinned too: `BuddyFocus` picks the watched session and
  `BuddyPlacement` owns the drag threshold, dangle tilt, screen clamp
  and dock-snap (`JRBarCoreTests/BuddyPresenceTests.swift`); the free
  spot's persist, tuck/wake, menu contents and drag bookkeeping live in
  `JRBarAppTests/BuddyRoamingTests.swift`. The walk's path, cadence and
  per-frame motion (no more than a step a frame across a leg change or a
  re-plan) are `JRBarAppTests/BuddyStrollTests.swift`; the eased turn,
  the mood handoff, the parts each body shapes by mood, the dangle's
  lag, the carry's lift and a wake mid duck-out are
  `JRBarAppTests/BuddyTurnTests.swift` (≤ 2° of lean and ≤ 0.2 of eye
  travel per 1/60 s frame through a reversal; ≤ 2 pt a frame at 3× for
  the rest); the frame budget, falling asleep's full-rate beat included,
  is `JRBarAppTests/BuddyPacingTests.swift`.
- Fold math: `deltaRadians(angle:reference:)` clamps, pause predicate on
  each safety input (pure functions in `JRBarCore/FoldMath.swift`, tests
  in `FoldMathTests.swift`). The Duo: `FoldDuoModelTests` (identity at
  rest, pinned hinge row, the observer round trip at 100/90/75/60°,
  79.4 % top-row width at 70°, the wipe, the page's front and shading,
  the end fade, the classic switch, blackout and the reopen's release),
  `FoldMotionTests` (recorded-style 10 Hz traces replayed on an injected
  clock: 5, 20 and 90°/s closes for ripple, lag and plateaus, an
  open-close-open reversal, stops, a parked lid's flicker and its rest,
  the spring, the gate ease and the entry fade) and `FoldDrawClockTests`
  (no display link while the lid rests, one link per gesture, the draw
  gate that owes a frame instead of dropping it),
  `FoldRendererTests` (GPU: identity at rest, a front that softens from
  the hinge outward, a glass that only darkens toward its top with the
  hinge row bright, the hinge band lit at 47°, the classic look behind
  its switch, the pyramid read against a Gaussian, the blackout) and `FoldRenderProofTests` (the seated eye's Dock and window
  corner hold within 2 px from 110° to 75°; `JRBAR_RENDER_PROOF=1` writes
  `fold-duo-strip.png`, `fold-room-strip.png`, and the motion strips
  `fold-duo-slow-close-strip.png`, `fold-duo-entry-strip.png`,
  `fold-duo-reopen-strip.png` and `fold-duo-reopen-settle-strip.png`).
- Confetti: the trigger policy and edge tracker
  (`JRBarCoreTests/ConfettiTriggerPolicyTests.swift`), the toy's verdicts,
  holds and receipts (`ConfettiToyTests.swift`, `ConfettiRoomTests.swift`,
  `ConfettiDaemonEventsTests.swift`), and the burst's 5 s bound
  (`ConfettiEmitterTests.swift`), all in `JRBarAppTests`. The notch island
  is `NotchIslandTests`, `AlcoveEventsTests` and `AlcoveQuietHoldTests`
  in `JRBarCoreTests`, with `NotchCapsuleTests` and `AlcovePowerFeedTests`
  in `JRBarAppTests`.
- Aquarium: session → fish state reducer (`AquariumModel.swift` in
  JRBarCore, pure), tests for ask/failed/completed transitions.
