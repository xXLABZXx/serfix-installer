// Rokie — Roku External Control Protocol (ECP) core logic.
// Clean-room Swift implementation written for SERFIX, inspired by the
// open-source RoMote Android app by William Seemann (Apache License 2.0).
// No RoMote code was copied. Foundation-only so it can be unit-tested
// on a Mac in CI against a mock ECP server.

import Foundation

public struct RokuDeviceInfo: Equatable {
    public var friendlyName: String = ""
    public var modelName: String = ""
    public var modelNumber: String = ""
    public var serialNumber: String = ""
    public var deviceId: String = ""
    public var softwareVersion: String = ""
    public var vendorName: String = ""
    public var networkType: String = ""
    public var powerMode: String = ""
    /// Value of <ecp-setting-mode> from /query/device-info, e.g.
    /// "enabled", "permissive", "limited", "disabled". Empty when the
    /// Roku firmware does not report it (older Roku OS).
    public var ecpSettingMode: String = ""
    public var isTV: Bool = false
    public var isStick: Bool = false
    public var supportsSuspend: Bool = false
    /// Optional capability flags (nil = firmware didn't report them).
    /// OS 15+ players report tv-power / audio-volume control when the
    /// player can drive the attached TV over HDMI-CEC.
    public var supportsFindRemote: Bool?
    public var supportsTVPowerControl: Bool?
    public var supportsAudioVolumeControl: Bool?

    public var displayName: String {
        if !friendlyName.isEmpty { return friendlyName }
        if !modelName.isEmpty { return modelName }
        return "Roku"
    }

    /// Since Roku OS 14.1, "Control by mobile apps > Network access"
    /// defaults to Limited: /query/device-info still answers (so the
    /// Roku is discoverable) but /keypress, /launch and /search return
    /// HTTP 403. Only changing the setting on the TV fixes it.
    public var ecpAccessBlocked: Bool {
        let mode = ecpSettingMode.lowercased()
        return mode == "limited" || mode == "disabled"
    }

    public var ecpAccessAllowed: Bool {
        let mode = ecpSettingMode.lowercased()
        return mode == "enabled" || mode == "permissive"
    }

    /// Human label for the Devices screen, e.g. "Limited — keys blocked".
    public var ecpSettingLabel: String {
        if ecpSettingMode.isEmpty { return "" }
        let pretty = ecpSettingMode.prefix(1).uppercased() + ecpSettingMode.dropFirst().lowercased()
        return ecpAccessBlocked ? "\(pretty) — keys blocked" : pretty
    }
}

public struct RokuChannel: Equatable, Identifiable {
    public var id: String
    public var name: String
    public var type: String
    public var version: String
    public init(id: String, name: String, type: String = "", version: String = "") {
        self.id = id
        self.name = name
        self.type = type
        self.version = version
    }
}

public enum RokuKey: String, CaseIterable {
    case home = "Home"
    case back = "Back"
    case up = "Up"
    case down = "Down"
    case left = "Left"
    case right = "Right"
    case select = "Select"
    case play = "Play"
    case rev = "Rev"
    case fwd = "Fwd"
    case instantReplay = "InstantReplay"
    case info = "Info"
    // Documented ECP power keys are PowerOff/PowerOn (Roku TV).
    // "Power" is undocumented and rejected by some models.
    case powerOff = "PowerOff"
    case powerOn = "PowerOn"
    case volumeUp = "VolumeUp"
    case volumeDown = "VolumeDown"
    case volumeMute = "VolumeMute"
    case channelUp = "ChannelUp"
    case channelDown = "ChannelDown"
    case inputHDMI1 = "InputHDMI1"
    case inputHDMI2 = "InputHDMI2"
    case inputHDMI3 = "InputHDMI3"
    case inputHDMI4 = "InputHDMI4"
    case inputAV1 = "InputAV1"
    case inputTuner = "InputTuner"
    case findRemote = "FindRemote"
    case backspace = "Backspace"
    case enter = "Enter"

    /// Keys only a Roku TV (or a player driving its TV) accepts.
    /// Sending them to a plain streaming player gets rejected.
    public var isTVOnly: Bool {
        switch self {
        case .powerOff, .powerOn, .volumeUp, .volumeDown, .volumeMute,
             .channelUp, .channelDown,
             .inputHDMI1, .inputHDMI2, .inputHDMI3, .inputHDMI4,
             .inputAV1, .inputTuner:
            return true
        default:
            return false
        }
    }

    public var isVolumeKey: Bool {
        self == .volumeUp || self == .volumeDown || self == .volumeMute
    }

    public var isPowerKey: Bool {
        self == .powerOff || self == .powerOn
    }
}

public enum RokuECP {
    public static let defaultPort = 8060

    /// Exact on-TV path that unblocks mobile-app control. Only the user
    /// can change this, with the Roku's physical remote; no ECP
    /// endpoint can.
    public static let networkAccessFix =
        "On the Roku with its physical remote: Settings > System > Advanced system settings > Control by mobile apps > Network access > Enabled (same Wi-Fi) or Permissive (different subnet/VPN)."

    public static let networkAccessBlockedTitle = "Roku is blocking remote keys"

    /// Banner body, used only when device-info actually reports
    /// Limited/Disabled — never as a guess after a bare 403.
    public static func networkAccessBlockedBody(mode: String) -> String {
        let pretty = mode.prefix(1).uppercased() + mode.dropFirst().lowercased()
        return "This Roku reports Network access: \(pretty), so it rejects keys from apps even though Rokie can see it. " + networkAccessFix
    }

    /// User-facing message for an HTTP status from a control endpoint,
    /// or nil on success. `action` names the exact thing sent (e.g.
    /// "VolumeUp") so the user can report it precisely. A 403 has
    /// several real causes — copy stays conditional, never asserts one.
    public static func controlErrorMessage(statusCode: Int, action: String) -> String? {
        if statusCode == 403 || statusCode == 401 {
            return "Roku rejected \(action) (HTTP \(statusCode)). Possible causes: "
                + "(1) a VPN is on or your phone is on a different subnet than the Roku (guest Wi-Fi, different VLAN) — "
                + "Network access Enabled only allows the same local network, so turn the VPN off / join the same Wi-Fi, "
                + "or set Permissive on the Roku; "
                + "(2) Network access is Limited/Disabled — set Enabled on the Roku "
                + "(Settings > System > Advanced system settings > Control by mobile apps > Network access); "
                + "(3) this model doesn't support that key (volume/power/input/channel are Roku-TV-only)."
        }
        if statusCode >= 400 {
            return "Roku rejected \(action) (HTTP \(statusCode))."
        }
        return nil
    }

    /// Control POST exactly like `curl -d ''`: explicit empty body with
    /// Content-Length: 0. Some Roku firmware rejects a POST with no
    /// Content-Length header, which URLSession omits when httpBody
    /// is nil.
    public static func controlRequest(url: URL) -> URLRequest {
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.httpBody = Data()
        request.setValue("0", forHTTPHeaderField: "Content-Length")
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        return request
    }

    // MARK: - Raw HTTP/1.1 (Wi-Fi-bound transport)
    //
    // Rokie's primary transport is an NWConnection bound to the Wi-Fi
    // interface (see RokieApp.swift), so requests reach the Roku from
    // the LAN address even when a VPN (e.g. the SERFIX Clash/WireGuard
    // loopback) is on. Through the tunnel the Roku sees a non-LAN
    // source and, with Network access "Enabled" (same local network
    // only), answers device-info but 403s keypress. These pure
    // helpers format/parse the wire bytes so they are unit-testable.

    public static func httpRequestData(method: String, path: String, host: String, port: Int = defaultPort) -> Data {
        var lines = [
            "\(method) \(path) HTTP/1.1",
            "Host: \(host):\(port)",
            "Accept: */*",
            "Connection: close"
        ]
        if method == "POST" {
            lines.append("Content-Type: application/x-www-form-urlencoded")
            lines.append("Content-Length: 0")
        }
        return Data((lines.joined(separator: "\r\n") + "\r\n\r\n").utf8)
    }

    public struct HTTPResponse: Equatable {
        public var statusCode: Int
        public var body: Data
        public init(statusCode: Int, body: Data) {
            self.statusCode = statusCode
            self.body = body
        }
    }

    /// Parses a complete HTTP/1.1 response (Connection: close, so the
    /// body runs to EOF). Handles Content-Length and chunked bodies.
    public static func parseHTTPResponse(_ data: Data) -> HTTPResponse? {
        let separator = Data("\r\n\r\n".utf8)
        guard let headerRange = data.range(of: separator) else { return nil }
        let headerData = data[data.startIndex..<headerRange.lowerBound]
        guard let headerText = String(data: headerData, encoding: .utf8) else { return nil }
        let lines = headerText.components(separatedBy: "\r\n")
        guard let statusLine = lines.first else { return nil }
        let parts = statusLine.split(separator: " ")
        guard parts.count >= 2, parts[0].hasPrefix("HTTP/"), let status = Int(parts[1]) else { return nil }
        var body = Data(data[headerRange.upperBound...])
        let headers = lines.dropFirst().map { $0.lowercased() }
        if headers.contains(where: { $0.hasPrefix("transfer-encoding:") && $0.contains("chunked") }) {
            body = decodeChunked(body) ?? Data()
        } else if let lengthLine = headers.first(where: { $0.hasPrefix("content-length:") }),
                  let length = Int(lengthLine.dropFirst("content-length:".count).trimmingCharacters(in: .whitespaces)),
                  body.count > length {
            body = Data(body.prefix(length))
        }
        return HTTPResponse(statusCode: status, body: body)
    }

    private static func decodeChunked(_ data: Data) -> Data? {
        var result = Data()
        var rest = data
        while true {
            guard let lineEnd = rest.range(of: Data("\r\n".utf8)) else { return nil }
            let sizeText = String(data: rest[rest.startIndex..<lineEnd.lowerBound], encoding: .utf8) ?? ""
            let sizeField = sizeText.split(separator: ";").first.map(String.init) ?? ""
            guard let size = Int(sizeField.trimmingCharacters(in: .whitespaces), radix: 16) else { return nil }
            if size == 0 { return result }
            let chunkStart = lineEnd.upperBound
            guard rest.distance(from: chunkStart, to: rest.endIndex) >= size else { return nil }
            let chunkEnd = rest.index(chunkStart, offsetBy: size)
            result.append(rest[chunkStart..<chunkEnd])
            // Skip trailing CRLF after the chunk.
            let afterChunk = rest.index(chunkEnd, offsetBy: min(2, rest.distance(from: chunkEnd, to: rest.endIndex)))
            rest = Data(rest[afterChunk...])
        }
    }

    public static func baseURL(host: String, port: Int = defaultPort) -> URL? {
        let trimmed = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        var components = URLComponents()
        components.scheme = "http"
        components.host = trimmed
        components.port = port
        return components.url
    }

    public static func url(host: String, port: Int = defaultPort, path: String) -> URL? {
        guard let base = baseURL(host: host, port: port) else { return nil }
        return URL(string: path, relativeTo: base)?.absoluteURL
    }

    public static func keypressURL(host: String, port: Int = defaultPort, key: RokuKey) -> URL? {
        url(host: host, port: port, path: "/keypress/\(key.rawValue)")
    }

    /// ECP keyboard entry: one keypress per character, `Lit_<char>` with the
    /// character percent-encoded (e.g. space -> Lit_%20, @ -> Lit_%40).
    public static func litPath(for character: Character) -> String {
        let allowed = CharacterSet.alphanumerics
        let encoded = String(character).addingPercentEncoding(withAllowedCharacters: allowed) ?? ""
        return "/keypress/Lit_\(encoded)"
    }

    public static func litURL(host: String, port: Int = defaultPort, character: Character) -> URL? {
        // Build manually so the % escapes in Lit_ survive intact.
        let trimmed = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        return URL(string: "http://\(trimmed):\(port)\(litPath(for: character))")
    }

    public static func deviceInfoURL(host: String, port: Int = defaultPort) -> URL? {
        url(host: host, port: port, path: "/query/device-info")
    }

    public static func appsURL(host: String, port: Int = defaultPort) -> URL? {
        url(host: host, port: port, path: "/query/apps")
    }

    public static func activeAppURL(host: String, port: Int = defaultPort) -> URL? {
        url(host: host, port: port, path: "/query/active-app")
    }

    public static func launchURL(host: String, port: Int = defaultPort, channelId: String) -> URL? {
        let safe = channelId.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? channelId
        return url(host: host, port: port, path: "/launch/\(safe)")
    }

    public static func channelIconURL(host: String, port: Int = defaultPort, channelId: String) -> URL? {
        let safe = channelId.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? channelId
        return url(host: host, port: port, path: "/query/icon/\(safe)")
    }

    public static func searchURL(host: String, port: Int = defaultPort, keyword: String) -> URL? {
        guard var components = baseURL(host: host, port: port).flatMap({ URLComponents(url: $0, resolvingAgainstBaseURL: false) }) else {
            return nil
        }
        components.path = "/search/browse"
        components.queryItems = [
            URLQueryItem(name: "keyword", value: keyword),
            URLQueryItem(name: "launch", value: "true")
        ]
        return components.url
    }

    // MARK: - IPv4 helpers / subnet scan

    public static func isValidIPv4(_ value: String) -> Bool {
        let parts = value.trimmingCharacters(in: .whitespacesAndNewlines).split(separator: ".")
        guard parts.count == 4 else { return false }
        for part in parts {
            guard !part.isEmpty, part.allSatisfy({ $0.isNumber }),
                  let number = Int(part), (0...255).contains(number) else { return false }
            // Reject leading zeros like 010 (ambiguous, never a real LAN entry).
            if part.count > 1 && part.first == "0" { return false }
        }
        return true
    }

    /// All host addresses in the /24 containing `localIP`, excluding the
    /// phone itself and the network/broadcast addresses.
    public static func subnetHosts(localIP: String) -> [String] {
        let trimmed = localIP.trimmingCharacters(in: .whitespacesAndNewlines)
        guard isValidIPv4(trimmed) else { return [] }
        let octets = trimmed.split(separator: ".").map(String.init)
        let prefix = octets[0...2].joined(separator: ".")
        return (1...254).map { "\(prefix).\($0)" }.filter { $0 != trimmed }
    }

    // MARK: - XML parsing

    public static func parseDeviceInfo(_ data: Data) -> RokuDeviceInfo? {
        let delegate = DeviceInfoParser()
        let parser = XMLParser(data: data)
        parser.delegate = delegate
        guard parser.parse(), delegate.sawRoot else { return nil }
        return delegate.info
    }

    public static func parseApps(_ data: Data) -> [RokuChannel] {
        let delegate = AppsParser()
        let parser = XMLParser(data: data)
        parser.delegate = delegate
        _ = parser.parse()
        return delegate.channels
    }
}

private final class DeviceInfoParser: NSObject, XMLParserDelegate {
    var info = RokuDeviceInfo()
    var sawRoot = false
    private var currentElement = ""
    private var currentText = ""

    func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName qName: String?, attributes attributeDict: [String: String] = [:]) {
        if elementName == "device-info" { sawRoot = true }
        currentElement = elementName
        currentText = ""
    }

    func parser(_ parser: XMLParser, foundCharacters string: String) {
        currentText += string
    }

    func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
        let value = currentText.trimmingCharacters(in: .whitespacesAndNewlines)
        switch elementName {
        case "friendly-device-name", "user-device-name": if info.friendlyName.isEmpty { info.friendlyName = value }
        case "model-name": info.modelName = value
        case "model-number": info.modelNumber = value
        case "serial-number": info.serialNumber = value
        case "device-id": info.deviceId = value
        case "software-version": info.softwareVersion = value
        case "vendor-name": info.vendorName = value
        case "network-type": info.networkType = value
        case "power-mode": info.powerMode = value
        case "ecp-setting-mode": info.ecpSettingMode = value
        case "is-tv": info.isTV = (value == "true")
        case "is-stick": info.isStick = (value == "true")
        case "supports-suspend": info.supportsSuspend = (value == "true")
        case "supports-find-remote": info.supportsFindRemote = (value == "true")
        case "supports-tv-power-control": info.supportsTVPowerControl = (value == "true")
        case "supports-audio-volume-control": info.supportsAudioVolumeControl = (value == "true")
        default: break
        }
        currentElement = ""
        currentText = ""
    }
}

private final class AppsParser: NSObject, XMLParserDelegate {
    var channels: [RokuChannel] = []
    private var current: RokuChannel?
    private var currentText = ""

    func parser(_ parser: XMLParser, didStartElement elementName: String, namespaceURI: String?, qualifiedName qName: String?, attributes attributeDict: [String: String] = [:]) {
        if elementName == "app" {
            current = RokuChannel(
                id: attributeDict["id"] ?? "",
                name: "",
                type: attributeDict["type"] ?? "",
                version: attributeDict["version"] ?? ""
            )
            currentText = ""
        }
    }

    func parser(_ parser: XMLParser, foundCharacters string: String) {
        if current != nil { currentText += string }
    }

    func parser(_ parser: XMLParser, didEndElement elementName: String, namespaceURI: String?, qualifiedName qName: String?) {
        if elementName == "app", var channel = current {
            channel.name = currentText.trimmingCharacters(in: .whitespacesAndNewlines)
            if !channel.id.isEmpty && !channel.name.isEmpty {
                channels.append(channel)
            }
            current = nil
            currentText = ""
        }
    }
}
