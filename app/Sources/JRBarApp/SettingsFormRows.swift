import JRBarCore

struct SettingsFormField: Sendable {
    let search: SettingsSearchEntry
    let path: String
    var title: String { search.title }
}

/// Descriptions used by the Settings controls and the search index.
enum SettingsFormRows {
    nonisolated static let keepRunning = SettingsSearchEntry(.general, "Startup", "Keep JR-Bar running", keywords: ["Open at login", "Launch at login", "Reopen after a crash"])
    nonisolated static let menuBarIcon = SettingsSearchEntry(.general, "Menu bar", "Menu bar icon", subtitle: "What the status item shows.", keywords: ["meter order", "reorder providers", "bar positions"])
    nonisolated static let checkNow = SettingsSearchEntry(.general, "Software Update", "Check Now", keywords: ["version", "check for updates"])
    nonisolated static let checkAutomatically = SettingsSearchEntry(.general, "Software Update", "Check automatically", keywords: ["Automatically check for updates"])
    nonisolated static let updateChannel = SettingsSearchEntry(.general, "Release channel", "Update channel", subtitle: "Stable gets finished releases. Beta gets early builds first. Kept on this Mac.")
    nonisolated static let whatsNew = SettingsSearchEntry(.general, "Updates", SurfaceWords.whatsNew + "…")
    nonisolated static let keepTheMacAwake = SettingsFormField(search: SettingsSearchEntry(.general, "While agents work", "Keep the Mac awake", subtitle: KeepAwakeReading.agentSleepHelp, keywords: ["keep mac awake", "Keep the Mac awake for agents"]), path: "agent_keep_awake_enabled")
    nonisolated static let withTheLidClosed = SettingsFormField(search: SettingsSearchEntry(.general, "While agents work", "With the lid closed", keywords: ["Lid closed"]), path: "closed_lid_awake_policy")
    nonisolated static let showThePanel = SettingsSearchEntry(.shortcuts, "JR-Bar", "Show the panel", subtitle: "The global key that summons the panel.",
              keywords: ["hotkey", "panel hotkey", "chord", "summon"])
    nonisolated static let openTheShelf = SettingsSearchEntry(.shortcuts, "JR-Bar", "Open the shelf", subtitle: "The global key that opens the shelf; a second press folds it.",
              keywords: ["hotkey", "shelf hotkey", "chord", "shelf"])
    nonisolated static let commandPalette = SettingsSearchEntry(.notch, "", SurfaceWords.palette, keywords: ["command bar", "hotkey", "keyboard shortcut"])
    nonisolated static let studioShortcut = SettingsSearchEntry(.shortcuts, "JR-Bar", "Studio shortcut", keywords: ["open studio", "hotkey"])
    nonisolated static let alertMeForSubAgentAsks = SettingsFormField(search: SettingsSearchEntry(.agents, "Asks", "Alert me for sub-agent asks", subtitle: SubagentAsksCopy.subtitle, keywords: ["Sub-agent asks"]), path: "subagent_asks_alert")
    nonisolated static let demoAsk = SettingsSearchEntry(.agents, "Asks", "Demo ask", subtitle: "A demo ask with Approve and Deny that answer nothing, so you can see where asks appear.",
              keywords: ["demo", "try it", "sample", "example", "fake", "test ask", "Try an ask"])
    nonisolated static let keepTokenHistory = SettingsFormField(search: SettingsSearchEntry(.usage, "Usage", "Keep token history", keywords: ["Token history"]), path: "token_history_enabled")
    nonisolated static let checkForAgentUpdates = SettingsFormField(search: SettingsSearchEntry(.agents, "Updates", "Check for agent updates", subtitle: ProviderUpdateChecksCopy.subtitle,
              keywords: ["update", "upgrade", "version", "available", "npm", "registry", "network"]), path: "provider_update_checks_enabled")
    nonisolated static let mayBeStaleAfter = SettingsFormField(search: SettingsSearchEntry(.agents, "Ask lifetime", "May be stale after", subtitle: AskLifetimeCopy.staleSubtitle,
              keywords: ["ask", "old", "stale", "hours"]), path: "ask_stale_after_hours")
    nonisolated static let expireUnansweredAfter = SettingsFormField(search: SettingsSearchEntry(.agents, "Ask lifetime", "Expire unanswered after", subtitle: AskLifetimeCopy.expireSubtitle,
              keywords: ["ask", "archive", "history", "days"]), path: "ask_expire_after_days")
    nonisolated static let leadWith = SettingsFormField(search: SettingsSearchEntry(.usage, "Display", "Lead with"), path: "usage_display_mode")
    nonisolated static let runOutTime = SettingsFormField(search: SettingsSearchEntry(.usage, "Usage", "Run-out time", keywords: ["forecast", "time left", "clock"]), path: "usage_run_out_style")
    nonisolated static let graphProviders = SettingsSearchEntry(.usage, "Usage", "Graph providers")
    nonisolated static let graphRange = SettingsFormField(search: SettingsSearchEntry(.usage, "Display", "Graph range"), path: "usage_graph_days")
    nonisolated static let claudePlanLimits = SettingsSearchEntry(.usage, "Usage", "Read Claude's plan limits", subtitle: "Reads your subscription's official 5-hour and 7-day windows from Anthropic. Off until you opt in.", keywords: ["Read plan limits"])
    nonisolated static let usageCenter = SettingsSearchEntry(.usage, SurfaceWords.usageCenter, SurfaceWords.usageCenter, subtitle: "See provider history, token counts, cost and pace.",
              keywords: ["graphs", "dashboard", "history", "tokens", "cost", "pace"])
    nonisolated static let watch = SettingsSearchEntry(.agents, "Providers", "Watch", keywords: ["Track"])
    nonisolated static let openSessionsIn = SettingsSearchEntry(.agents, "Providers", "Open sessions in", subtitle: "What a click on that agent's session opens: its app, Terminal or VS Code.",
              keywords: ["open session", "terminal", "vscode", "app", "click", "Clicks Open"])
    nonisolated static let removeHook = SettingsSearchEntry(.agents, "Providers", "Remove Hook", keywords: ["remove hooks", "uninstall", "delete", "hook", "Remove integration"], hint: "Open a provider's settings.")
    nonisolated static let showInMenuBar = SettingsSearchEntry(.agents, "Providers", "Show in menu bar", keywords: ["menu bar meters", "meter", "icon", "Menu bar"])
    nonisolated static let showInPanel = SettingsSearchEntry(.agents, "Providers", "Show in panel", keywords: ["Panel"])
    nonisolated static let alertStyle = SettingsSearchEntry(.notifications, "Alerts", "Alert style", subtitle: "Quiet, Balanced or Loud: the finish banner, the quota alerts and how far an ignored ask escalates, set together.", keywords: ["Alerts profile"])
    nonisolated static let bannerWhenARunFinishes = SettingsFormField(search: SettingsSearchEntry(.notifications, "Completion", "Banner when a run finishes", subtitle: "A macOS banner when a main session finishes; needs the system notification permission.", keywords: ["Notification banner"]), path: "completion_notification_enabled")
    nonisolated static let lightSweepWhenARunFinishes = SettingsFormField(search: SettingsSearchEntry(.notifications, "Completion", "When a run finishes", keywords: ["Completion sweep", "Light sweep when a run finishes", "Confetti on completion"]), path: "completion_sweep_enabled")
    nonisolated static let whileQuiet = SettingsFormField(search: SettingsSearchEntry(.notifications, "Quiet hours", "While quiet"), path: "dnd_schedule_mode")
    nonisolated static let dimTo = SettingsFormField(search: SettingsSearchEntry(.notifications, "Quiet hours", "Dim to"), path: "dnd_dim_fraction")
    nonisolated static let from = SettingsSearchEntry(.notifications, "Quiet hours", "From")
    nonisolated static let quietHours = SettingsFormField(search: SettingsSearchEntry(.notifications, "Quiet hours", "Quiet hours", subtitle: "Use the schedule set in Advanced.", keywords: ["Schedule"]), path: "dnd_schedule_enabled")
    nonisolated static let bannerWhenASessionGoesQuiet = SettingsFormField(search: SettingsSearchEntry(.notifications, "Silent sessions", "Banner when a session goes quiet", subtitle: "One banner for each quiet stretch, a local notification only. Off unless you turn it on; the Loud profile does."), path: "silent_session_banner_enabled")
    nonisolated static let loudestStage = SettingsFormField(search: SettingsSearchEntry(.notifications, "Escalation", "Loudest stage", subtitle: "How far an ignored ask may escalate."), path: "escalation_tier")
    nonisolated static let rampAfter = SettingsFormField(search: SettingsSearchEntry(.notifications, "Escalation", "Ramp after"), path: "escalation_ramp_seconds")
    nonisolated static let menuBarAfter = SettingsFormField(search: SettingsSearchEntry(.notifications, "Escalation", "Menu bar after"), path: "escalation_menu_bar_seconds")
    nonisolated static let finalStageAfter = SettingsFormField(search: SettingsSearchEntry(.notifications, "Escalation", "Final stage after"), path: "escalation_final_seconds")
    nonisolated static let alertBurst = SettingsFormField(search: SettingsSearchEntry(.notifications, "Escalation", "Alert burst", subtitle: "Repetitions a courtesy signal gets before it settles; critical signals ignore this."), path: "alert_burst")
    nonisolated static let followFocus = SettingsFormField(search: SettingsSearchEntry(.notifications, "Focus", "Follow Focus", subtitle: "Focus Status lets JR-Bar quiet lights and alerts during a Focus, and manual Quiet still works without it.", keywords: ["React to Focus modes", "Focus Status", "permission"]), path: "focus_sync_enabled")
    nonisolated static let namedFocusRules = SettingsFormField(
        search: SettingsSearchEntry(.notifications, "Focus", "Named Focus rules",
                                    subtitle: "Full Disk Access for the JR-Bar background helper enables per-Focus rules, and Follow Focus still works without it.",
                                    keywords: ["Full Disk Access", "per-mode"]),
        path: "focus_named_rules_enabled")
    nonisolated static let namedFocusAccess = SettingsSearchEntry(
        .notifications, "Focus", "Full Disk Access", keywords: ["Focus", "permission"],
        hint: "Shown when Named Focus rules is on.")
    nonisolated static let notificationAccess = SettingsSearchEntry(
        .notifications, "Completion", "Notifications", subtitle: SetupPermission.notifications.enables,
        keywords: ["permission", "grant"], hint: "Shown when JR-Bar needs notification access.")
    nonisolated static let bluetoothDeviceNotices = SettingsSearchEntry(
        .notch, "Notch", "Bluetooth device notices",
        subtitle: "Bluetooth access shows device connections, and other system alerts still work without it.",
        keywords: ["permission", "Bluetooth access"], card: "notch",
        hint: "Shown when Notch and System alerts are on.")
    nonisolated static let previewHoliday = SettingsSearchEntry(
        .toys, "Seasonal touches", "Preview holiday", keywords: ["holiday", "decorations"], card: "seasonal")
    nonisolated static let dockAccessibility = SettingsSearchEntry(
        .utilities, "Dock", "Manage Dock access", subtitle: SetupPermission.accessibility.enables,
        keywords: ["Dock previews", "Accessibility", "permission"], card: "dock",
        hint: "Shown when Dock previews are on.")
    nonisolated static let dockScreenRecording = SettingsSearchEntry(
        .utilities, "Dock", "Allow Screen Recording",
        subtitle: "Screen Recording adds window images to Dock previews, and titles and icons still work without it.",
        keywords: ["Dock thumbnails", "Screen Recording", "permission"], card: "dock",
        hint: "Shown when Dock thumbnails are on and screen recording access is needed.")
    nonisolated static let inDoNotDisturb = SettingsFormField(search: SettingsSearchEntry(.notifications, "Focus", "In Do Not Disturb"), path: "dnd_focus_mode")
    nonisolated static let lowBatteryAlert = SettingsFormField(search: SettingsSearchEntry(.notifications, "Battery", "Low battery alert", subtitle: "Every surface switches to the slow red breathe until power returns."), path: "battery_monitoring.low_battery_alert_enabled")
    nonisolated static let below = SettingsFormField(search: SettingsSearchEntry(.notifications, "Battery", "Below"), path: "battery_monitoring.low_battery_threshold_percent")
    nonisolated static let orWithLessLeftThan = SettingsFormField(search: SettingsSearchEntry(.notifications, "Battery", "Or with less left than", subtitle: "Also alerts when the battery has less time than this left.",
              keywords: ["minutes", "time remaining"]), path: "battery_monitoring.low_battery_threshold_minutes")
    nonisolated static let chargingFillWhenIdle = SettingsFormField(search: SettingsSearchEntry(.notifications, "Battery", "Charging fill when idle", subtitle: "While charging and idle, the lights fill to show the charge.",
              keywords: ["charging", "power"]), path: "battery_monitoring.charging_idle_enabled")
    nonisolated static let showPowerChanges = SettingsFormField(search: SettingsSearchEntry(.notifications, "Battery", "Show power changes", subtitle: "A short preview when the Mac is plugged in or unplugged.",
              keywords: ["charger", "plug", "unplug"]), path: "battery_monitoring.show_on_power_change")
    nonisolated static let glowBeforeEvents = SettingsFormField(search: SettingsSearchEntry(.notifications, "Calendar & reminders", "Glow before events", subtitle: "The lights glow shortly before a calendar event starts.",
              keywords: ["calendar", "meeting", "event"]), path: "calendar_alerts_enabled")
    nonisolated static let leadTime = SettingsFormField(search: SettingsSearchEntry(.notifications, "Calendar & reminders", "Lead time", subtitle: "How long before an event the glow starts.",
              keywords: ["calendar", "minutes"], hint: "Shown when Glow before events is on."), path: "calendar_lead_minutes")
    nonisolated static let glowForDueReminders = SettingsFormField(search: SettingsSearchEntry(.notifications, "Calendar & reminders", "Glow for due reminders", subtitle: "The lights glow when a reminder falls due.",
              keywords: ["reminders", "due"]), path: "reminder_alerts_enabled")
    nonisolated static let alertAtThresholds = SettingsFormField(search: SettingsSearchEntry(.usage, "Quota alerts", "Alert at thresholds", subtitle: "A nudge, then a warning, as a usage window fills."), path: "quota_alerts_enabled")
    nonisolated static let thresholds = SettingsSearchEntry(.usage, "Quota alerts", "Quota alert at", subtitle: "The two percentages where the nudge and the warning fire.",
              keywords: ["nudge", "warn", "percent"])
    nonisolated static let jrBarSounds = SettingsSearchEntry(.sounds, "Volume", "JR-Bar sounds", subtitle: "One volume for every JR-Bar sound.",
              keywords: ["volume", "loudness"])
    nonisolated static let playThroughTheAlertDevice = SettingsSearchEntry(.sounds, "Output", "Play through the alert device", subtitle: "Sounds follow macOS's alert device instead of the current output.",
              keywords: ["airpods", "speakers", "output"])
    nonisolated static let silenceSoundsDuringCalls = SettingsSearchEntry(.sounds, "Output", "Silence sounds during calls", subtitle: "Holds sounds while another app is using the microphone, such as a call.",
              keywords: ["call", "meeting", "microphone", "Quiet while the microphone is live"])
    nonisolated static let soundsFolder = SettingsSearchEntry(.sounds, "Your own sounds", "Sounds folder", subtitle: "Drop a sound file here and it joins the list.",
              keywords: ["custom", "aiff", "wav", "folder"])
    nonisolated static let brightness = SettingsFormField(search: SettingsSearchEntry(.devices, "All lights", "Brightness", subtitle: "Caps every light JR-Bar drives.",
              keywords: ["brightness", "cap", "global", "dim", "limit", "Maximum brightness"]), path: "global_brightness_scale")
    nonisolated static let dimWhenNothingIsRunning = SettingsFormField(search: SettingsSearchEntry(.devices, "All lights", "Dim when nothing is running", keywords: ["Dim when idle"]), path: "idle_dim_enabled")
    nonisolated static let autoDim = SettingsSearchEntry(.devices, "All lights", "Auto-dim")
    nonisolated static let useThisDevice = SettingsSearchEntry(.devices, "Devices", "Use this device")
    nonisolated static let colourCalibration = SettingsSearchEntry(.devices, "Devices", "Colour calibration")
    nonisolated static let adjustBrightness = SettingsSearchEntry(.devices, "Devices", "Adjust brightness", keywords: ["Brightness"], hint: "Shown when the background service has reported hardware device settings.")
    nonisolated static let autoBrightness = SettingsSearchEntry(.devices, "Devices", "Auto-brightness", subtitle: "Follows the display's brightness: dim in a dark room, bright in daylight.")
    nonisolated static let dotFollowsStrip = SettingsFormField(search: SettingsSearchEntry(.devices, "Pro & Dot", "Dot follows strip", subtitle: "The Dot takes its light from the Pro instead of rendering its own; the Dot's role says how."), path: "devices_linked")
    nonisolated static let dotBrightness = SettingsFormField(search: SettingsSearchEntry(.devices, "Pro & Dot", "Dot brightness", subtitle: "Two nearby LEDs read much brighter than eight across a desk. The alert beacon is never dimmed."), path: "linked_dot_scale")
    nonisolated static let followAlcove = SettingsFormField(search: SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Follow Alcove", subtitle: "Match Alcove's capsule width so a live activity never outgrows the band.", keywords: ["Follow Alcove on Devices"]), path: "screen_bar_follow_alcove")
    nonisolated static let inFullScreen = SettingsSearchEntry(.devices, SurfaceWords.screenBar, "In full screen", subtitle: "Hidden, shown but not over video, or always over full-screen apps.")
    nonisolated static let notchWings = SettingsFormField(search: SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Marks", subtitle: "Status slots beside the notch: sessions on the left, the headline meter on the right."), path: "screen_bar_notch_wings")
    nonisolated static let notchShape = SettingsFormField(search: SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Notch shape"), path: "screen_bar_notch_profile")
    nonisolated static let cornerRadius = SettingsFormField(search: SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Corner radius", subtitle: "The bar's bottom corners, in points. Every notched MacBook measures about 8."), path: "screen_bar_notch_corner")
    nonisolated static let gapWidth = SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Gap width", subtitle: "How wide the band's gap at the notch is.",
              keywords: ["geometry", "notch"])
    nonisolated static let wingLength = SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Mark width", subtitle: "How far the Screen Bar marks run beside the notch.",
              keywords: ["geometry", "notch"])
    nonisolated static let screenBar = SettingsSearchEntry(.devices, SurfaceWords.screenBar, SurfaceWords.screenBar, subtitle: "The light band under the notch.", keywords: ["Show Screen Bar"])
    nonisolated static let openStudio = SettingsSearchEntry(.devices, "", "Open Studio…", keywords: ["lighting", "colors", "animations", "blend", "colour calibration", "color calibration", "calibration", "dot role", "maximum brightness", "Open Studio"])
    nonisolated static let after = SettingsFormField(search: SettingsSearchEntry(.lighting, "Dimming", "After"), path: "idle_dim_after_minutes")
    nonisolated static let idleBrightness = SettingsFormField(search: SettingsSearchEntry(.lighting, "Dimming", "Idle brightness"), path: "idle_dim_fraction")
    nonisolated static let dimOnDisplaySleep = SettingsFormField(search: SettingsSearchEntry(.lighting, "Dimming", "Dim on display sleep"), path: "sleep_dim_enabled")
    nonisolated static let sleepBrightness = SettingsFormField(search: SettingsSearchEntry(.lighting, "Dimming", "Sleep brightness"), path: "sleep_dim_fraction")
    nonisolated static let turnOffWhenIdle = SettingsFormField(search: SettingsSearchEntry(.lighting, "Dimming", "Turn off when idle", subtitle: "After a long idle the lights switch off entirely."), path: "idle_auto_off_enabled")
    nonisolated static let offAfter = SettingsFormField(search: SettingsSearchEntry(.lighting, "Dimming", "Off after"), path: "idle_auto_off_after_minutes")
    nonisolated static let between = SettingsSearchEntry(.lighting, "Auto-dim", "Between", subtitle: "A start after the end wraps midnight.")
    nonisolated static let scheduledBrightness = SettingsSearchEntry(.lighting, "Auto-dim", "Scheduled brightness", keywords: ["dim to"])
    nonisolated static let displayBrightnessFloor = SettingsSearchEntry(.lighting, "Auto-dim", "Display brightness floor", subtitle: "The floor under the display's brightness.", keywords: ["never below"])
    nonisolated static let roomBrightnessFloor = SettingsSearchEntry(.lighting, "Auto-dim", "Room brightness floor", subtitle: "The brightness at the low lux mark.", keywords: ["never below"])
    nonisolated static let darkBelow = SettingsSearchEntry(.lighting, "Auto-dim", "Dark below", subtitle: "Full floor at this reading.")
    nonisolated static let brightAbove = SettingsSearchEntry(.lighting, "Auto-dim", "Bright above", subtitle: "Full brightness at this reading; must be above the dark mark.")
    nonisolated static let marksFromRoom = SettingsSearchEntry(.lighting, "Auto-dim", "Marks from room", subtitle: "Dark below a quarter of the live lux, bright above 1.6 times it.")
    nonisolated static let learnedFromYou = SettingsSearchEntry(.lighting, "Auto-dim", "Learned from you", subtitle: "What Auto-dim has learned from the brightness you set by hand.",
              keywords: ["learning", "manual", "adjust"])
    nonisolated static let hideOverTheseApps = SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Hide over these apps", subtitle: "The band steps aside while a listed app is in front.",
              keywords: ["exclude", "presentation", "keynote", "per app"])
    nonisolated static let stripDirection = SettingsSearchEntry(.devices, "Devices", "Strip direction", subtitle: "Which way round the strip is mounted; reversed mirrors every light.",
              keywords: ["reverse", "flip", "mirror", "led 0", "upside down"])
    nonisolated static let firmware = SettingsSearchEntry(.devices, "Firmware", "Firmware", subtitle: "Which firmware each SidePulse runs, and whether a newer one is on offer.",
              keywords: ["update firmware", "version", "ota", "upgrade", "sidepulse", "pro", "dot", "release notes"])
    nonisolated static let reviewUpdate = SettingsSearchEntry(.devices, "Firmware", "Review update…", subtitle: "Opens a confirmation first. Nothing is downloaded until you confirm.",
              keywords: ["update firmware", "upgrade", "install", "flash", "download", "ota"])
    nonisolated static let checkFirmware = SettingsSearchEntry(.devices, "Firmware", "Check firmware", subtitle: "Reads the device's firmware version again. Makes no network request.",
              keywords: ["firmware", "refresh", "recheck"])
    nonisolated static let runUsageHooks = SettingsFormField(search: SettingsSearchEntry(.usage, "Hooks", "Run usage hooks", subtitle: "Runs your own program when a quota runs low, runs out, resets or a provider stops answering.",
              keywords: ["hook", "script", "webhook", "automation", "codexbar", "notify"]), path: "usage_hooks.enabled")
    nonisolated static let showStatusLine = SettingsSearchEntry(.usage, "Claude Code status line", "Show JR-Bar's line", subtitle: "Puts JR-Bar's own line in Claude Code's status line.",
              keywords: ["statusline", "status line", "claude code", "text"])
    nonisolated static let readStatusLine = SettingsSearchEntry(.usage, "Claude Code status line", "Read Claude Code's status line",
              subtitle: "Claude Code reports your 5-hour and weekly limits after each reply.",
              keywords: ["statusline", "status line", "claude code", "rate limits", "ccusage"])
    nonisolated static let theDotSits = SettingsFormField(search: SettingsSearchEntry(.devices, "Pro & Dot", "The Dot sits", subtitle: "Which side of the strip, as you face them. The light runs on from that end."), path: "dot_extend_side")
    nonisolated static let timingTrim = SettingsFormField(search: SettingsSearchEntry(.devices, "Pro & Dot", "Timing trim", subtitle: "Nudges the Dot if the two still read apart; plus runs it ahead."), path: "linked_dot_phase_trim_ms")
    nonisolated static let keepInStep = SettingsFormField(search: SettingsSearchEntry(.devices, "Pro & Dot", "Keep in step", subtitle: "Times the Dot for its own clock and re-syncs it before it drifts. Off, it only starts on the beat."), path: "linked_dot_clock_correction")
    nonisolated static let syncTolerance = SettingsFormField(search: SettingsSearchEntry(.devices, "Pro & Dot", "Sync tolerance", subtitle: "How far the Dot may drift before it is re-synced. Wider means fewer Dot rewrites."), path: "linked_sync_tolerance_ms")
    nonisolated static let checkSync = SettingsSearchEntry(.devices, "Pro & Dot", "Check sync", subtitle: "Both flash white every 2 seconds for a minute. In step, they read as one flash.")
    nonisolated static let matchStripBrightness = SettingsFormField(search: SettingsSearchEntry(.devices, "Pro & Dot", "Match the strip's brightness", subtitle: "The Dot follows the strip's brightness, dimmed by Dot brightness above, and ignores its own auto-brightness."), path: "linked_follow_brightness")
    nonisolated static let remotePeers = SettingsFormField(search: SettingsSearchEntry(.remote, "Peers", "Remote peers", subtitle: "Discover other Macs running JR-Bar and show their agents here."), path: "remote_peers.enabled")
    nonisolated static let requirePostQuantumSSH = SettingsFormField(
        search: SettingsSearchEntry(.remote, "Peers", "Require post-quantum SSH",
                                    subtitle: "Fetches sessions and usage only when both Macs support hybrid SSH key exchange.",
                                    keywords: ["ssh", "key exchange", "ml-kem", "sntrup761"]),
        path: "remote_peers.require_pq_kex"
    )
    nonisolated static let publishThisMac = SettingsFormField(search: SettingsSearchEntry(.remote, "Peers", "Publish this Mac", subtitle: "Lets peers read this desk's sessions."), path: "remote_peers.publish_enabled")
    nonisolated static let muteRemoteAsks = SettingsFormField(search: SettingsSearchEntry(.remote, "Peers", "Mute remote asks", subtitle: "A peer's asks take no light here until you unmute that machine."), path: "remote_peers.remote_interrupts_muted")
    nonisolated static let mutedMachines = SettingsSearchEntry(.remote, "Peers", "Muted machines")
    nonisolated static let unmutedMachines = SettingsSearchEntry(.remote, "Peers", "Unmuted machines", subtitle: "Machines whose asks still take a light here while remote asks are muted.",
              keywords: ["peers", "machine", "mute"])
    nonisolated static let shareStatusWithLocalTools = SettingsFormField(search: SettingsSearchEntry(.remote, "Local tools", "Share status with local tools", subtitle: "Lets local tools read this Mac's status.", keywords: ["Stream Deck", "Local status sharing on Remote"]), path: "serve_enabled")
    nonisolated static let accessKey = SettingsSearchEntry(.remote, "Local tools", "Access key", subtitle: "Bearer token for local tools.")
    nonisolated static let dashboardPrivacy = SettingsFormField(search: SettingsSearchEntry(.remote, "Local tools", "Dashboard privacy", keywords: ["JR-Fleet", "project names"]), path: "dashboard_feed_privacy")
    nonisolated static let acceptEventsFromOtherMachines = SettingsFormField(search: SettingsSearchEntry(.remote, "Other machines", "Accept events from other machines", subtitle: "Receives agent events from other machines."), path: "cloud_ingest_enabled")
    nonisolated static let accessKeyFile = SettingsSearchEntry(.remote, "Other machines", "Access key file")
    nonisolated static let ntfyTopic = SettingsFormField(search: SettingsSearchEntry(.notifications, "Phone alert", "ntfy topic", subtitle: "A topic name for ntfy.sh, or the https address of your own ntfy server.",
              keywords: ["phone", "push", "notify", "ntfy"]), path: "ntfy_topic")
    nonisolated static let sendPhoneAlerts = SettingsFormField(search: SettingsSearchEntry(.notifications, "Phone alert", "Send phone alerts", subtitle: "Off until you turn it on.",
              keywords: ["phone", "push", "notify", "ntfy"]), path: "ntfy_enabled")
    nonisolated static let phoneAlertsWhenAway = SettingsFormField(search: SettingsSearchEntry(.notifications, "Phone alert", "Only when I'm away", subtitle: "Idle for five minutes, or the screen is locked. If JR-Bar cannot tell, nothing is sent.",
              keywords: ["phone", "idle", "locked", "ntfy"]), path: "ntfy_only_when_away")
    nonisolated static let test = SettingsSearchEntry(.notifications, "Phone alert", "Test", subtitle: "Sends one message now, whatever the switches say.",
              keywords: ["phone", "ntfy", "send test message"])
    nonisolated static let webhookURL = SettingsFormField(search: SettingsSearchEntry(.notifications, "Webhook", "Webhook URL", subtitle: "POSTs stage-3 escalations whenever set."), path: "escalation_webhook_url")
    nonisolated static let alsoSend = SettingsSearchEntry(.notifications, "Webhook", "Also send", subtitle: "Extra events to post alongside escalations.")
    nonisolated static let watchTranscripts = SettingsSearchEntry(.agents, "Transcripts", "Watch transcripts", subtitle: "Agents whose transcripts are read.")
    nonisolated static let micAndCameraPresence = SettingsFormField(search: SettingsSearchEntry(.notifications, "Presence", "Mic and camera presence"), path: "presence_enabled")
    nonisolated static let keepHistory = SettingsFormField(search: SettingsSearchEntry(.usage, SurfaceWords.history, "Keep history", subtitle: "Stores usage samples locally so graphs can look back."), path: "capacity_history_enabled")
    nonisolated static let keepFor = SettingsFormField(search: SettingsSearchEntry(.usage, SurfaceWords.history, "Keep for"), path: "capacity_history_retention_days")
    nonisolated static let providerStatusPages = SettingsFormField(search: SettingsSearchEntry(.usage, "Incidents", "Provider status pages", subtitle: ProviderStatusPagesCopy.subtitle,
              keywords: ["incident", "outage", "status page", "statuspage", "anthropic", "openai", "cursor", "network"]), path: "provider_status_feeds_enabled")
    nonisolated static let closedLidGrace = SettingsFormField(search: SettingsSearchEntry(.utilities, "Keep Awake", "Closed-lid grace", card: "keepAwake"), path: "closed_lid_grace_minutes")
    nonisolated static let keepAwakeOnBattery = SettingsFormField(search: SettingsSearchEntry(.general, "Power", "Keep awake on battery", subtitle: "Off releases the hold whenever the Mac is unplugged."), path: "keep_awake_on_battery")
    nonisolated static let setup = SettingsSearchEntry(.general, "Setup", "Setup", subtitle: "The first-run walkthrough: agents, permissions, menu bar.")
    nonisolated static let stateFolder = SettingsSearchEntry(.advanced, "Diagnostics", "State folder", subtitle: "The background service's data on this Mac.")
    nonisolated static let doctor = SettingsSearchEntry(.advanced, "Diagnostics", "Doctor", subtitle: "Checks the background service's health.")
    nonisolated static let copyDiagnostics = SettingsSearchEntry(.advanced, "Report", "Copy diagnostics", subtitle: "Builds, Doctor, permissions and the log tail as one redacted block.",
              keywords: ["bug", "report", "support", "clipboard"])
    nonisolated static let exportSettings = SettingsSearchEntry(.advanced, "Transfer", "Export settings", subtitle: "The background service's settings, devices, Utilities, Toys, shortcuts and sounds, as one JSON file.",
              keywords: ["backup", "export", "migrate", "second mac", "sync"])
    nonisolated static let importSettings = SettingsSearchEntry(.advanced, "Transfer", "Import settings", subtitle: "Open an export and choose which parts to take. It never turns on a request that leaves this Mac.",
              keywords: ["restore", "import", "migrate", "second mac"])
    nonisolated static let jrbarInTerminal = SettingsSearchEntry(.shortcuts, "Command line", "jrbar in Terminal", subtitle: "Links ~/.local/bin/jrbar to this app's own CLI.",
              keywords: ["cli", "terminal", "path", "install", "command line tool"])
    nonisolated static let shelfSwitches = SettingsSearchEntry(.shortcuts, "Quick toggles", SurfaceWords.shelfSwitches,
              subtitle: "Choose the shelf's controls and their keyboard shortcuts.", keywords: ["chips", "strip", "toggles", "Control Center"])
    nonisolated static let minimumGlow = SettingsFormField(search: SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Minimum glow", subtitle: "Set the minimum brightness of lit colors.", keywords: ["zero leaves dim colors as they are"]), path: "screen_bar_min_glow")
    nonisolated static let phaseNudge = SettingsFormField(search: SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Phase nudge", subtitle: "Shift the bar against the strip if the two are visibly out of step. Positive holds the bar back."), path: "screen_bar_phase_offset_ms")
    nonisolated static let mirrorHardwareStrip = SettingsFormField(search: SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Mirror hardware strip", subtitle: "Play the strip's program on its clock; off, the bar renders its own display."), path: "link_screen_bar_to_hardware")
    nonisolated static let holdStillOnCamera = SettingsSearchEntry(.devices, SurfaceWords.screenBar, "Hold still on camera", subtitle: "Keeps the band still while the camera is in use.",
              keywords: ["camera", "video", "call", "motion"])

    nonisolated static let fields: [SettingsFormField] = [
        keepTheMacAwake,
        withTheLidClosed,
        alertMeForSubAgentAsks,
        keepTokenHistory,
        checkForAgentUpdates,
        mayBeStaleAfter,
        expireUnansweredAfter,
        leadWith,
        runOutTime,
        graphRange,
        bannerWhenARunFinishes,
        lightSweepWhenARunFinishes,
        whileQuiet,
        dimTo,
        quietHours,
        bannerWhenASessionGoesQuiet,
        loudestStage,
        rampAfter,
        menuBarAfter,
        finalStageAfter,
        alertBurst,
        followFocus,
        namedFocusRules,
        inDoNotDisturb,
        lowBatteryAlert,
        below,
        orWithLessLeftThan,
        chargingFillWhenIdle,
        showPowerChanges,
        glowBeforeEvents,
        leadTime,
        glowForDueReminders,
        alertAtThresholds,
        brightness,
        dimWhenNothingIsRunning,
        dotFollowsStrip,
        dotBrightness,
        followAlcove,
        notchWings,
        notchShape,
        cornerRadius,
        after,
        idleBrightness,
        dimOnDisplaySleep,
        sleepBrightness,
        turnOffWhenIdle,
        offAfter,
        runUsageHooks,
        theDotSits,
        timingTrim,
        keepInStep,
        syncTolerance,
        matchStripBrightness,
        remotePeers,
        requirePostQuantumSSH,
        publishThisMac,
        muteRemoteAsks,
        shareStatusWithLocalTools,
        dashboardPrivacy,
        acceptEventsFromOtherMachines,
        ntfyTopic,
        sendPhoneAlerts,
        phoneAlertsWhenAway,
        webhookURL,
        micAndCameraPresence,
        keepHistory,
        keepFor,
        providerStatusPages,
        closedLidGrace,
        keepAwakeOnBattery,
        minimumGlow,
        phaseNudge,
        mirrorHardwareStrip,
    ]
}
