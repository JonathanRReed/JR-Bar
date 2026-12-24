from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.check_design_tokens import BASELINE, differences, main, offenders, scan


@pytest.mark.parametrize("source,kind", [
    ("Text(\"x\").font(.system(size: 10))", "font"),
    ("Color(\n red: 0.2, green: 0.3, blue: 0.4)", "colour"),
    ("RoundedRectangle(cornerRadius: 9)", "radius"),
    ("view.cornerRadius(9)", "radius"),
    (".easeOut(duration: 0.14)", "animation"),
    (".spring(response: 0.3)", "animation"),
    ('Text("██░░")', "block-meter"),
    ('return "Waiting on you"', "needs-you-words"),
    (r'parts.append("\(count) waiting for you")', "needs-you-words"),
    (r'parts.append("\(count) asking")', "needs-you-words"),
    ('return "1 worker"', "worker-words"),
])
def test_rejects_literal(source, kind):
    assert next(iter(offenders(source))).startswith(kind + ":")


def test_ignores_comments_strings_and_tokens():
    source = '''
    // .system(size: 10)
    /* outer /* Color(red: 1) */ .cornerRadius(8) */
    Text(".easeOut(duration: 0.1)")
    Text(#"Color(red: 1)"#)
    Text(""".system(size: 8)""")
    .font(JRBarTokens.TypeStyle.body.font)
    .clipShape(RoundedRectangle(cornerRadius: JRBarTokens.Radius.group))
    .animation(JRBarTokens.Motion.rowChange.animation, value: selected)
    '''
    assert not offenders(source)


def test_exception_needs_reason_on_the_same_line():
    assert not offenders(".system(size: 13) // jrbar-token-exception: token definition")
    assert offenders(".system(size: 13) // jrbar-token-exception:")
    assert offenders("// jrbar-token-exception: unrelated\n.system(size: 13)")
    assert offenders('Text("// jrbar-token-exception: fake").font(.system(size: 13))')


def test_replacement_cannot_trade_an_old_offender_for_a_new_one():
    assert differences({"a.swift": {"font: .system(size: 9": 1}}, {"a.swift": {"font: .system(size: 10": 1}})
    assert differences({"b.swift": {"radius: cornerRadius: 8": 1}}, {"a.swift": {"radius: cornerRadius: 8": 1}})


def test_prune_only_removes_allowances(tmp_path: Path):
    source = tmp_path / "app/Sources/Test.swift"
    source.parent.mkdir(parents=True)
    source.write_text(".system(size: 12)")
    baseline = tmp_path / BASELINE
    baseline.parent.mkdir()
    baseline.write_text(json.dumps(scan(tmp_path)))
    source.write_text(".system(size: 13)")
    assert main(["--root", str(tmp_path), "--prune"]) == 1
    assert json.loads(baseline.read_text()) == {}


def test_repository_matches_baseline():
    root = Path(__file__).resolve().parents[1]
    assert not differences(scan(root), json.loads((root / BASELINE).read_text()))


def test_overview_connections_use_shared_state_projections():
    root = Path(__file__).resolve().parents[1] / "app/Sources/JRBarApp"
    source = (root / "Overview/OverviewLinks.swift").read_text()
    assert "DeviceConnectionState.device(" in source
    assert "DeviceConnectionState.screenBar(" in source
    assert "DeviceConnectionState.creatorMicro(" in source
    assert "UsageStatus.provider(provider)" in source
    assert 'state.replacingOccurrences(of: "_", with: " ")' not in source
    for filename in ["Overview/OverviewStrips.swift", "Overview/OverviewInspector.swift"]:
        assert "link.tone.color" not in (root / filename).read_text()


def test_usage_overview_uses_shared_window_and_time_words():
    root = Path(__file__).resolve().parents[1] / "app/Sources"
    source = (root / "JRBarApp/UsageOverviewTable.swift").read_text()
    assert "UsageGaugeRow.compactWindowNames(" in source
    assert "UsageWindowLabel.column(" in source
    row = source.split("struct UsageOverviewProviderRow:", 1)[1].split("struct UsageOverviewHeader:", 1)[0]
    assert "includeAbsent: true" in row
    assert 'provider.availability == "absent"' not in row
    assert "UsageTime" not in source, "The table must not format its own countdowns"
    gauge = (root / "JRBarUI/UsageGaugeRow.swift").read_text()
    assert "reading.stale && reading.elapsed" in gauge
    assert "compactReadingStatus.padding(.leading, 30)" in gauge
    assert "Text(UsageStatus.noReading.word)" in gauge


def test_typography_migration_cannot_be_reopened_with_an_allowance():
    root = Path(__file__).resolve().parents[1]
    for file, hits in scan(root).items():
        # The notch is pinned.
        if "/Notch/" in file:
            continue
        # The divider lane owns the Menu Bar files' other semantic sizes; callout and
        # subheadline are 12 and 11 pt, so only the 10 pt ones count there.
        menu_bar = "/Utilities/MenuBar/" in file
        assert not any(
            key.startswith(("font-floor:", "font-floor-arg:", "semantic-font:", "semantic-small:",
                            "raw-tertiary:", "icon-label:"))
            and not (menu_bar and key.startswith("semantic-font:") and not key.startswith("semantic-font: .font(.caption"))
            for key in hits
        ), file


@pytest.mark.parametrize("source,kind", [
    ('Text("State").font(.caption)', "semantic-font"),
    ('Text("State").font(.caption2.weight(.medium))', "semantic-font"),
    ('Text("State").font(.system(.caption, design: .monospaced))', "semantic-small"),
    ('Text("State").font(.system(size: 10.5))', "font-floor"),
    ('Text("State").foregroundStyle(.orange)', "status-colour"),
    ('Text("State").foregroundStyle(Color.red)', "status-colour"),
    ('Text("State").foregroundStyle(.green)', "status-colour"),
    ('Text("\\(value) % left")', "spaced-percent"),
    ('String(format: "%.1f %%/h", rate)', "spaced-percent"),
    ('Text("\\(minutes) min")', "elapsed-unit"),
    ('String(format: "%d min", minutes)', "elapsed-unit"),
    ('String(format: "%02d:%02d", hour, minute)', "fixed-clock"),
    ('formatter.setLocalizedDateFormatFromTemplate("EEEj")', "missing-clock-minutes"),
    ('func currencySymbol(_ currency: String) -> String {}', "currency-table"),
    ('switch currency { case "EUR": "€"; default: "$" }', "currency-table"),
    ('let count = tokens / 1_000', "token-math"),
    ('Text("Monitor offline")', "monitor-wording"),
    ('Text("The monitor is not answering")', "monitor-wording"),
    ('statusItem.setCore(description: "disconnected · \\(reason)")', "monitor-wording"),
    ('PaletteItem(title: "Monitor Not Connected")', "monitor-wording"),
    ('NSAttributedString(string: "Monitor: \\(description)")', "monitor-wording"),
    ('Text("Rows appear as soon as the socket is live.")', "socket-words"),
    ('down.postToPid(pid)', "posted-input"),
    ('event.post(tap: .cghidEventTap)', "posted-input"),
    ('CGWarpMouseCursorPosition(point)', "posted-input"),
    ('Text("Effect Studio")', "ui-name"),
    ('Text("Blend mode")', "ui-name"),
    ('Text("42% left")', "usage-direction"),
    ('view.foregroundStyle(JRBarTokens.Ink.attention)', "quota-tone"),
    ('view.buttonStyle(PillButtonStyle(prominent: false))', "secondary-button"),
    ('Text("Turn it on in Settings \u203a Agents & Usage")', "retired-page"),
    ('let text = "Setup (Settings \u203a General) grants it back."', "retired-page"),
    ('let help = "under Settings \u203a General \u203a Power."', "retired-page"),
    ('self.show(toast: error.localizedDescription)', "error-words"),
    ('return SetupNote(String(describing: error), isError: true)', "error-words"),
    ('return reply.message ?? reply.code', "error-words"),
    ('let why = reply.error?.message ?? reply.error?.code ?? "refused"', "error-words"),
    ('report(error: "Install hooks: \\(error)")', "error-words"),
    ('return provider.reason?.replacingOccurrences(of: "_", with: " ") ?? action', "reason-code-words"),
    ('Button { pin() } label: {\n    Image(systemName: "pin")\n}\n.buttonStyle(.plain)', "icon-label"),
    ('Button(action: next) { Image(systemName: "chevron.right") }.help("Next page")', "icon-label"),
    ('Button(action: close) {\n    Image(nsImage: glyph)\n        .resizable()\n}\n.buttonStyle(.plain)\n.help("Close")', "icon-label"),
    ('Button { toggle() } label: {\n    HStack(spacing: 3) {\n        Image(systemName: "chevron.right")\n    }\n}', "icon-label"),
    ('Text("Age").foregroundStyle(.tertiary)', "raw-tertiary"),
    ('Image(systemName: "chevron.right").foregroundStyle(expanded ? .secondary : .tertiary)', "raw-tertiary"),
    ('Text("x").foregroundStyle(AnyShapeStyle(.tertiary))', "raw-tertiary"),
    ('AskPreviewLine(text: preview, size: 10.5, tint: .secondary)', "font-floor-arg"),
    ('AskRiskMark(size: 10)', "font-floor-arg"),
    ('Text("Age").jrbarType(.caption).foregroundStyle(ink)', "foreground-after-type"),
    ('Text("Age").jrbarType(.caption)\n// Explain the ink\n.padding(edge(1))\n.foregroundStyle(ink)', "foreground-after-type"),
    ('Text("Age").jrbarType(.caption).background { Color.clear }.foregroundStyle(ink)', "foreground-after-type"),
    ('Text("Age").jrbarType(.caption).confirmationDialog(title, isPresented: shown) { actions } message: { note }.foregroundStyle(ink)',
     "foreground-after-type"),
])
def test_rejects_ui_drift(source, kind):
    assert any(hit.startswith(kind + ":") for hit in offenders(source))


@pytest.mark.parametrize("source", [
    'Text("Age").foregroundStyle(ink).jrbarType(.caption)',
    'VStack { Text("Age").jrbarType(.caption) }.foregroundStyle(ink)',
    'Text(".jrbarType(.caption).foregroundStyle(ink)")',
    'Text("Age").jrbarType(.caption)\nText("Status").foregroundStyle(ink)',
])
def test_foreground_guard_only_checks_the_same_view_chain(source):
    assert not any(hit.startswith("foreground-after-type:") for hit in offenders(source))


@pytest.mark.parametrize("source", [
    'Button { pin() } label: {\n    Image(systemName: "pin")\n}\n.accessibilityLabel("Pin key")',
    'Button { pin() } label: { Image(systemName: "pin"); Text("Pin") }',
    'Button { pin() } label: { Label("Pin", systemImage: "pin") }',
])
def test_named_icon_buttons_pass(source):
    assert not [hit for hit in offenders(source) if hit.startswith("icon-label:")]


@pytest.mark.parametrize("source", [
    'Button("Close") { close() }',
    'Button(title) { close() }',
    'Button(action: close) { Label("Close", systemImage: "xmark") }',
    'Button(action: close) { Image(systemName: "xmark").accessibilityLabel("Close") }',
    'Button(role: .destructive, action: remove) { Image(systemName: "trash") }\n.accessibilityLabel("Remove")',
    'Button { fold() } label: { HStack { Image(systemName: "pin"); Text("Pin") } }',
    'Button(action: choose) { configuration.label }',
])
def test_buttons_with_a_name_pass(source):
    assert not [hit for hit in offenders(source) if hit.startswith("icon-label:")]


@pytest.mark.parametrize("source", [
    'Text("Age").foregroundStyle(JRBarTokens.Ink.tertiary)',
    'Rectangle().fill(JRBarTokens.Ink.tertiaryFill)',
    'Text("x").foregroundStyle(.secondary.opacity(0.4))',
    'AskPreviewLine(text: preview, size: 11, tint: .secondary)',
    'AskRiskMark(size: 11)',
    'Text("Age").foregroundStyle(.tertiary) // jrbar-token-exception: sample of the old style in a proof',
])
def test_readable_text_passes(source):
    assert not [hit for hit in offenders(source) if hit.startswith(("raw-tertiary:", "font-floor-arg:"))]


def test_the_notch_keeps_its_own_ink():
    source = 'Text("Age").foregroundStyle(.tertiary)\nAskRiskMark(size: 8.5)'
    assert any(hit.startswith("raw-tertiary:") for hit in offenders(source, "app/Sources/JRBarApp/Panel.swift"))
    assert not offenders(source, "app/Sources/JRBarApp/Toys/Notch/NotchCardView.swift")


def test_wording_and_notch_exceptions_are_narrow():
    source = 'Text("State").font(.caption).foregroundStyle(.orange)'
    assert not offenders(source, "app/Sources/JRBarApp/Toys/Notch/NotchCardView.swift")
    assert offenders(source, "app/Sources/JRBarApp/SettingsView.swift")
    assert not offenders('func currencySymbol() {}', "app/Sources/JRBarCore/Wording.swift")
    assert offenders('func currencySymbol() {}', "app/Sources/JRBarApp/Other.swift")
    assert offenders('let label = "Monitor not connected"', "app/Sources/JRBarCore/StatusWords.swift")
    assert not offenders('let paint = model.red + model.green')
    assert offenders('Text("42% left")', "app/Sources/JRBarUI/StatusIconRenderer.swift")
    assert offenders('Text("42% left")', "app/Sources/JRBarApp/UsageProviderDetail.swift")


@pytest.mark.parametrize("file,name", [
    ("PanelView.swift", "CountBadge"),
    ("PanelView.swift", "DeviceChip"),
    ("ControlCenterView.swift", "KeymapBadge"),
    ("EffectStudioView.swift", "Badge"),
    ("EffectStudioView.swift", "FactChip"),
    ("HistoryView.swift", "KindBadge"),
    ("Palette/PaletteView.swift", "PaletteTagView"),
    ("Overview/OverviewView.swift", "OverviewSnoozedTag"),
    ("Overview/OverviewStrips.swift", "OverviewCountPill"),
    ("Overview/OverviewInspector.swift", "OverviewStatePill"),
    ("Utilities/Dock/DockChrome.swift", "DockBadgePill"),
])
def test_status_badges_use_the_shared_renderer(file, name):
    root = Path(__file__).resolve().parents[1] / "app/Sources/JRBarApp"
    source = (root / file).read_text()
    declaration = source.split("struct " + name + ":", 1)[1].split("\n}\n", 1)[0]
    assert "StatusBadge(" in declaration
    assert "Capsule()" not in declaration


@pytest.mark.parametrize("file,name", [
    ("WindowChrome.swift", "WindowEmptyState"),
    ("WindowChrome.swift", "WindowNoticeRow"),
    ("WindowChrome.swift", "WindowStatusCapsule"),
    ("SettingsAtoms.swift", "SettingsBanner"),
    ("SettingsAtoms.swift", "CardNote"),
    ("SettingsAtoms.swift", "SectionNote"),
    ("UsageCenterView.swift", "UsageCenterNoticeView"),
    ("UsageCenterView.swift", "ResetSaveNotice"),
    ("ControlCenterView.swift", "DeckNotice"),
    ("ControlCenterView.swift", "ConflictBanner"),
    ("HistoryView.swift", "AwayBanner"),
    ("LinkedSyncControls.swift", "LinkedDotNote"),
    ("SettingsAlertsPage.swift", "EventKitAccessNote"),
    ("SettingsSealViews.swift", "SettingsSealNoticeCard"),
    ("Waits/WaitViews.swift", "PaletteWaitNote"),
    ("Overview/OverviewView.swift", "OverviewEmptyState"),
])
def test_notices_use_the_shared_renderer(file, name):
    root = Path(__file__).resolve().parents[1] / "app/Sources/JRBarApp"
    declaration = (root / file).read_text().split("struct " + name, 1)[1].split("\n}\n", 1)[0]
    assert "StatusBanner(" in declaration or "WindowEmptyState(" in declaration


def test_art_glyph_tokens_only_belong_to_their_named_figures():
    from scripts.check_design_tokens import ART_GLYPH_CONTEXTS

    for file, glyphs in ART_GLYPH_CONTEXTS.items():
        for glyph, context in glyphs.items():
            call = f"JRBarTokens.ArtGlyph.{glyph}.font(figure: 18)"
            figure = f"struct {context} {{ var body: some View {{ Text(\"!\").font({call}) }} }}"
            assert not offenders(figure, file)
            assert offenders(figure, "app/Sources/JRBarApp/Unrelated.swift")
            assert offenders(f"struct ReadingLabel {{ var body: some View {{ Text(\"Read\").font({call}) }} }}", file)
    assert offenders("Text(\"!\").font(.system(size: 5.2))", next(iter(ART_GLYPH_CONTEXTS)))


@pytest.mark.parametrize("source", [
    'Text(gap ?? "No context reading")',
    'Text(event.kind)',
    'Text(row.kind.replacingOccurrences(of: "_", with: " "))',
    'Label(row.state ?? "Unknown", systemImage: "circle")',
    r'Text("Result: \(reply.reason)")',
    'Text(fish.plan?.evidence ?? fish.state.rawValue)',
])
def test_raw_ui_codes_need_wording(source):
    assert any(hit.startswith("raw-code-words:") for hit in offenders(source))


@pytest.mark.parametrize("source", [
    'Text(gap.map(SessionUsageDocument.gapText) ?? "No context reading")',
    'Text(EventKindWords.title(event.kind))',
    'Text(fish.state.displayName)',
    'Text(error.kind.explanation)',
    r'logger.info("Result: \(reply.reason)")',
    'Text("state")',
])
def test_converted_codes_and_logs_pass(source):
    assert not any(hit.startswith("raw-code-words:") for hit in offenders(source))


def test_release_version_literals_have_one_source():
    import re

    from scripts.check_design_tokens import swift_regions

    root = Path(__file__).resolve().parents[1] / "app/Sources"
    literal = re.compile(r'(?<![\w.])v?\d+\.\d+\.\d+(?![\w.])')
    for path in root.rglob("*.swift"):
        text, _ = swift_regions(path.read_text())
        if path.name == "WhatsNewCatalog.swift":
            text = re.sub(r'static let releaseID = "[^"]+"', '', text)
        assert not literal.search(text), str(path.relative_to(root))


def test_event_titles_cover_daemon_publications():
    import ast
    import re

    root = Path(__file__).resolve().parents[1]
    titles = set(re.findall(r'"([a-z_]+)":', (root / "app/Sources/JRBarCore/EventKindWords.swift").read_text()))
    emitted = set()
    for path in (root / "src/jrbar").rglob("*.py"):
        tree = ast.parse(path.read_text())
        constants = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                constants[node.target.id] = node.value
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name not in {"_core_publish_event", "publish", "_publish", "publish_event"}:
                continue
            # This callback publishes roster links, not core events.
            if path.name == "lineage_adapters.py":
                continue
            first = node.args[0]
            if isinstance(first, ast.Name):
                first = constants.get(first.id, first)
            if isinstance(first, ast.Dict):
                first = next((value for key, value in zip(first.keys, first.values)
                              if isinstance(key, ast.Constant) and key.value == "kind"), first)
            choices = [first.body, first.orelse] if isinstance(first, ast.IfExp) else [first]
            for value in choices:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    emitted.add(value.value)
    # These helpers choose the kind before calling the publication boundary.
    source = (root / "src/jrbar/core_runtime.py").read_text()
    for function in ["device_transitions", "_diff_ask_episodes"]:
        tree = ast.parse(source)
        body = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == function)
        emitted.update(value.value for value in ast.walk(body)
                       if isinstance(value, ast.Constant) and isinstance(value.value, str)
                       and value.value in {"device_connected", "device_disconnected", "ask_opened", "ask_resolved"})
    assert emitted <= titles, emitted - titles


def test_every_render_proof_suite_pins_appearance_before_test_bodies():
    root = Path(__file__).resolve().parents[1] / "app/Tests"
    import re

    for path in root.rglob("*.swift"):
        source = path.read_text()
        if "JRBAR_RENDER_PROOF" not in source and "RenderProof" not in path.name:
            continue
        # The unchanged GPU recovery proof draws textures without AppKit colors.
        if path.name == "FoldFarFrameRecoveryTests.swift":
            assert "NSHostingView" not in source and "controlAccentColor" not in source
            continue
        # These geometry proofs stay unchanged and use the shared renderer's entry guard.
        if path.name in {"NotchReleaseParityTests.swift", "NotchShadowTests.swift"}:
            assert "ProofRender.write(" in source
            renderer = (root / "JRBarAppTests/NotchSurfaceRenderProofTests.swift").read_text()
            helper = renderer.split("enum ProofRender {", 1)[1]
            assert helper.index("RenderProofAppearance.pinDefaultAccent()") < helper.index("NSHostingView(")
            continue
        for suite in re.finditer(r'@Suite\(([^\n]*)\)', source):
            assert ".renderProofAppearance" in suite[1], path.name


@pytest.mark.parametrize("word", [
    "daemon", "monitor", "core.sock", "socket", "lease", "seal", "lane", "fit edge",
    "spacer", "divider", "wing", "ear", "tray", "housing", "Overview", "Control Center",
    "Effect Studio", "Lights Studio", "Agent Overview", "sealed", "sealing", "unsealed", "leased",
])
def test_ui_copy_rejects_internal_terms_and_retired_names(word):
    from scripts.check_design_tokens import product_wording

    assert product_wording(f'Text("{word}")')
    assert product_wording(f'Button("Open {word}")')
    assert product_wording(f'view.help("{word}")')
    assert product_wording(f'public static let agents = "{word}"')


def test_wording_getters_are_checked_without_renaming_protocol_ids():
    from scripts.check_design_tokens import product_wording

    assert product_wording('var title: String { return "Unsealed" }')
    assert product_wording('var stateWord: String { switch state { case .a: "Sealed" } }')
    assert product_wording('func label() -> String { "Monitor" }')
    assert not product_wording('var title: String { switch raw { case "overview": "Agents"; default: "Agents" } }')
    assert not product_wording('enum State: String { case sealed = "sealed" }')
    assert product_wording('Text("""\nThe daemon stopped.\n""")')
    assert product_wording('var message: String { return """\nThe monitor stopped.\n""" }')
    assert product_wording('var word: String { switch x { case .a: "Sealed"; default: "Protected" } }')


def test_owned_ui_copy_uses_plain_words():
    from scripts.check_design_tokens import product_wording

    root = Path(__file__).resolve().parents[1]
    failures = []
    for path in (root / "app/Sources").rglob("*.swift"):
        failures += [f"{path.relative_to(root)}: {words}" for words in product_wording(path.read_text())]
    assert not failures, "\n".join(failures)


def test_diagnostics_shows_the_connection_path_once_with_a_plain_label():
    # Support needs the actual core.sock path in Diagnostics. That value may
    # appear once as data. Its label remains Connection.
    root = Path(__file__).resolve().parents[1]
    source = (root / "app/Sources/JRBarApp/SettingsAdvancedSheet.swift").read_text()
    assert source.count("Text(store.core.socketPath)") == 1
    assert 'SettingsRow("Connection")' in source


def test_user_docs_use_plain_prose_and_keep_support_identifiers():
    import re

    from scripts.check_design_tokens import PRODUCT_WORDS

    root = Path(__file__).resolve().parents[1]
    paths = [root / "README.md", *(root / "docs/user").glob("*.md")]
    failures = []
    for path in paths:
        prose = re.sub(r"(?ms)^```[^\n]*\n.*?^```[^\n]*$", "", path.read_text())
        prose = re.sub(r"`+[^`]*`+", "", prose)
        prose = re.sub(r"\]\([^)]*\)", "]", prose)
        words = " ".join(prose.split())
        if found := PRODUCT_WORDS.search(words):
            failures.append(f"{path.relative_to(root)}: {found.group()}")
    assert not failures, "\n".join(failures)
    # Recovery must identify the existing Keychain item once. This is its
    # unchanged identifier, not a new UI label. Prose uses protected settings.
    recovery = (root / "docs/user/recovery.md").read_text()
    assert recovery.count("`JR-Bar settings seal`") == 1


def test_quota_duration_names_its_event():
    assert offenders('Text("42% used · in 40m")')
    assert not offenders('Text("42% used · resets in 40m")')
