import AppKit
import CoreImage
import ImageIO
import JRBarCore
import SwiftUI

/// The player needs a larger cover than the notch's 96-pixel thumbnail.
@MainActor
enum DockMusicArtwork {
    struct Cover {
        let image: NSImage
        let tint: Color
    }
    private static var entries = PreviewRetentionCache<ArtworkPrint, Cover?>(countLimit: 4, byteLimit: 2 << 20)

    static func trim() { entries.trim() }

    static func cover(for data: Data) -> Cover? {
        let key = ArtworkPrint(data)
        if let hit = entries.value(for: key) { return hit }
        let result = decode(data)
        entries.insert(result?.cover, for: key, bytes: result?.bytes ?? 0)
        return result?.cover
    }

    private static func decode(_ data: Data) -> (cover: Cover, bytes: Int)? {
        guard data.count <= ShelfUtilityModel.maxArtworkBytes,
              let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceThumbnailMaxPixelSize: 512,
        ]
        guard let thumbnail = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
        else { return nil }
        let image = NSImage(cgImage: thumbnail, size: CGSize(width: thumbnail.width, height: thumbnail.height))
        let rgb = ShelfUtilityModel.averageColor(of: CIImage(cgImage: thumbnail))
        let tint = rgb.map { Color(red: $0.red, green: $0.green, blue: $0.blue) } ?? .primary
        return (Cover(image: image, tint: tint), thumbnail.bytesPerRow * thumbnail.height)
    }
}
