// Core constructs display facts too. Keep wording below the UI dependency.
@_exported import JRBarCore

public enum SettingsWords {
    public static let serviceOffline = "JR-Bar’s background service isn’t running. Your settings are saved."
    public static let settingsLoading = "Waiting for settings."
    public static let restart = "Restart"
    public static let updatesUnavailable = "Updates are off in this build."
}

// Utility and toy settings cards.
public extension SettingsWords {
    static let moreOptions = "More options"
    static let usesNothingWhileOff = "Uses nothing while off."
    static let hideMenuBarItems = "Hide menu bar items"
    static let dockPreviews = "Dock previews"
    static let menuBarDragHelp = "Hold ⌘ and drag an item to the left of the JR-Bar icon to hide it."
}

// U5 utility and toy card labels.
public extension SettingsWords {
    static let hideItemsInPlace = "Hide items where they are"
    static let hiddenItemBackground = "Hidden area background"
    static let reopenMenuBarApps = "Quit and reopen menu bar apps"
    static let hiddenItemsListPosition = "Open " + SurfaceWords.hiddenItemsList + " at"
}
