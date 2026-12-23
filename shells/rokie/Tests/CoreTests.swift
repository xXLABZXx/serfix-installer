// Rokie core tests — run on the macOS CI runner against mock_roku.py.
// Compiled together with RokuCore.swift as a plain executable; exits
// non-zero on the first failed check so the IPA build fails loudly.

import Foundation

var failures = 0
func check(_ condition: Bool, _ label: String) {
    if condition {
        print("PASS: \(label)")
    } else {
        print("FAIL: \(label)")
        failures += 1
    }
}
func checkEqual<T: Equatable>(_ actual: T, _ expected: T, _ label: String) {
    check(actual == expected, "\(label) (got \(actual), want \(expected))")
}

@main
struct RokieCoreTests {
static func main() async {
// MARK: - URL formation
checkEqual(RokuECP.keypressURL(host: "192.168.1.50", key: .home)?.absoluteString,
           "http://192.168.1.50:8060/keypress/Home", "keypress Home URL")
checkEqual(RokuECP.keypressURL(host: "192.168.1.50", key: .instantReplay)?.absoluteString,
           "http://192.168.1.50:8060/keypress/InstantReplay", "keypress InstantReplay URL")
checkEqual(RokuECP.deviceInfoURL(host: "10.0.0.7")?.absoluteString,
           "http://10.0.0.7:8060/query/device-info", "device-info URL")
checkEqual(RokuECP.appsURL(host: "10.0.0.7")?.absoluteString,
           "http://10.0.0.7:8060/query/apps", "apps URL")
checkEqual(RokuECP.launchURL(host: "10.0.0.7", channelId: "12")?.absoluteString,
           "http://10.0.0.7:8060/launch/12", "launch URL")
checkEqual(RokuECP.channelIconURL(host: "10.0.0.7", channelId: "837")?.absoluteString,
           "http://10.0.0.7:8060/query/icon/837", "channel icon URL")
check(RokuECP.keypressURL(host: "  ", key: .home) == nil, "empty host rejected")

// MARK: - Lit_ keyboard encoding
checkEqual(RokuECP.litPath(for: "a"), "/keypress/Lit_a", "Lit_ letter")
checkEqual(RokuECP.litPath(for: "Z"), "/keypress/Lit_Z", "Lit_ capital")
checkEqual(RokuECP.litPath(for: " "), "/keypress/Lit_%20", "Lit_ space")
checkEqual(RokuECP.litPath(for: "@"), "/keypress/Lit_%40", "Lit_ at-sign")
checkEqual(RokuECP.litPath(for: "'"), "/keypress/Lit_%27", "Lit_ apostrophe")
checkEqual(RokuECP.litURL(host: "192.168.1.50", character: " ")?.absoluteString,
           "http://192.168.1.50:8060/keypress/Lit_%20", "Lit_ URL keeps escape")

// MARK: - IPv4 / subnet
check(RokuECP.isValidIPv4("192.168.1.50"), "valid IPv4")
check(!RokuECP.isValidIPv4("192.168.1"), "short IPv4 rejected")
check(!RokuECP.isValidIPv4("192.168.1.999"), "out-of-range IPv4 rejected")
check(!RokuECP.isValidIPv4("roku.local"), "hostname rejected as IPv4")
let hosts = RokuECP.subnetHosts(localIP: "192.168.1.23")
checkEqual(hosts.count, 253, "subnet host count excludes self")
check(hosts.contains("192.168.1.1") && hosts.contains("192.168.1.254"), "subnet range")
check(!hosts.contains("192.168.1.23"), "subnet excludes phone")
check(RokuECP.subnetHosts(localIP: "bad").isEmpty, "bad IP gives no hosts")

// MARK: - XML parsing (fixtures shaped like real ECP responses)
let infoXML = """
<?xml version="1.0" encoding="UTF-8" ?>
<device-info>
  <serial-number>X00000MOCK01</serial-number>
  <device-id>MOCKDEVICE01</device-id>
  <vendor-name>Roku</vendor-name>
  <model-number>4802X</model-number>
  <model-name>Roku Ultra</model-name>
  <friendly-device-name>Living Room Roku</friendly-device-name>
  <software-version>14.1.4</software-version>
  <network-type>wifi</network-type>
  <power-mode>PowerOn</power-mode>
  <is-tv>true</is-tv>
  <is-stick>false</is-stick>
  <supports-suspend>true</supports-suspend>
</device-info>
"""
let info = RokuECP.parseDeviceInfo(Data(infoXML.utf8))
check(info != nil, "device-info parses")
checkEqual(info?.displayName, "Living Room Roku", "device display name")
checkEqual(info?.modelName, "Roku Ultra", "device model")
checkEqual(info?.modelNumber, "4802X", "device model number")
checkEqual(info?.serialNumber, "X00000MOCK01", "device serial")
checkEqual(info?.isTV, true, "device is-tv")
checkEqual(info?.powerMode, "PowerOn", "device power mode")
check(RokuECP.parseDeviceInfo(Data("<html>nope</html>".utf8)) == nil, "non-Roku XML rejected")
// Missing ecp-setting-mode (older firmware): no false warning.
checkEqual(info?.ecpSettingMode, "", "missing ecp-setting-mode stays empty")
checkEqual(info?.ecpAccessBlocked, false, "missing mode not blocked")
checkEqual(info?.ecpAccessAllowed, false, "missing mode not claimed allowed")

// MARK: - ecp-setting-mode / Network access (Roku OS 14.1+)
func infoWithMode(_ mode: String) -> RokuDeviceInfo? {
    RokuECP.parseDeviceInfo(Data("""
    <device-info>
      <friendly-device-name>TV</friendly-device-name>
      <ecp-setting-mode>\(mode)</ecp-setting-mode>
    </device-info>
    """.utf8))
}
checkEqual(infoWithMode("limited")?.ecpSettingMode, "limited", "limited mode parses")
checkEqual(infoWithMode("limited")?.ecpAccessBlocked, true, "limited blocks keys")
checkEqual(infoWithMode("disabled")?.ecpAccessBlocked, true, "disabled blocks keys")
checkEqual(infoWithMode("enabled")?.ecpAccessBlocked, false, "enabled does not block")
checkEqual(infoWithMode("enabled")?.ecpAccessAllowed, true, "enabled allowed")
checkEqual(infoWithMode("permissive")?.ecpAccessAllowed, true, "permissive allowed")
checkEqual(infoWithMode("Limited")?.ecpAccessBlocked, true, "mode case-insensitive")
checkEqual(infoWithMode("limited")?.ecpSettingLabel, "Limited — keys blocked", "limited label")
checkEqual(infoWithMode("enabled")?.ecpSettingLabel, "Enabled", "enabled label")

// MARK: - Control HTTP status messages
let forbidden = RokuECP.controlErrorMessage(statusCode: 403, action: "key")
check(forbidden?.contains("Network access is Limited") == true, "403 names Limited setting")
check(forbidden?.contains("Control by mobile apps > Network access > Enabled") == true, "403 gives exact TV path")
check(forbidden?.contains("physical remote") == true, "403 says use physical remote")
let serverError = RokuECP.controlErrorMessage(statusCode: 500, action: "key")
check(serverError?.contains("HTTP 500") == true, "500 stays informative")
check(serverError?.contains("Limited") == false, "500 not blamed on Limited")
check(RokuECP.controlErrorMessage(statusCode: 200, action: "key") == nil, "200 is success")
check(RokuECP.controlErrorMessage(statusCode: 204, action: "launch") == nil, "204 is success")

let appsXML = """
<?xml version="1.0" encoding="UTF-8" ?>
<apps>
  <app id="12" type="appl" version="5.2.100">Netflix</app>
  <app id="13" type="appl" version="8.1.0">Prime Video</app>
  <app id="tvinput.hdmi1" type="tvin" version="1.0.0">HDMI 1</app>
</apps>
"""
let channels = RokuECP.parseApps(Data(appsXML.utf8))
checkEqual(channels.count, 3, "apps count")
checkEqual(channels.first?.name, "Netflix", "first channel name")
checkEqual(channels.first?.id, "12", "first channel id")
checkEqual(channels.last?.type, "tvin", "tv input type kept")

// MARK: - Live mock-server round trip (started by build-rokie.sh)
let env = ProcessInfo.processInfo.environment
if let portText = env["ROKIE_MOCK_PORT"], let port = Int(portText) {
    print("Starting mock round trip on port \(port)…")
        let config = URLSessionConfiguration.ephemeral
            config.timeoutIntervalForRequest = 5
            config.timeoutIntervalForResource = 10
            let session = URLSession(configuration: config)
        do {
            // device-info over HTTP, parsed by the same core code the app uses
            let infoURL = RokuECP.deviceInfoURL(host: "127.0.0.1", port: port)!
            let (infoData, infoResponse) = try await session.data(from: infoURL)
            checkEqual((infoResponse as? HTTPURLResponse)?.statusCode, 200, "mock device-info HTTP 200")
            let liveInfo = RokuECP.parseDeviceInfo(infoData)
            checkEqual(liveInfo?.displayName, "Living Room Roku", "mock device-info name")
            checkEqual(liveInfo?.modelNumber, "4802X", "mock device-info model")
            checkEqual(liveInfo?.ecpSettingMode, "enabled", "mock ecp-setting-mode enabled")
            checkEqual(liveInfo?.ecpAccessBlocked, false, "mock enabled not blocked")

            // Same Roku with Network access Limited: queries answer,
            // but the parsed mode must flag keys as blocked.
            let limitedURL = URL(string: "http://127.0.0.1:\(port)/query/device-info?mode=limited")!
            let (limitedData, _) = try await session.data(from: limitedURL)
            let limitedInfo = RokuECP.parseDeviceInfo(limitedData)
            checkEqual(limitedInfo?.ecpSettingMode, "limited", "mock limited mode parses")
            checkEqual(limitedInfo?.ecpAccessBlocked, true, "mock limited blocks keys")

            let appsURL = RokuECP.appsURL(host: "127.0.0.1", port: port)!
            let (appsData, _) = try await session.data(from: appsURL)
            let liveChannels = RokuECP.parseApps(appsData)
            checkEqual(liveChannels.count, 4, "mock apps count")
            check(liveChannels.contains(where: { $0.name == "YouTube" && $0.id == "837" }), "mock apps has YouTube")

            // keypress + Lit_ + launch POSTs (verified via the mock log by the build script)
            for url in [
                RokuECP.keypressURL(host: "127.0.0.1", port: port, key: .home)!,
                RokuECP.keypressURL(host: "127.0.0.1", port: port, key: .volumeUp)!,
                RokuECP.litURL(host: "127.0.0.1", port: port, character: "h")!,
                RokuECP.litURL(host: "127.0.0.1", port: port, character: " ")!,
                RokuECP.launchURL(host: "127.0.0.1", port: port, channelId: "12")!
            ] {
                var request = URLRequest(url: url)
                request.httpMethod = "POST"
                let (_, response) = try await session.data(for: request)
                checkEqual((response as? HTTPURLResponse)?.statusCode, 200, "mock POST \(url.path) HTTP 200")
            }

            // Limited Network access simulation: keypress 403s, and the
            // app's message for it must name the setting + TV fix.
            var infoRequest = URLRequest(url: RokuECP.keypressURL(host: "127.0.0.1", port: port, key: .info)!)
            infoRequest.httpMethod = "POST"
            let (_, forbiddenResponse) = try await session.data(for: infoRequest)
            checkEqual((forbiddenResponse as? HTTPURLResponse)?.statusCode, 403, "mock limited keypress HTTP 403")
            check(RokuECP.controlErrorMessage(statusCode: 403, action: "key")?.contains("Network access > Enabled") == true,
                  "403 message carries the fix")
        } catch {
            check(false, "mock round trip threw: \(error)")
        }
} else {
    print("SKIP: ROKIE_MOCK_PORT not set, mock round trip not run")
}

if failures > 0 {
    print("ROKIE TESTS FAILED: \(failures) failure(s)")
    exit(1)
}
print("ROKIE TESTS PASSED")
}
}
