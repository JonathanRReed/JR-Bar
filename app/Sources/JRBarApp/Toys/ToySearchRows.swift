import JRBarCore
import JRBarUI
import Foundation

/// One titled row inside a toy or utility card that Settings search can
/// land on: "synced lyrics" opens the Notch card, scrolls to it and
/// lights it. `keywords` are words a person might type that the title
/// does not carry.
struct ToySearchRow: Hashable, Sendable {
    let title: String
    let keywords: [String]
    let moreOptions: Bool
    /// The title of the switch in the same card that has to be on before
    /// this row is drawn, for a row the card shows only conditionally. A
    /// search that lands on the card then says why the row is not there
    /// yet, instead of leading to nothing.
    let needs: String?

    init(_ title: String, keywords: [String] = [], needs: String? = nil, moreOptions: Bool = true) {
        self.title = title
        self.keywords = keywords
        self.needs = needs
        self.moreOptions = moreOptions
    }

    /// The line a search result carries for a conditional row.
    var hint: String? {
        needs.map { "Shown once “\($0)” is on." }
    }
}

/// The rows each card's controls draw, by toy id. A card builds its
/// rows only when it is open, so they are listed here rather than
/// discovered; every title is the exact `SettingLabel` title its
/// control draws, and a source-pinning test fails the moment one is
/// renamed or removed, so a search can never lead to a row that is
/// gone.
enum ToySearchCatalog {
    static let rows: [String: [ToySearchRow]] = [
        "notch": [
            ToySearchRow("App for the notch", keywords: ["Use another app", "Render with", "alcove", "boring notch"], moreOptions: false),
            ToySearchRow("Show the island", keywords: ["dynamic island"]),
            ToySearchRow("Simulate notch", keywords: ["external display", "no notch"]),
            ToySearchRow("Open on hover", keywords: ["Card on hover", "hover", "peek"], moreOptions: false),
            ToySearchRow("Haptic tick", keywords: ["trackpad", "haptics"]),
            ToySearchRow("Pull & swipe gestures", keywords: ["gesture", "pinch", "pull down"]),
            ToySearchRow("Usage meters", keywords: ["quota", "limits"]),
            ToySearchRow("Event capsules", keywords: ["notice", "live activity"]),
            ToySearchRow("Ask capsules", keywords: ["asks", "questions"], needs: "Event capsules"),
            ToySearchRow("Completion capsules", keywords: ["finished", "done"], needs: "Event capsules"),
            ToySearchRow("Failure capsules", keywords: ["errors"], needs: "Event capsules"),
            ToySearchRow("Quota reset capsules", keywords: ["refill"], needs: "Event capsules"),
            ToySearchRow("Power capsules", keywords: ["charger", "battery"], needs: "Event capsules"),
            ToySearchRow("Hold news while quiet", keywords: ["focus", "digest"], needs: "Event capsules"),
            ToySearchRow("Mic & camera indicators", keywords: ["privacy", "microphone", "camera"]),
            ToySearchRow("Now Playing", keywords: ["music", "media", "spotify", "apple music"]),
            ToySearchRow("Audio visualizer (reacts to what's playing)",
                         keywords: ["equalizer", "bars", "spectrum"], needs: "Now Playing"),
            ToySearchRow("Synced lyrics", keywords: ["lyrics", "lrclib", "karaoke"], needs: "Now Playing"),
            ToySearchRow("Volume & brightness capsules", keywords: ["hud", "osd", "volume", "brightness"]),
            ToySearchRow("Replace the system volume & brightness overlay", keywords: ["hud", "osd"], needs: "Volume & brightness capsules"),
            ToySearchRow("Timers flash the lights", keywords: ["timer", "sidepulse"]),
            ToySearchRow("Shake to summon the shelf", keywords: ["drag", "drop", "files", "shelf"], needs: "Shelf"),
            ToySearchRow("System alerts", keywords: ["bluetooth", "caps lock", "focus"]),
            ToySearchRow("Capsule tick", keywords: ["sound", "click"]),
            ToySearchRow("Calendar", keywords: ["events", "agenda"]),
            ToySearchRow("Meeting heads-up", keywords: ["zoom", "meet", "join"], needs: "Calendar"),
            ToySearchRow("Reminders", keywords: ["todo", "tasks"]),
            ToySearchRow("Mirror", keywords: ["camera", "webcam"]),
            ToySearchRow("Open after", keywords: ["hover delay", "delay", "debounce"], needs: "Open on hover"),
            ToySearchRow("Display", keywords: ["screen", "monitor", "external display", "pointer"]),
            ToySearchRow("Shelf", keywords: ["file tray", "drop", "disable shelf"], moreOptions: false),
            ToySearchRow("Dragging a file out", keywords: ["copy", "move", "drag out"], needs: "Shelf"),
            ToySearchRow("Remove after dragging out", keywords: ["drag out", "auto remove"], needs: "Shelf"),
            ToySearchRow("Newest first", keywords: ["order", "reverse"], needs: "Shelf"),
            ToySearchRow("Shake sensitivity", keywords: ["shake", "gesture"], needs: "Shake to summon the shelf"),
            ToySearchRow("Never summon over", keywords: ["exclude", "apps", "shake"], needs: "Shake to summon the shelf"),
            ToySearchRow("Step aside for other shelf apps", keywords: ["dropover", "yoink", "dropzone"], needs: "Shake to summon the shelf"),
            ToySearchRow("Hold for", needs: "Volume & brightness capsules"),
        ],
        "notch-buddy": [
            ToySearchRow("Character", keywords: ["pet", "mascot"], moreOptions: false),
            ToySearchRow("Mini", keywords: ["dot", "small"]),
            ToySearchRow("Wear the Screen Bar's colour", keywords: ["color", "tint"]),
            ToySearchRow("Name", keywords: ["rename"], moreOptions: false),
            ToySearchRow("Size", keywords: ["bigger", "smaller"], moreOptions: false),
            ToySearchRow("Caption on hover", keywords: ["name tag", "label", "caption"]),
            ToySearchRow("Take walks", keywords: ["walkabout", "stroll", "wander"]),
            ToySearchRow("Time between walks", keywords: ["walk", "stroll", "frequency", "how often"]),
            ToySearchRow("Treat"),
            ToySearchRow("Position"),
        ],
        "confetti": [
            ToySearchRow("Quota resets", keywords: ["trigger", "weekly", "daily", "monthly"], moreOptions: false),
            ToySearchRow("Include 5-hour resets", keywords: ["short", "session", "window"], needs: "Quota resets", moreOptions: false),
            ToySearchRow("A run finishes", keywords: ["Session completed", "trigger", "done"], moreOptions: false),
            ToySearchRow("All caught up", keywords: ["trigger", "asks"]),
            ToySearchRow("Codex banked credits", keywords: ["trigger"]),
            ToySearchRow("Milestones", keywords: ["trigger", "achievement"]),
            ToySearchRow("Quiet the toys during Focus, quiet hours and calls",
                         keywords: ["hush", "focus", "do not disturb", "meeting"]),
            ToySearchRow("A held burst", keywords: ["later"], needs: "Quiet the toys during Focus, quiet hours and calls"),
            ToySearchRow("Sound", keywords: ["pop", "audio"]),
            ToySearchRow("Landing", keywords: ["pile", "floor", "rest", "fall", "fade"]),
            ToySearchRow("Palette", keywords: ["colors", "colours", "party", "gold", "pastel", "rainbow"]),
            ToySearchRow("Shapes", keywords: ["pieces", "glyphs", "stars", "streamers"]),
            ToySearchRow("From", keywords: ["Origin", "notch", "corners", "rain", "icon", "cannon"], moreOptions: false),
            ToySearchRow("Size", keywords: ["intensity", "big", "subtle"]),
            ToySearchRow("Amount", keywords: ["density", "pieces", "count"], moreOptions: false),
            ToySearchRow("Hang time", keywords: ["duration", "length", "slow"]),
            ToySearchRow("Screens", keywords: ["displays", "monitor", "main screen"]),
            ToySearchRow("Seasonal", keywords: ["holiday", "christmas", "halloween", "new year"]),
            ToySearchRow("Moment styles", keywords: ["milestone", "gold", "all caught up"]),
            ToySearchRow("Try it"),
        ],
        "aquarium": [
            ToySearchRow("In the tank", keywords: ["fish", "sessions"]),
            ToySearchRow("Look", keywords: ["theme", "water", "floor", "back wall", "classic", "arcade"]),
            ToySearchRow("Motion", keywords: ["live", "still", "pause", "animation", "freeze"], moreOptions: false),
            ToySearchRow("Rest on battery", keywords: ["battery", "power", "laptop", "energy", "charger"], moreOptions: false),
            ToySearchRow("Labels", keywords: ["names", "fish", "show labels", "hover"]),
            ToySearchRow("Day & night", keywords: ["dark", "light", "time of day", "appearance"]),
            ToySearchRow("Sound", keywords: ["plop", "audio", "clink"]),
            ToySearchRow("Swim pace", keywords: ["calm", "lively", "turn", "busy"]),
            ToySearchRow("Fish size", keywords: ["bigger", "smaller", "scale"]),
            ToySearchRow("Swimming speed", keywords: ["faster", "slower", "tempo"]),
            ToySearchRow("Fish at once", keywords: ["how many", "count", "limit", "cap"]),
            ToySearchRow("Raised fish stay", keywords: ["residents", "keep"]),
            ToySearchRow("Plankton", keywords: ["density", "motes"]),
            ToySearchRow("Bubbles", keywords: ["density", "bubbulator"]),
            ToySearchRow("Scenery", keywords: ["decor", "kelp", "rocks", "density"]),
            ToySearchRow("Visitors", keywords: ["whale", "diver", "submarine", "alien"]),
            ToySearchRow("Fill screen", keywords: ["full screen"]),
            ToySearchRow("Live wallpaper", keywords: ["desktop", "background"]),
            ToySearchRow("Screensaver", keywords: ["idle"]),
            ToySearchRow("Clock on the screensaver", keywords: ["time", "date"]),
        ],
        "fold": [
            ToySearchRow("Look", keywords: ["duo", "iphone", "room", "style"], moreOptions: false),
            ToySearchRow("Render with", keywords: ["bendy", "lid plane"]),
            ToySearchRow("Fold from", keywords: ["angle"], moreOptions: false),
            ToySearchRow("Starts folding at", keywords: ["angle", "lid"], moreOptions: false),
            ToySearchRow("Perspective", keywords: ["taper", "tilt"]),
            ToySearchRow("Shade", keywords: ["dark"]),
            ToySearchRow("Blur", keywords: ["focus", "depth"]),
            ToySearchRow("Frost", keywords: ["milky", "cover", "room"]),
            ToySearchRow("Hold picture in place", keywords: ["parallax", "hold", "still"]),
            ToySearchRow("Goes dark over", keywords: ["fade", "darken", "black", "duo"]),
            ToySearchRow("Jitter", keywords: ["wobble", "sensor"]),
            ToySearchRow("Release when parked", keywords: ["timeout"]),
            ToySearchRow("Click on return", keywords: ["sound", "tink"]),
            ToySearchRow("Hinge voice", keywords: ["creak", "sound"]),
            ToySearchRow("Simulate a fold", keywords: ["preview", "test"]),
            ToySearchRow("Lid angle", keywords: ["hinge", "sensor"], moreOptions: false),
            ToySearchRow("Wallpaper without Screen Recording", keywords: ["permission"]),
        ],
        "menuBar": [
            ToySearchRow("Menu bar manager", keywords: ["Use another app", "Render with", "bartender", "ice", "hidden bar"], moreOptions: false),
            ToySearchRow("Show on hover", keywords: ["Hover the blank stretch", "reveal", "hover"], moreOptions: false),
            ToySearchRow("Show on click", keywords: ["Click the blank stretch", "reveal", "click"], moreOptions: false),
            ToySearchRow("Scroll over the bar", keywords: ["reveal", "scroll", "swipe"]),
            ToySearchRow("Delay after clicking or scrolling", keywords: ["Click and scroll delay", "hide", "delay", "tuck away after"]),
            ToySearchRow("Show after hovering", keywords: ["hover", "entry", "delay"], needs: "Show on hover"),
            ToySearchRow("Hide after leaving", keywords: ["hover", "exit", "delay"], needs: "Show on hover"),
            ToySearchRow("Show hidden items in", keywords: ["Reveal style", "inline", "item bar"]),
            ToySearchRow("Only show hidden items when opened", keywords: ["Hide shown items while revealing", "swap"]),
            ToySearchRow(SurfaceWords.hiddenItemsList, keywords: ["Hidden items as tiles", "item bar", "strip", "search", "filter", "clear filter", "keyboard search"]),
            ToySearchRow("Keep items out of the notch", keywords: ["notch"]),
            ToySearchRow("Hide items under app menus", keywords: ["crowded"]),
            ToySearchRow("Tint the whole bar", keywords: ["underlay", "colour", "color"]),
            ToySearchRow("Item spacing", keywords: ["gap", "padding"], moreOptions: false),
            ToySearchRow("Profiles", keywords: ["layout", "preset"]),
            ToySearchRow(SurfaceWords.palette, keywords: ["Command bar", "palette", "cmd shift k"]),
            ToySearchRow("Keyboard shortcuts", keywords: ["Hotkeys", "shortcut", "keys", "chord", "shortcuts page"]),
            ToySearchRow("Rules", keywords: ["automation", "trigger", "keep awake", "amphetamine"]),
            ToySearchRow(SettingsWords.hiddenItemBackground, keywords: ["Cover material", "blur", "glass"]),
            ToySearchRow(SettingsWords.hiddenItemsListPosition, keywords: ["Item Bar opens at", "pointer", "cursor"]),
            ToySearchRow(SettingsWords.reopenMenuBarApps, keywords: ["Relaunch menu bar apps", "spacing", "restart"]),
            ToySearchRow("Hide again after", keywords: ["Tuck away", "hide", "timer", "switch apps", "focus", "click elsewhere", "rehide"], moreOptions: false),
            ToySearchRow("Show items when they update", keywords: ["Show for updates"]),
            ToySearchRow("Profile at this desk"),
            ToySearchRow("Profile per display"),
            ToySearchRow(SettingsWords.hideWithSwitches, keywords: ["system settings", "allow in the menu bar", "icons"], moreOptions: false),
            ToySearchRow(SettingsWords.hideItemsInPlace, keywords: ["Cover in place"]),
            ToySearchRow("Search name", keywords: ["alias", "rename", "item bar", "find icon"]),
            ToySearchRow("Tint hidden areas", keywords: ["Tint the cover"]),
            ToySearchRow("Rounded ends"),
            ToySearchRow("Edge separators"),
            ToySearchRow("Custom spacing"),
            ToySearchRow("While a condition holds", keywords: ["While…"]),
            ToySearchRow("Hiding items"),
            ToySearchRow("What JR-Bar sees", keywords: ["diagnostics", "inventory"]),
        ],
        "dock": [
            ToySearchRow("Preview app", keywords: ["Use another app", "Render with", "dockdoor", "activedock"], moreOptions: false),
            ToySearchRow("Hover previews", keywords: ["window previews", "thumbnails", "folder", "files", "finder", "folder access", "retry"], moreOptions: false),
            ToySearchRow("Open previews on", keywords: ["option", "middle click"]),
            ToySearchRow("Show after", keywords: ["delay"]),
            ToySearchRow("Switcher spacing", keywords: ["margin", "compact", "tight", "roomy", "air"]),
            ToySearchRow("Distance from the Dock", keywords: ["gap", "buffer", "offset", "air"]),
            ToySearchRow("Cover the Dock's name label", keywords: ["label", "tooltip", "bubble", "app name"]),
            ToySearchRow("Fine switcher spacing", keywords: ["switcher", "padding", "scale"]),
            ToySearchRow("Scroll on an icon", keywords: ["scroll", "hide app"]),
            ToySearchRow("Click the front app's icon to minimize", keywords: ["minimise", "taskbar"]),
            ToySearchRow("Window thumbnails", keywords: ["capture", "screen recording"]),
            ToySearchRow("Live card under the pointer", keywords: ["live", "video"]),
            ToySearchRow("Preview size", keywords: ["small", "medium", "large", "bigger", "widgets", "padding", "per app", "override"], moreOptions: false),
            ToySearchRow("Cards take each window's shape", keywords: ["aspect", "letterbox", "portrait", "fill"]),
            ToySearchRow("Capture every window", keywords: ["spaces", "minimized"]),
            ToySearchRow("Only windows on this display", keywords: ["multiple displays"]),
            ToySearchRow("Switcher", keywords: ["alt tab", "option tab"]),
            ToySearchRow("⌥⇥ window switcher", keywords: ["alt tab", "option tab", "windows"], moreOptions: false),
            ToySearchRow("⌘⇥ app switcher", keywords: ["command tab", "cmd tab", "apps"]),
            ToySearchRow("Window order", keywords: ["sort", "recent", "group by app", "alt tab"]),
            ToySearchRow("Apps with no windows", keywords: ["windowless", "hidden apps", "alt tab"]),
            ToySearchRow("Card faces", keywords: ["thumbnails", "icons", "style", "alt tab"]),
            ToySearchRow("Never preview", keywords: ["exclude", "ignore"], moreOptions: false),
            ToySearchRow("Calendar preview", keywords: ["calendar", "events", "widget", "size", "default", "small", "medium", "large"]),
            ToySearchRow("Calendar view", keywords: ["calendar", "list", "month"]),
            ToySearchRow("Music player", keywords: ["music", "playback", "widget", "size", "default", "small", "medium", "large"]),
            ToySearchRow("Full Music controls", keywords: ["music", "automation", "allow", "shuffle", "repeat", "volume", "love"]),
            ToySearchRow("Reminders preview", keywords: ["reminders", "tasks", "access", "allow", "size", "default", "small", "medium", "large"]),
            ToySearchRow("Shortcuts preview", keywords: ["shortcuts", "run", "size", "default", "small", "medium", "large"]),
            ToySearchRow("Other media previews", keywords: ["media", "spotify", "player", "size", "default", "small", "medium", "large"]),
            ToySearchRow("Folder pops", keywords: ["folder", "files", "finder", "browse"]),
            ToySearchRow("Never switch to", keywords: ["switcher", "exclude", "ignore"], moreOptions: false),
            ToySearchRow("Hold the Dock out", keywords: ["autohide", "hold", "open"]),
            ToySearchRow("List past N windows", keywords: ["compact", "list", "limit", "captures"]),
            ToySearchRow("⌥⇥ lists this display only", keywords: ["switcher", "screen", "display"]),
            ToySearchRow("Remembered picks", keywords: ["forget", "type ahead", "learned", "history", "picks"]),
            ToySearchRow("⌥` previews the front app"),
        ],
        "agents": [
            ToySearchRow("Alert rules", keywords: ["loud", "quiet", "per agent"], moreOptions: false),
            ToySearchRow("Quiet while you watch", keywords: ["mute", "focused"]),
            ToySearchRow("Sessions", keywords: ["overview", "roster", "open"]),
        ],
    ]
}

extension Toy {
    var searchRows: [ToySearchRow] { ToySearchCatalog.rows[id] ?? [] }
}
