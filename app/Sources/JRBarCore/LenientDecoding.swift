import Foundation
import OSLog

private let decodeLog = Logger(subsystem: "devin.jrbar", category: "data-decoding")

func logDroppedValue(_ type: Any.Type, at path: [any CodingKey]) {
    let location = path.map(\.stringValue).joined(separator: ".")
    decodeLog.notice("Skipped malformed \(String(describing: type), privacy: .public) at \(location, privacy: .private)")
}

extension KeyedDecodingContainer {
    func optional<T: Decodable>(_ type: T.Type, forKey key: Key) -> T? {
        do { return try decodeIfPresent(type, forKey: key) }
        catch {
            logDroppedValue(type, at: codingPath + [key])
            return nil
        }
    }

    /// A money or count amount: absent or null is zero, as the daemon
    /// means it; a wrong type, a negative or a non-finite number is not
    /// known, never a figure.
    func amount(forKey key: Key) -> Double? {
        do { return UsageNumber.nonnegative(try decodeIfPresent(Double.self, forKey: key) ?? 0) }
        catch {
            logDroppedValue(Double.self, at: codingPath + [key])
            return nil
        }
    }

    func rows<T: Decodable>(_ type: T.Type, forKey key: Key) -> [T] {
        optional(LenientRows<T>.self, forKey: key)?.values ?? []
    }

    func entries<T: Decodable>(_ type: T.Type, forKey key: Key) -> [String: T] {
        optional(LenientEntries<T>.self, forKey: key)?.values ?? [:]
    }
}

struct LenientRows<Row: Decodable>: Decodable {
    var values: [Row] = []

    init(from decoder: Decoder) throws {
        var rows = try decoder.unkeyedContainer()
        while !rows.isAtEnd {
            let row = try rows.superDecoder()
            do { values.append(try Row(from: row)) }
            catch { logDroppedValue(Row.self, at: row.codingPath) }
        }
    }
}

public struct LenientEntries<Value: Decodable>: Decodable {
    private struct EntryKey: CodingKey {
        let stringValue: String
        var intValue: Int? { nil }
        init?(stringValue: String) { self.stringValue = stringValue }
        init?(intValue: Int) { return nil }
    }

    public private(set) var values: [String: Value] = [:]

    public init(from decoder: Decoder) throws {
        let entries = try decoder.container(keyedBy: EntryKey.self)
        for key in entries.allKeys {
            values[key.stringValue] = entries.optional(Value.self, forKey: key)
        }
    }
}

extension LenientRows: Sendable where Row: Sendable {}
