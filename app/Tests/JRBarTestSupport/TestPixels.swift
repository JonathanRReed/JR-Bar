import AppKit

/// A rendered bitmap converted once to 8-bit device RGB, so a test can scan
/// every pixel without making an `NSColor` for each one. Reading a large
/// render through `colorAt(x:y:)` and `usingColorSpace(_:)` costs seconds of
/// main-thread time; this costs one draw. Row 0 is the top row, as in
/// `NSBitmapImageRep.colorAt(x:y:)`. Components are premultiplied by alpha,
/// which leaves opaque pixels unchanged.
public struct TestPixels: Sendable {
    public struct Pixel: Equatable, Sendable {
        public let red: UInt8
        public let green: UInt8
        public let blue: UInt8
        public let alpha: UInt8
    }

    public let width: Int
    public let height: Int
    private let bytes: [UInt8]

    public init?(_ rep: NSBitmapImageRep) {
        guard let image = rep.cgImage else { return nil }
        self.init(image)
    }

    public init?(_ image: CGImage) {
        let width = image.width
        let height = image.height
        var bytes = [UInt8](repeating: 0, count: width * height * 4)
        let drawn = bytes.withUnsafeMutableBytes { buffer -> Bool in
            let info = CGImageAlphaInfo.premultipliedLast.rawValue
            guard let context = CGContext(data: buffer.baseAddress, width: width, height: height,
                                          bitsPerComponent: 8, bytesPerRow: width * 4,
                                          space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: info) else {
                return false
            }
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        guard drawn else { return nil }
        self.width = width
        self.height = height
        self.bytes = bytes
    }

    public subscript(x: Int, y: Int) -> Pixel {
        let index = (y * width + x) * 4
        return Pixel(red: bytes[index], green: bytes[index + 1], blue: bytes[index + 2], alpha: bytes[index + 3])
    }
}
