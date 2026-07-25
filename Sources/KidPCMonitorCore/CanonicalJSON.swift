import Foundation

public enum CanonicalJSON {
    public static func data(for value: JSONValue) throws -> Data {
        Data(try string(for: value).utf8)
    }

    public static func string(for value: JSONValue) throws -> String {
        switch value {
        case let .object(object):
            let fields = try object.keys.sorted().map { key in
                "\(escape(key)):\(try string(for: object[key]!))"
            }
            return "{\(fields.joined(separator: ","))}"
        case let .array(array):
            return "[\(try array.map(string(for:)).joined(separator: ","))]"
        case let .string(string):
            return escape(string)
        case let .integer(integer):
            return String(integer)
        case let .number(number):
            guard number.isFinite else { throw CanonicalJSONError.nonFiniteNumber }
            return String(number)
        case let .bool(bool):
            return bool ? "true" : "false"
        case .null:
            return "null"
        }
    }

    private static func escape(_ value: String) -> String {
        var output = "\""
        for scalar in value.unicodeScalars {
            switch scalar.value {
            case 0x22: output += "\\\""
            case 0x5c: output += "\\\\"
            case 0x08: output += "\\b"
            case 0x0c: output += "\\f"
            case 0x0a: output += "\\n"
            case 0x0d: output += "\\r"
            case 0x09: output += "\\t"
            case 0x20...0x7e:
                output.unicodeScalars.append(scalar)
            case 0...0xffff:
                output += String(format: "\\u%04x", scalar.value)
            default:
                let adjusted = scalar.value - 0x10000
                let high = 0xd800 + (adjusted >> 10)
                let low = 0xdc00 + (adjusted & 0x3ff)
                output += String(format: "\\u%04x\\u%04x", high, low)
            }
        }
        output += "\""
        return output
    }
}

public enum CanonicalJSONError: Error {
    case nonFiniteNumber
}
