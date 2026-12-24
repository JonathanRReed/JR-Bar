#!/usr/bin/env python3
"""Reject unapproved UI literals and require the existing baseline to shrink."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = Path("scripts/design_tokens_baseline.json")
MARKER = re.compile(r"//\s*jrbar-token-exception:\s*\S.+")
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
PATTERNS = {
    "font": re.compile(r"\.system\s*\(\s*size\s*:\s*" + NUMBER),
    "colour": re.compile(r"\bColor\s*\(\s*(?:\.sRGB\s*,\s*)?red\s*:\s*" + NUMBER),
    "radius": re.compile(r"(?:\bcornerRadius\s*:\s*|\.cornerRadius\s*\(\s*)" + NUMBER),
    "animation": re.compile(r"\b(?:duration|response|blendDuration)\s*:\s*" + NUMBER),
    "semantic-font": re.compile(r"\.font\(\.(?:caption2?|callout|subheadline|headline|body|title[123]?)\b"),
    "semantic-small": re.compile(r"\.system\(\s*\.caption2?\b"),
    "font-floor": re.compile(r"\.system\s*\(\s*size\s*:\s*(?:[0-9](?:\.\d+)?|10(?:\.\d+)?)(?![\d.])"),
    # The shared ask pieces take a size too: nothing outside the notch sets
    # the command a person approves, or its risk mark, under 11 pt.
    "font-floor-arg": re.compile(
        r"\b(?:AskPreviewLine|AskRiskMark)\s*\([^)]*?\bsize\s*:\s*(?:[0-9](?:\.\d+)?|10(?:\.\d+)?)(?![\d.])"
    ),
    # SwiftUI's hierarchical `.tertiary` is about 2:1 on a light plate. Text
    # uses JRBarTokens.Ink.tertiary, which is held to 4.5:1 by a test.
    "raw-tertiary": re.compile(
        r"\.foregroundStyle\([^\n]*?(?<![\w.])\.tertiary\b(?!Fill)"
        r"|(?:\.foregroundColor\s*:|\.textColor\s*=)\s*(?:NSColor)?\.tertiaryLabelColor\b"
    ),
    "status-colour": re.compile(r"(?<![\w.\\])(?:Color)?\.(?:orange|red|green)\b"),
    "spaced-percent": re.compile(r"\) %(?: left| used|/h)| %%/h"),
    "elapsed-unit": re.compile(r'\\\([^\n"]*\) (?:min|h)(?![\w=])|" (?:min|h)"|%[\d.*]*[df] (?:min|h)(?![\w=])'),
    "fixed-clock": re.compile(r'String\s*\(\s*format:\s*"(?:at |between )?%02d:%02d|dateFormat\s*=\s*"HH:mm"'),
    "missing-clock-minutes": re.compile(r'setLocalizedDateFormatFromTemplate\("EEEj"\)'),
    "currency-table": re.compile(r'\bfunc\s+currencySymbol\b|"(?:EUR|GBP)"\s*:'),
    "token-math": re.compile(r"/\s*1_000(?:_000)*(?![\d_])"),
    "monitor-wording": re.compile(r'"(?:Monitor (?:offline|disconnected|not connected)|The monitor is not (?:connected|reachable|answering|running)|core is not connected)|[Dd]isconnected · |Monitor Not Connected|"Monitor: '),
    "ui-name": re.compile(r'"[^"\n]*(?:Effect Studio|Lights Studio|One at a Time|Status Only|Global Mix|Blend mode)[^"\n]*"|"Blend"'),
    "quota-relative-time": re.compile(r'% used[^"\n]*(?: · |, )in [0-9]|% used[^"\n]*[0-9]+[mh] left'),
    "usage-direction": re.compile(r'% left|percent[^"\n]*\) left'),
    "quota-tone": re.compile(r'JRBarTokens\.Ink\.attention'),
    "secondary-button": re.compile(r'\bPillButton(?:Style|Body)\b'),
    "block-meter": re.compile(r"[\u2580-\u259f\u25a0\u25a1\u25b0\u25b1]+"),
    # Settings pages that no longer exist; the same list as
    # check_doc_links.RETIRED_PAGES.
    "retired-page": re.compile(
        r"Agents &\s+Usage|Devices &\s+Lighting|Alerts &\s+Sounds|Utilities &\s+Toys|Effect Studio|Show a Demo Ask"
        r"|(?<!System )Settings\s+[\u203a>]\s+(?:Providers|Devices|Shortcuts|Remote|Screen Bar|Usage|Menu Bar|Utilities)\b"
        r"|Settings\s+[\u203a>]\s+General\s+[\u203a>]\s+(?:Power|Advanced)|Setup \(Settings\s+[\u203a>]\s+General\)"
    ),
    # A thrown error reaches people as `MonitorWords.reason(error)` or a
    # reply's `sentence`, never as a type dump, a reply code or Swift's
    # "The operation couldn't be completed".
    "error-words": re.compile(r'toast: error\.localizedDescription|String\(describing: error\)|\.message \?\? [\w$?.]*\.code\b|: \\\(error\)"'),
    # A reason code is a key into the daemon's sentences, never words on
    # its own: "cli_session_unavailable" must not become "cli session unavailable".
    "reason-code-words": re.compile(r'\breason\??\.replacingOccurrences\(of: "_"'),
    # An agent that waits for the person "needs you" (`NeedsYou`), and an
    # agent's child is a "sub-agent".
    "needs-you-words": re.compile(
        r'"[^"\n]*(?:\b[Ww]ait(?:ing|s)? (?:on|for) you\b|\b[Nn]eeds me\b|\\\([^"\n]*\) asking\b)[^"\n]*"'
    ),
    "worker-words": re.compile(r'"(?:Workers?|[^"\n]*(?:\\\([^"\n]*\)|\b1) [Ww]orkers?\b[^"\n]*)"'),
    # The connection to the monitor is "the monitor", never "the socket".
    "socket-words": re.compile(r'"[^"\n]*\b(?:the|a) socket\b[^"\n]*"'),
    # The app never posts a key or a click and never moves the pointer: a
    # verb goes through the other app's own Accessibility action or not at all.
    "posted-input": re.compile(
        r"\b(?:postToPid|CGEventPost\w*|CGWarpMouseCursorPosition|CGDisplayMoveCursorToPoint)\b|\.post\(tap:"
    ),
}
#: A button whose label is only an image: VoiceOver needs a name, and
#: `.help` is only a hint. Text or Label in the label names it, and so does
#: an `.accessibilityLabel` on the button or its label.
ICON_BUTTON_KEY = "icon-label: icon-only button without accessibilityLabel"
_BUTTON_HEAD = re.compile(r"(?<![\w.])Button\b(?!\s*[:,)])")
_CLOSURE_HEAD = re.compile(r"\s*(?:(\w+)\s*:\s*)?\{")
_MODIFIER = re.compile(r"\s*\.\w+")
_TOKEN_TYPE = re.compile(r"\.jrbarType\s*\(")
_VIEW_ARGUMENT = re.compile(r"\s*([({])")
FOREGROUND_ORDER_KEY = "foreground-after-type: .foregroundStyle after .jrbarType"


def _balanced(code: str, start: int, opener: str, closer: str) -> int:
    """Index of the bracket closing the one at `start`, or the end."""
    depth = 0
    for index in range(start, len(code)):
        if code[index] == opener:
            depth += 1
        elif code[index] == closer:
            depth -= 1
            if depth == 0:
                return index
    return len(code) - 1


def foreground_after_type(code: str):
    """Yield the type and foreground offsets on a single view chain."""
    for token in _TOKEN_TYPE.finditer(code):
        cursor = _balanced(code, token.end() - 1, "(", ")") + 1
        while modifier := _MODIFIER.match(code, cursor):
            argument = _VIEW_ARGUMENT.match(code, modifier.end())
            if argument is None:
                break
            name = modifier.group().lstrip()
            if name == ".foregroundStyle":
                yield token.start(), modifier.end() - len(name)
            opener = argument[1]
            cursor = _balanced(code, argument.end() - 1, opener, ")" if opener == "(" else "}") + 1
            while closure := _CLOSURE_HEAD.match(code, cursor):
                cursor = _balanced(code, closure.end() - 1, "{", "}") + 1


def icon_buttons_without_label(text: str, code: str):
    """Yield the offset of each `Button` whose label is only an image and
    that VoiceOver would read with no name. Strings are blanked in `code`."""
    for head in _BUTTON_HEAD.finditer(code):
        cursor = head.end()
        titled = False
        if cursor < len(code) and code[cursor] == "(":
            close = _balanced(code, cursor, "(", ")")
            # `Button("Title", ...)` or `Button(title, ...)` carries its own name.
            titled = bool(re.match(r"\(\s*(?:\"|[A-Za-z_][\w.]*\s*[,)]|[A-Za-z_][\w.]*\s*\()", text[cursor:close + 1])) \
                and not re.match(r"\(\s*(?:action|role)\s*:", text[cursor:close + 1])
            cursor = close + 1
        closures: list[tuple[str | None, str]] = []
        while (match := _CLOSURE_HEAD.match(code, cursor)):
            opening = match.end() - 1
            closing = _balanced(code, opening, "{", "}")
            closures.append((match.group(1), text[opening:closing + 1]))
            cursor = closing + 1
        if titled or not closures:
            continue
        chain_end = cursor
        while (match := _MODIFIER.match(code, chain_end)):
            end = match.end()
            if end < len(code) and code[end] == "(":
                end = _balanced(code, end, "(", ")") + 1
            # A trailing closure may follow a space: `.onHover { ... }`.
            brace = re.compile(r"[ \t]*\{").match(code, end)
            if brace:
                end = _balanced(code, brace.end() - 1, "{", "}") + 1
            chain_end = end
        label = next((body for name, body in closures if name == "label"), None)
        if label is None:
            label = closures[-1][1]
        # `configuration.label` and a `SettingsRow` title are words too.
        if not re.search(r"\bImage\s*\(", label) or re.search(r"\b(?:Text|Label|SettingsRow)\s*\(|configuration\.label", label):
            continue
        if "accessibilityLabel" in label or "accessibilityLabel" in text[head.start():chain_end]:
            continue
        yield head.start()


def swift_regions(source: str) -> tuple[str, str]:
    """Mask comments for text checks, then strings for syntax checks."""
    text = list(source)
    code = list(source)
    i = 0
    while i < len(source):
        start = i
        comment = False
        if source.startswith("//", i):
            i = source.find("\n", i)
            if i < 0:
                i = len(source)
            comment = True
        elif source.startswith("/*", i):
            depth = 1
            i += 2
            while i < len(source) and depth:
                if source.startswith("/*", i):
                    depth += 1
                    i += 2
                elif source.startswith("*/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            comment = True
        else:
            literal = re.match(r'(\#*)("""|")', source[i:]) if source[i] in '#"' else None
            if literal:
                hashes, quote = literal.groups()
                closing = quote + hashes
                i += len(literal.group())
                while i < len(source):
                    if source.startswith("\\" + hashes, i):
                        i += 2 + len(hashes)
                    elif source.startswith(closing, i):
                        i += len(closing)
                        break
                    else:
                        i += 1
            else:
                i += 1
                continue
        for offset in range(start, min(i, len(source))):
            if source[offset] != "\n":
                code[offset] = " "
                if comment:
                    text[offset] = " "
    return "".join(text), "".join(code)


# These are drawing functions, never card labels or body copy. Each token has
# one permitted figure context; adding another requires a reviewed guard change.
ART_GLYPH_CONTEXTS = {
    "app/Sources/JRBarApp/Toys/NotchBuddyView.swift": {
        "buddyWorking": "workingBadge", "miniWorking": "MiniFigure",
        "miniAsk": "MiniFigure", "buddyAsk": "effects", "buddyCrumb": "crumbView",
        "buddySleep": "zView", "buddySparkle": "sparkleView", "buddyGear": "gearSparkleView",
    },
    "app/Sources/JRBarApp/Toys/Aquarium/AquariumViewOwnedDecor.swift": {
        "snailSleep": "drawSnailBody",
    },
}



RAW_UI_VALUE = re.compile(r"(?:[\w$]+(?:\?\.|\.))*(?:reason|state|kind|gap|rawValue)(?:\.(?:capitalized|lowercased\(\)|replacingOccurrences\([^)]*\)(?:\.capitalized)?))?\??$")
UI_SINK = re.compile(r"\b(?:Text|Label|StatusBadge|accessibilityLabel|help)\(")


def raw_ui_codes(text: str, code: str):
    """Inspect the displayed argument, including fallbacks and interpolations, not logs or tags."""
    for sink in UI_SINK.finditer(code):
        start = sink.end()
        depth = 0
        end = start
        for end in range(start, len(code)):
            char = code[end]
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    break
                depth -= 1
            elif char == "," and depth == 0:
                break
        argument = text[start:end].strip()
        values = re.findall(r"\\\(([^()]+)\)", argument)
        # Strings are blanked in code, so a literal containing code-like words is harmless.
        values += code[start:end].strip().split("??")
        for value in values:
            if RAW_UI_VALUE.fullmatch(value.strip()):
                yield sink.start(), value.strip()

def offenders(source: str, path: str = "") -> Counter[str]:
    text, code = swift_regions(source)
    exception_lines = {
        source.count("\n", 0, match.start())
        for match in MARKER.finditer(source)
        if not text[match.start():match.end()].strip()
    }
    found: Counter[str] = Counter()
    for match in re.finditer(r"JRBarTokens\.ArtGlyph\.(\w+)", code):
        allowed = ART_GLYPH_CONTEXTS.get(path, {}).get(match[1])
        # Find the nearest enclosing declaration by counting its braces.
        contexts = []
        for declaration in re.finditer(r"(?:func|struct|var)\s+(\w+)[^{}]*\{", code[:match.start()]):
            region = code[declaration.end():match.start()]
            if region.count("{") >= region.count("}"):
                contexts.append(declaration[1])
        if allowed is None or allowed not in contexts:
            found[f"art-glyph: {match[1]} outside its figure"] += 1
    for offset, value in raw_ui_codes(text, code):
        if source.count("\n", 0, offset) not in exception_lines:
            found[f"raw-code-words: {value}"] += 1
    for offset in icon_buttons_without_label(text, code):
        if source.count("\n", 0, offset) not in exception_lines:
            found[ICON_BUTTON_KEY] += 1
    late_styles = {offset for _, offset in foreground_after_type(code)}
    if late_styles:
        found[FOREGROUND_ORDER_KEY] = len(late_styles)
    for kind, pattern in PATTERNS.items():
        if kind in {"semantic-font", "semantic-small", "font-floor", "font-floor-arg", "raw-tertiary", "status-colour", "elapsed-unit"} and "/Notch/" in path:
            continue
        if kind == "status-colour" and ("/JRBarCore/" in path or "/Utilities/MenuBar/" in path):
            continue
        if kind in {"currency-table", "token-math"} and path.endswith("JRBarCore/Wording.swift"):
            continue
        # The client's raw disconnect reasons go to the log and Diagnostics;
        # StatusWords turns them into the words people read.
        if kind == "socket-words" and path.endswith(("JRBarCore/StatusWords.swift", "JRBarCore/CoreClient.swift")):
            continue
        if kind == "quota-tone" and ("/Notch/" in path or path.endswith("JRBarUI/StatusBadge.swift")):
            continue
        text_checks = {"quota-relative-time", "retired-page", "error-words", "reason-code-words", "raw-code-words", "block-meter", "spaced-percent", "elapsed-unit", "fixed-clock", "missing-clock-minutes", "currency-table", "monitor-wording", "ui-name", "usage-direction", "socket-words", "needs-you-words", "worker-words"}
        for match in pattern.finditer(text if kind in text_checks else code):
            line = source.count("\n", 0, match.start())
            if line in exception_lines:
                continue
            snippet = " ".join(source[match.start():match.end()].split())
            found[f"{kind}: {snippet}"] += 1
    return found



PRODUCT_WORDS = re.compile(
    r"\b(?:daemons?|monitors?|core\.sock|sockets?|leas(?:e[sd]?|ing)|(?:un|re)?seal(?:s|ed|ing)?|lanes?|fit edge|spacers?|dividers?|wings?|ears?|trays?|housings?|Overview|Control Center|Effect Studio|Lights Studio|Agent Overview)\b",
    re.IGNORECASE,
)
UI_COPY = re.compile(
    '(?:\\b(?:Text|Button|Label|SectionHeader|StatusBanner|SettingRow|SettingsRow|SettingsFoldRow|SettingToggle|SettingsNavigationRow)\\(|\\.(?:help|accessibilityLabel|accessibilityHint)\\(|\\b(?:title|subtitle|detail|purpose|note|hint|message):|\\bpublic\\s+static\\s+let\\s+(?:agents|summary|usageCenter|studio|creatorMicro|history|palette|settings|backgroundService)\\s*=)\\s*(?:"""([\\s\\S]*?)"""|"((?:[^"\\\\]|\\\\.)*)")'
)


def product_wording(source: str) -> list[str]:
    """Check literal UI labels. Identifiers, protocol fields and aliases keep their names.

    Diagnostics may show the connection path as data in its existing row.
    The row label still uses plain language. No technical label is exempt.
    """
    text, code = swift_regions(source)
    literals = [match[1] if match[1] is not None else match[2] for match in UI_COPY.finditer(text)]
    row_titles = re.compile(r'SettingsSearchEntry\([^,\n]+,\s*(?:"[^"\n]*"|SurfaceWords\.\w+),\s*"((?:[^"\\]|\\.)*)"')
    literals.extend(match[1] for match in row_titles.finditer(text))
    # String getters provide labels just as constructors do. Read only returned
    # literals, so switch inputs and stable protocol identifiers remain intact.
    names = r"(?:title|subtitle|detail|stateWord|word|sentence|label|purpose|message|errorDescription)"
    declarations = re.compile(
        r"\bvar\s+" + names + r"\s*:\s*String\??\s*\{"
        + r"|\bfunc\s+" + names + r"\s*\([^{}]*\)\s*->\s*String\??\s*\{"
    )
    literal = re.compile('\\s*(?:"""([\\s\\S]*?)"""|"((?:[^"\\\\]|\\\\.)*)")')
    returns = re.compile(r"\breturn\b|(?:\bcase\b[^\n]*?|\bdefault)\s*:")
    for declaration in declarations.finditer(code):
        start = declaration.end()
        end, depth = start, 1
        while end < len(code) and depth:
            depth += (code[end] == "{") - (code[end] == "}")
            end += 1
        offsets = [start] + [start + match.end() for match in returns.finditer(code[start:end - 1])]
        for offset in offsets:
            match = literal.match(text, offset)
            if match:
                literals.append(match[1] if match[1] is not None else match[2])
    failures = []
    for phrase in literals:
        words = re.sub(r'\\\([^)]*\)', '', phrase)
        if PRODUCT_WORDS.search(words):
            failures.append(phrase)
    return failures

def scan(root: Path) -> dict[str, dict[str, int]]:
    return {
        str(path.relative_to(root)): dict(hits)
        for path in sorted((root / "app/Sources").rglob("*.swift"))
        if (hits := offenders(path.read_text(encoding="utf-8"), str(path.relative_to(root))))
    }


def differences(current: dict, baseline: dict) -> list[str]:
    errors = []
    for path in sorted(current.keys() | baseline.keys()):
        actual = Counter(current.get(path, {}))
        allowed = Counter(baseline.get(path, {}))
        for expression, count in sorted((actual - allowed).items()):
            errors.append(f"{path}: {count} new {expression}; use JRBarTokens or a reasoned exception")
        for expression, count in sorted((allowed - actual).items()):
            errors.append(f"{path}: remove {count} retired {expression} from the baseline with --prune")
    return errors


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--prune", action="store_true", help="Remove retired offenders; never add allowances.")
    options = parser.parse_args(arguments)
    path = options.root / BASELINE
    baseline = json.loads(path.read_text(encoding="utf-8"))
    current = scan(options.root)
    if options.prune:
        pruned = {
            file: dict(Counter(hits) & Counter(current.get(file, {})))
            for file, hits in baseline.items()
            if Counter(hits) & Counter(current.get(file, {}))
        }
        path.write_text(json.dumps(pruned, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        baseline = pruned
    errors = differences(current, baseline)
    warnings = sum(swift_regions(file.read_text(encoding="utf-8"))[0].count(" — ")
                   for file in (options.root / "app/Sources").rglob("*.swift"))
    if warnings:
        print(f"Warning: {warnings} UI em dash separators remain; use a sentence or a middle dot.")
    for error in errors:
        print(error)
    count = sum(sum(hits.values()) for hits in current.values())
    print(f"Design token guard: {count} baseline offenders; {len(errors)} errors.")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
