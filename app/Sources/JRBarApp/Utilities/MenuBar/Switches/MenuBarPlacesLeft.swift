import CoreGraphics
import JRBarCore

/// The items macOS's switches cannot hide and the person wants hidden: left
/// of the JR-Bar icon, or covered by a pick of their own. While there is one,
/// the icon keeps its spacer and covers. With none it needs neither.
struct MenuBarPlacesLeft: Equatable {
    private(set) var hidden: Set<String> = []
    /// Items whose app has a switch: their place says nothing.
    private(set) var switched: Set<String> = []

    /// - Parameters:
    ///   - icon: the icon's left edge, or nil while it is off the bar.
    ///   - wasOnBar: macOS lists the item's app and lets it show, so an item
    ///     that is not drawn has been pushed off. One macOS never listed may
    ///     simply have nothing to draw.
    mutating func read(items: [MenuBarItem], sections: [String: MenuBarItemSection], row: CGRect,
                       otherRows: [CGRect], icon: CGFloat?, hasSwitch: (MenuBarItem) -> Bool,
                       wasOnBar: (MenuBarItem) -> Bool) {
        let before = hidden
        let mine = items.filter { !MenuBarItemLister.isProtected($0) && !$0.isNativeOverflowControl }
        switched = Set(mine.filter(hasSwitch).map(\.id))
        let overflow = items.filter { $0.isNativeOverflowControl && $0.bounds.intersects(row) }.map(\.bounds)
        hidden = Set(mine.filter { item in
            guard !switched.contains(item.id) else { return false }
            if let pick = sections[item.id], pick != .shown { return true }
            let onOurRow = item.bounds.intersects(row)
            if !onOurRow, otherRows.contains(where: { $0.intersects(item.bounds) }) { return false }
            let drawn = onOurRow
                && !overflow.contains { $0.intersection(item.bounds).width >= 4 }
            guard drawn else { return before.contains(item.id) || wasOnBar(item) }
            return icon.map { item.bounds.minX < $0 } ?? before.contains(item.id)
        }.map(\.id))
    }
}
