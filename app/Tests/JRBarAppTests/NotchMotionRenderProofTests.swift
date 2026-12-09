import AppKit
import Foundation
import Testing

struct ProofCell {
    var label: String
    var bitmap: NSBitmapImageRep
}

@MainActor
enum ProofContactSheet {
    /// Tile `cells` into one sheet, `columns` across, each captioned.
    static func write(_ cells: [ProofCell], columns: Int, title: String, name: String,
                      footer: NSBitmapImageRep? = nil) throws {
        let first = try #require(cells.first)
        let cellW = first.bitmap.pixelsWide
        let cellH = first.bitmap.pixelsHigh
        let caption = 34
        let rows = (cells.count + columns - 1) / columns
        let titleBar = 44
        let width = cellW * columns
        let footerHeight = footer?.pixelsHigh ?? 0
        let height = titleBar + (cellH + caption) * rows + footerHeight
        let sheet = try #require(NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8,
            samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
            bytesPerRow: 0, bitsPerPixel: 0))
        let context = try #require(NSGraphicsContext(bitmapImageRep: sheet))
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        NSColor(white: 0.07, alpha: 1).setFill()
        NSRect(x: 0, y: 0, width: width, height: height).fill()
        let attributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.monospacedSystemFont(ofSize: 20, weight: .regular),
            .foregroundColor: NSColor(white: 0.85, alpha: 1),
        ]
        (title as NSString).draw(at: NSPoint(x: 14, y: height - 34), withAttributes: attributes)
        for (index, cell) in cells.enumerated() {
            let column = index % columns
            let row = index / columns
            let x = column * cellW
            let top = titleBar + row * (cellH + caption)
            let y = height - top - cellH
            cell.bitmap.draw(in: NSRect(x: x, y: y, width: cellW, height: cellH))
            (cell.label as NSString).draw(at: NSPoint(x: x + 10, y: y - 26), withAttributes: attributes)
        }
        if let footer {
            footer.draw(in: NSRect(x: 0, y: 0, width: min(width, footer.pixelsWide), height: footerHeight))
        }
        NSGraphicsContext.restoreGraphicsState()
        let png = try #require(sheet.representation(using: .png, properties: [:]))
        try FileManager.default.createDirectory(at: ProofRender.directory, withIntermediateDirectories: true)
        try png.write(to: ProofRender.directory.appendingPathComponent("\(name).png"))
    }


}
