import JRBarUI
import JRBarCore
import SwiftUI

// The two strips over the Overview's roster: the counts of the rows in
// view, and whatever is not connected.

/// "2 live · 1 needs you · 1 failed · 1 unreviewed · 3 hidden" —
/// over the filtered rows, so the strip and the table can never
/// disagree. Each count is a small pill in its state's tint; failed
/// gets its own red: a dead run is not a question and must not read
/// as one anywhere in the window.
struct OverviewSummaryStrip: View {
    @Bindable var store: OverviewStore

    var body: some View {
        // The counts come first: a narrow window drops the time.
        ViewThatFits(in: .horizontal) {
            strip(showsTime: true)
            strip(showsTime: false)
        }
        .padding(.horizontal, 12).padding(.top, 8).padding(.bottom, 6)
        .font(.system(size: 11))
        .accessibilityElement(children: .combine)
    }

    private func strip(showsTime: Bool) -> some View {
        let counts = store.stripCounts
        return HStack(spacing: 6) {
            OverviewCountPill(text: "\(counts.live) live", tint: counts.live > 0 ? Tone.done.color : .secondary)
            if counts.attention > 0 {
                OverviewCountPill(text: "\(counts.attention) need\(counts.attention == 1 ? "s" : "") you", tint: Tone.ask.color)
            }
            if counts.failed > 0 {
                OverviewCountPill(text: "\(counts.failed) failed", tint: Tone.failure.color)
            }
            if counts.unreviewed > 0 {
                OverviewCountPill(text: "\(counts.unreviewed) unreviewed", tint: .secondary)
            }
            if counts.hidden > 0 {
                OverviewCountPill(text: "\(counts.hidden) hidden", tint: .secondary, quiet: true)
            }
            if let whole = store.wholeRosterPhrase {
                // The counts above are this view's; this is everyone's.
                Text(whole).foregroundStyle(JRBarTokens.Ink.tertiary).lineLimit(1)
            }
            Spacer()
            if store.loading {
                DelayedWait(size: 12)
            } else if showsTime, let loadedAt = store.loadedAt {
                Text("Updated \(loadedAt, style: .time)").foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.caption)
                    .fixedSize()
            }
        }
    }
}

/// What is not connected: the service, another Mac, a device or a
/// provider. Nothing is drawn while everything is. A chip shows the same
/// link's facts in the inspector. The row scrolls sideways, and its edges fade so a
/// chip cut by the pane reads as "more", not as a clipped view.
struct OverviewConnectionsStrip: View {
    @Bindable var store: OverviewStore

    var body: some View {
        SnapshotScrollView(axes: .horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach(store.troubledLinks) { link in
                    connectionChip(link)
                }
            }
            .padding(.horizontal, 12)
        }
        .mask {
            HStack(spacing: 0) {
                LinearGradient(colors: [.clear, .black], startPoint: .leading, endPoint: .trailing)
                    .frame(width: 12)
                Color.black
                LinearGradient(colors: [.black, .clear], startPoint: .leading, endPoint: .trailing)
                    .frame(width: 12)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .padding(.bottom, 5)
    }

    private func connectionChip(_ link: OverviewLink) -> some View {
        let selected = store.selectedLinkID == link.id
        return Button {
            store.selectLink(selected ? nil : link.id)
        } label: {
            HStack(spacing: 5) {
                Circle()
                    .fill(link.color)
                    .frame(width: 5, height: 5)
                OverviewLinkGlyph(link: link, size: 12)
                Text(link.title)
                    .font(.system(size: 11, weight: .medium))
                    .lineLimit(1)
                if let subtitle = link.subtitle {
                    Text(subtitle)
                        .foregroundStyle(JRBarTokens.Ink.tertiary)
                        .jrbarType(.caption)
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 8).padding(.vertical, 3.5)
            .background(Capsule().fill(.primary.opacity(selected ? 0.14 : 0.06)))
            .overlay(Capsule().strokeBorder(
                selected ? Color.accentColor.opacity(0.6) : .primary.opacity(0.08),
                lineWidth: 0.5))
        }
        .buttonStyle(.plain)
        .help(link.helpText)
        .accessibilityLabel(OverviewView.chipLabel(link))
    }
}

/// A count in the Overview's summary strip: the number and its word in a
/// capsule of its tint, a dot leading.
struct OverviewCountPill: View {
    let text: String
    let tint: Color
    var quiet = false

    var body: some View {
        StatusBadge(text, tint: tint).monospacedDigit().fixedSize().opacity(quiet ? 0.6 : 1)
    }
}
