// Rokie — native iOS Roku remote by SERFIX.
// Clean-room Swift/SwiftUI rebuild inspired by RoMote (Android) by
// William Seemann, Apache License 2.0. See About tab / NOTICE.md.

import SwiftUI
import UIKit
import Foundation
import Network

// MARK: - Store

/// Resumes a continuation exactly once, from any queue.
final class ResumeGate {
    private let lock = NSLock()
    private var used = false
    func runOnce(_ block: () -> Void) {
        lock.lock()
        if used {
            lock.unlock()
            return
        }
        used = true
        lock.unlock()
        block()
    }
}

struct DiscoveredDevice: Identifiable {
    var host: String
    var info: RokuDeviceInfo
    var id: String { host }
}

@MainActor
final class RemoteStore: ObservableObject {
    @Published var host: String = ""
    @Published var deviceName: String = ""
    @Published var info: RokuDeviceInfo?
    @Published var connected: Bool = false
    @Published var channels: [RokuChannel] = []
    @Published var loadingChannels: Bool = false
    @Published var scanning: Bool = false
    @Published var scanStatus: String = ""
    @Published var discovered: [DiscoveredDevice] = []
    @Published var toast: String = ""
    /// Last rejected control request, exactly as reported to the user
    /// (key name + HTTP code), shown in Devices for diagnosis.
    @Published var lastRejection: String = ""
    @Published var iconCache: [String: Data] = [:]

    private let defaults = UserDefaults.standard

    init() {
        host = defaults.string(forKey: "rokie.host") ?? ""
        deviceName = defaults.string(forKey: "rokie.deviceName") ?? ""
        if !host.isEmpty {
            Task { await refresh(silent: true) }
        }
    }

    var hasDevice: Bool { !host.isEmpty }

    /// Only when device-info actually reports Limited/Disabled.
    /// A bare 403 has other causes (subnet/VPN, unsupported key) and
    /// must not trigger this assertion.
    var networkAccessBlocked: Bool {
        info?.ecpAccessBlocked ?? false
    }

    // TV-only key gating, from device-info. Unknown info = allow.
    var volumeKeysAllowed: Bool {
        guard let info = info else { return true }
        return info.isTV || info.supportsAudioVolumeControl == true
    }
    var powerKeyAllowed: Bool {
        guard let info = info else { return true }
        return info.isTV || info.supportsTVPowerControl == true
    }
    var tvOnlyKeysAllowed: Bool {
        guard let info = info else { return true }
        return info.isTV
    }
    var findRemoteAllowed: Bool {
        info?.supportsFindRemote != false
    }
    var displayName: String {
        if !deviceName.isEmpty { return deviceName }
        if hasDevice { return host }
        return "No Roku selected"
    }

    func showToast(_ message: String) {
        toast = message
    }

    private func makeSession(timeout: TimeInterval) -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = timeout
        config.timeoutIntervalForResource = timeout + 2
        config.waitsForConnectivity = false
        return URLSession(configuration: config)
    }

    // MARK: Transport — Wi-Fi-bound first, URLSession fallback
    //
    // With the SERFIX Clash/WireGuard VPN on, URLSession requests can
    // leave through the tunnel, so the Roku sees a non-LAN source
    // address. With Network access "Enabled" (same local network
    // only) it then answers device-info but 403s keypress. Binding
    // the connection to the Wi-Fi interface keeps the source address
    // on the LAN, like other remote apps. If the bound connection
    // fails outright, fall back to URLSession so nothing regresses.

    func ecpRequest(method: String, host targetHost: String, path: String,
                    timeout: TimeInterval = 4) async throws -> RokuECP.HTTPResponse {
        do {
            return try await Self.wifiBoundRequest(method: method, host: targetHost, path: path,
                                                   timeout: min(timeout, 3))
        } catch {
            // Fall through to URLSession below.
            _ = error
        }
        guard let url = URL(string: "http://\(targetHost):\(RokuECP.defaultPort)\(path)") else {
            throw URLError(.badURL)
        }
        let request = method == "POST" ? RokuECP.controlRequest(url: url) : URLRequest(url: url)
        let (data, response) = try await makeSession(timeout: timeout).data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        return RokuECP.HTTPResponse(statusCode: status, body: data)
    }

    private static func wifiBoundRequest(method: String, host: String, path: String,
                                         timeout: TimeInterval) async throws -> RokuECP.HTTPResponse {
        let parameters = NWParameters.tcp
        parameters.requiredInterfaceType = .wifi
        parameters.preferNoProxies = true
        guard let port = NWEndpoint.Port(rawValue: UInt16(RokuECP.defaultPort)) else {
            throw URLError(.badURL)
        }
        let connection = NWConnection(host: NWEndpoint.Host(host), port: port, using: parameters)
        let payload = RokuECP.httpRequestData(method: method, path: path, host: host)
        let queue = DispatchQueue(label: "rokie.ecp.wifi")

        return try await withCheckedThrowingContinuation { continuation in
            let gate = ResumeGate()
            var received = Data()

            func finish(_ result: Result<RokuECP.HTTPResponse, Error>) {
                gate.runOnce {
                    connection.cancel()
                    continuation.resume(with: result)
                }
            }

            queue.asyncAfter(deadline: .now() + timeout) {
                finish(.failure(URLError(.timedOut)))
            }

            func receiveMore() {
                connection.receive(minimumIncompleteLength: 1, maximumLength: 65_536) { data, _, isComplete, error in
                    if let data = data, !data.isEmpty {
                        received.append(data)
                    }
                    if let error = error {
                        if let parsed = RokuECP.parseHTTPResponse(received) {
                            finish(.success(parsed))
                        } else {
                            finish(.failure(error))
                        }
                        return
                    }
                    if isComplete {
                        if let parsed = RokuECP.parseHTTPResponse(received) {
                            finish(.success(parsed))
                        } else {
                            finish(.failure(URLError(.badServerResponse)))
                        }
                        return
                    }
                    receiveMore()
                }
            }

            connection.stateUpdateHandler = { state in
                switch state {
                case .ready:
                    connection.send(content: payload, completion: .contentProcessed { error in
                        if let error = error {
                            finish(.failure(error))
                        } else {
                            receiveMore()
                        }
                    })
                case .failed(let error):
                    finish(.failure(error))
                case .cancelled:
                    finish(.failure(URLError(.cancelled)))
                default:
                    break
                }
            }
            connection.start(queue: queue)
        }
    }

    private func friendlyError(_ error: Error) -> String {
        if let urlError = error as? URLError {
            switch urlError.code {
            case .timedOut:
                return "Roku didn't answer. Same Wi-Fi? Is it awake?"
            case .cannotConnectToHost, .cannotFindHost, .networkConnectionLost:
                return "Can't reach the Roku. Check Wi-Fi, and on the Roku set Settings > System > Advanced system settings > Control by mobile apps > Network access to Enabled."
            case .notConnectedToInternet:
                return "iPhone isn't on Wi-Fi. Join the same Wi-Fi as your Roku."
            default:
                break
            }
        }
        return "Couldn't reach the Roku. If iOS asked for Local Network access, allow it in Settings > Privacy & Security > Local Network > Rokie."
    }

    /// Checks a control endpoint's HTTP status. Returns true on success.
    /// Any HTTP answer means the Roku is reachable, so `connected` stays
    /// true — a 403 is the Limited Network access setting, not a
    /// disconnect. Shows the specific fix for 403.
    @discardableResult
    private func handleControlResponse(statusCode: Int, action: String) -> Bool {
        connected = true
        if let message = RokuECP.controlErrorMessage(statusCode: statusCode, action: action) {
            lastRejection = message
            showToast(message)
            return false
        }
        return true
    }

    // MARK: Keypress / text / launch / search

    func send(_ key: RokuKey) {
        guard hasDevice else {
            showToast("Pick a Roku first (Devices tab).")
            return
        }
        // Don't send keys this model is known to reject.
        if key.isVolumeKey && !volumeKeysAllowed {
            showToast("\(key.rawValue) is Roku-TV-only — \(displayName) is a streaming player, so Rokie didn't send it. Control volume on the TV/receiver.")
            return
        }
        if key.isPowerKey && !powerKeyAllowed {
            showToast("\(key.rawValue) is Roku-TV-only — \(displayName) is a streaming player, so Rokie didn't send it.")
            return
        }
        if key.isTVOnly && !key.isVolumeKey && !key.isPowerKey && !tvOnlyKeysAllowed {
            showToast("\(key.rawValue) is Roku-TV-only — \(displayName) is a streaming player, so Rokie didn't send it.")
            return
        }
        if key == .findRemote && !findRemoteAllowed {
            showToast("FindRemote isn't supported by \(displayName), so Rokie didn't send it.")
            return
        }
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
        Task {
            do {
                let response = try await ecpRequest(method: "POST", host: host, path: "/keypress/\(key.rawValue)")
                handleControlResponse(statusCode: response.statusCode, action: key.rawValue)
            } catch {
                connected = false
                showToast(friendlyError(error))
            }
        }
    }

    func sendText(_ text: String, thenEnter: Bool) {
        guard hasDevice else {
            showToast("Pick a Roku first (Devices tab).")
            return
        }
        guard !text.isEmpty else { return }
        let targetHost = host
        Task {
            do {
                for character in text {
                    let response = try await ecpRequest(method: "POST", host: targetHost, path: RokuECP.litPath(for: character))
                    // Stop at the first rejection — don't keep typing
                    // into the void or claim success.
                    if !handleControlResponse(statusCode: response.statusCode, action: "Lit_\(character)") { return }
                }
                if thenEnter {
                    let response = try await ecpRequest(method: "POST", host: targetHost, path: "/keypress/Enter")
                    if !handleControlResponse(statusCode: response.statusCode, action: RokuKey.enter.rawValue) { return }
                }
                connected = true
                showToast("Sent to \(displayName).")
            } catch {
                connected = false
                showToast(friendlyError(error))
            }
        }
    }

    func searchRoku(_ keyword: String) {
        guard hasDevice else {
            showToast("Pick a Roku first (Devices tab).")
            return
        }
        Task {
            do {
                var components = URLComponents()
                components.path = "/search/browse"
                components.queryItems = [URLQueryItem(name: "keyword", value: keyword),
                                         URLQueryItem(name: "launch", value: "true")]
                let path = components.percentEncodedPath + "?" + (components.percentEncodedQuery ?? "")
                let response = try await ecpRequest(method: "POST", host: host, path: path, timeout: 5)
                if handleControlResponse(statusCode: response.statusCode, action: "search") {
                    showToast("Searching Roku for \"\(keyword)\"…")
                }
            } catch {
                connected = false
                showToast(friendlyError(error))
            }
        }
    }

    func launch(_ channel: RokuChannel) {
        guard hasDevice else {
            showToast("Pick a Roku first (Devices tab).")
            return
        }
        UIImpactFeedbackGenerator(style: .medium).impactOccurred()
        Task {
            do {
                let response = try await ecpRequest(method: "POST", host: host, path: "/launch/\(channel.id)", timeout: 5)
                if handleControlResponse(statusCode: response.statusCode, action: "launch \(channel.name)") {
                    showToast("Opening \(channel.name)…")
                }
            } catch {
                connected = false
                showToast(friendlyError(error))
            }
        }
    }

    // MARK: Connect / refresh / channels

    func refresh(silent: Bool = false) async {
        guard hasDevice else { return }
        do {
            let response = try await ecpRequest(method: "GET", host: host, path: "/query/device-info")
            if response.statusCode >= 400 {
                // Reachable but refusing even queries (e.g. Disabled).
                handleControlResponse(statusCode: response.statusCode, action: "device-info")
                return
            }
            if let parsed = RokuECP.parseDeviceInfo(response.body) {
                info = parsed
                deviceName = parsed.displayName
                defaults.set(deviceName, forKey: "rokie.deviceName")
                connected = true
                if channels.isEmpty { await loadChannels() }
            } else if !silent {
                showToast("That device didn't answer like a Roku.")
            }
        } catch {
            connected = false
            if !silent { showToast(friendlyError(error)) }
        }
    }

    func loadChannels() async {
        guard hasDevice else { return }
        loadingChannels = true
        defer { loadingChannels = false }
        do {
            let response = try await ecpRequest(method: "GET", host: host, path: "/query/apps", timeout: 6)
            if response.statusCode >= 400 {
                handleControlResponse(statusCode: response.statusCode, action: "channel list")
                return
            }
            let parsed = RokuECP.parseApps(response.body)
            if !parsed.isEmpty {
                channels = parsed.sorted { $0.name.lowercased() < $1.name.lowercased() }
                connected = true
            }
        } catch {
            connected = false
            showToast(friendlyError(error))
        }
    }

    func connect(host newHost: String) {
        let trimmed = newHost.trimmingCharacters(in: .whitespacesAndNewlines)
        guard RokuECP.isValidIPv4(trimmed) else {
            showToast("Enter the Roku's IP address, like 192.168.1.50.")
            return
        }
        Task {
            do {
                let response = try await ecpRequest(method: "GET", host: trimmed, path: "/query/device-info")
                if response.statusCode >= 400 {
                    handleControlResponse(statusCode: response.statusCode, action: "device-info")
                    return
                }
                guard let parsed = RokuECP.parseDeviceInfo(response.body) else {
                    showToast("No Roku answered at \(trimmed).")
                    return
                }
                host = trimmed
                info = parsed
                deviceName = parsed.displayName
                connected = true
                channels = []
                defaults.set(host, forKey: "rokie.host")
                defaults.set(deviceName, forKey: "rokie.deviceName")
                if parsed.ecpAccessBlocked {
                    showToast("Found \(parsed.displayName), but its Network access is Limited so keys are blocked. " + RokuECP.networkAccessFix)
                } else {
                    showToast("Connected to \(parsed.displayName).")
                }
                await loadChannels()
            } catch {
                showToast(friendlyError(error))
            }
        }
    }

    func fetchIcon(for channel: RokuChannel) async {
        guard hasDevice, iconCache[channel.id] == nil else { return }
        if let response = try? await ecpRequest(method: "GET", host: host,
                                                 path: "/query/icon/\(channel.id)", timeout: 5),
           response.statusCode == 200, !response.body.isEmpty {
            iconCache[channel.id] = response.body
        }
    }

    func forgetDevice() {
        host = ""
        deviceName = ""
        info = nil
        connected = false
        lastRejection = ""
        channels = []
        iconCache = [:]
        defaults.removeObject(forKey: "rokie.host")
        defaults.removeObject(forKey: "rokie.deviceName")
        showToast("Device forgotten.")
    }

    // MARK: Discovery (unicast subnet scan — no multicast entitlement needed)

    func scan() {
        guard !scanning else { return }
        guard let localIP = Self.localIPv4() else {
            scanStatus = "No Wi-Fi address found. Join the same Wi-Fi as your Roku, then scan again. You can also type the Roku's IP below."
            return
        }
        let hosts = RokuECP.subnetHosts(localIP: localIP)
        scanning = true
        discovered = []
        scanStatus = "Scanning your Wi-Fi (\(localIP)) for Roku devices…"
        Task {
            let session = makeSession(timeout: 0.9)
            var found: [DiscoveredDevice] = []
            var scanned = 0
            let batchSize = 32
            var index = 0
            while index < hosts.count {
                let batch = Array(hosts[index..<min(index + batchSize, hosts.count)])
                index += batch.count
                let results = await withTaskGroup(of: DiscoveredDevice?.self) { group in
                    for candidate in batch {
                        group.addTask {
                            guard let url = RokuECP.deviceInfoURL(host: candidate) else { return nil }
                            do {
                                var request = URLRequest(url: url)
                                request.timeoutInterval = 0.9
                                let (data, response) = try await session.data(for: request)
                                guard let http = response as? HTTPURLResponse, http.statusCode == 200,
                                      let parsed = RokuECP.parseDeviceInfo(data) else { return nil }
                                return DiscoveredDevice(host: candidate, info: parsed)
                            } catch {
                                return nil
                            }
                        }
                    }
                    var collected: [DiscoveredDevice] = []
                    for await result in group {
                        if let result = result { collected.append(result) }
                    }
                    return collected
                }
                found.append(contentsOf: results)
                scanned += batch.count
                discovered = found.sorted { $0.info.displayName < $1.info.displayName }
                scanStatus = "Scanning… \(scanned)/\(hosts.count) addresses, \(found.count) Roku found."
            }
            scanning = false
            if found.isEmpty {
                scanStatus = "No Roku found. Check: same Wi-Fi as the Roku, Roku awake, Network access set to Enabled (Roku Settings > System > Advanced system settings > Control by mobile apps > Network access), and Rokie allowed under iPhone Settings > Privacy & Security > Local Network. Or type the IP manually below."
            } else {
                scanStatus = "Found \(found.count) Roku device\(found.count == 1 ? "" : "s"). Tap one to connect."
            }
        }
    }

    static func localIPv4() -> String? {
        var address: String?
        var interfaces: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&interfaces) == 0, let first = interfaces else { return nil }
        defer { freeifaddrs(interfaces) }
        var pointer: UnsafeMutablePointer<ifaddrs>? = first
        while let current = pointer {
            let interface = current.pointee
            if interface.ifa_addr.pointee.sa_family == UInt8(AF_INET) {
                let name = String(cString: interface.ifa_name)
                if name == "en0" {
                    var hostname = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                    getnameinfo(interface.ifa_addr, socklen_t(interface.ifa_addr.pointee.sa_len),
                                &hostname, socklen_t(hostname.count), nil, 0, NI_NUMERICHOST)
                    address = String(cString: hostname)
                }
            }
            pointer = interface.ifa_next
        }
        return address
    }
}

// MARK: - Theme

enum Theme {
    static let pink = Color(red: 0.88, green: 0.06, blue: 0.60)
    static let violet = Color(red: 0.49, green: 0.23, blue: 0.93)
    static var gradient: LinearGradient {
        LinearGradient(colors: [pink, violet], startPoint: .topLeading, endPoint: .bottomTrailing)
    }
    static var background: LinearGradient {
        LinearGradient(colors: [Color.black, Color(red: 0.07, green: 0.03, blue: 0.12)],
                       startPoint: .top, endPoint: .bottom)
    }
    static let glass = Color.white.opacity(0.08)
    static let glassBorder = Color.white.opacity(0.14)
}

struct GlassCard<Content: View>: View {
    @ViewBuilder var content: Content
    var body: some View {
        content
            .padding(16)
            .background(Theme.glass)
            .cornerRadius(20)
            .overlay(RoundedRectangle(cornerRadius: 20).stroke(Theme.glassBorder, lineWidth: 1))
    }
}

/// Persistent warning shown while the Roku's Network access setting
/// (Limited/Disabled) blocks control keys. Not a toast — it stays
/// until device-info reports Enabled/Permissive again.
struct NetworkAccessBanner: View {
    var mode: String
    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 22))
                .foregroundColor(.orange)
            VStack(alignment: .leading, spacing: 4) {
                Text(RokuECP.networkAccessBlockedTitle)
                    .font(.system(size: 16, weight: .bold))
                    .foregroundColor(.white)
                Text(RokuECP.networkAccessBlockedBody(mode: mode))
                    .font(.system(size: 14))
                    .foregroundColor(.white.opacity(0.85))
                Text("Then come back here and tap Refresh in Devices.")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(.orange)
            }
            Spacer()
        }
        .padding(16)
        .background(Color.orange.opacity(0.14))
        .cornerRadius(20)
        .overlay(RoundedRectangle(cornerRadius: 20).stroke(Color.orange.opacity(0.55), lineWidth: 1))
    }
}

struct RemoteButton: View {
    var systemImage: String? = nil
    var text: String? = nil
    var label: String = ""
    var accent: Bool = false
    var danger: Bool = false
    var isDisabled: Bool = false
    var height: CGFloat = 58
    var action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 2) {
                if let systemImage = systemImage {
                    Image(systemName: systemImage)
                        .font(.system(size: 22, weight: .semibold))
                }
                if let text = text {
                    Text(text)
                        .font(.system(size: 22, weight: .bold))
                }
                if !label.isEmpty {
                    Text(label)
                        .font(.system(size: 10, weight: .semibold))
                        .opacity(0.75)
                }
            }
            .foregroundColor(danger ? Color.red : .white)
            .frame(maxWidth: .infinity)
            .frame(height: height)
            .background(accent ? AnyView(Theme.gradient) : AnyView(Theme.glass))
            .cornerRadius(18)
            .overlay(RoundedRectangle(cornerRadius: 18).stroke(Theme.glassBorder, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .disabled(isDisabled)
        .opacity(isDisabled ? 0.35 : 1)
    }
}

// MARK: - App

@main
struct RokieApp: App {
    @StateObject private var store = RemoteStore()

    init() {
        let appearance = UITabBarAppearance()
        appearance.configureWithOpaqueBackground()
        appearance.backgroundColor = UIColor.black
        UITabBar.appearance().standardAppearance = appearance
        UITabBar.appearance().scrollEdgeAppearance = appearance
    }

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(store)
                .preferredColorScheme(.dark)
        }
    }
}

struct ContentView: View {
    @EnvironmentObject var store: RemoteStore
    @State private var selection = 0
    @State private var showRemoteAccessHelp = false

    var body: some View {
        ZStack(alignment: .bottom) {
            TabView(selection: $selection) {
                RemoteView(selection: $selection)
                    .tabItem { Label("Remote", systemImage: "tv") }
                    .tag(0)
                ChannelsView()
                    .tabItem { Label("Channels", systemImage: "square.grid.2x2") }
                    .tag(1)
                DevicesView(selection: $selection)
                    .tabItem { Label("Devices", systemImage: "wifi") }
                    .tag(2)
                AboutView()
                    .tabItem { Label("About", systemImage: "info.circle") }
                    .tag(3)
            }
            .accentColor(Theme.pink)

            if !store.toast.isEmpty {
                Text(store.toast)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundColor(.white)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 12)
                    .background(Color.black.opacity(0.88))
                    .cornerRadius(16)
                    .overlay(RoundedRectangle(cornerRadius: 16).stroke(Theme.pink.opacity(0.6), lineWidth: 1))
                    .padding(.horizontal, 20)
                    .padding(.bottom, 64)
                    .transition(.opacity)
            }
        }
        .sheet(isPresented: $showRemoteAccessHelp) {
            RemoteAccessHelpView()
        }
        .onAppear {
            // First run: Roku blocks third-party remotes by default,
            // so explain the on-TV setting before the first 403.
            if !UserDefaults.standard.bool(forKey: "rokie.sawRemoteAccessHelp") {
                showRemoteAccessHelp = true
            }
        }
        .onChange(of: store.toast) { newValue in
            guard !newValue.isEmpty else { return }
            Task {
                // Long fix-it messages need time to read.
                let seconds: UInt64 = newValue.count > 90 ? 9 : 3
                try? await Task.sleep(nanoseconds: seconds * 1_000_000_000)
                if store.toast == newValue { store.toast = "" }
            }
        }
    }
}

struct ScreenHeader: View {
    @EnvironmentObject var store: RemoteStore
    var title: String

    var body: some View {
        HStack(alignment: .center) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 30, weight: .heavy))
                    .foregroundColor(.white)
                HStack(spacing: 6) {
                    Circle()
                        .fill(store.networkAccessBlocked ? Color.orange : (store.connected ? Color.green : Color.gray))
                        .frame(width: 9, height: 9)
                    Text(store.hasDevice ? "\(store.displayName) · \(store.host)" : "No Roku selected")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundColor(.white.opacity(0.7))
                        .lineLimit(1)
                }
            }
            Spacer()
            Text("R")
                .font(.system(size: 22, weight: .heavy))
                .foregroundColor(.white)
                .frame(width: 46, height: 46)
                .background(Theme.gradient)
                .cornerRadius(14)
        }
    }
}

// MARK: - Remote access help (first run)

/// Own-wording explainer, equivalent to RoMote's first-run dialog:
/// Roku blocks third-party remotes by default.
struct RemoteAccessHelpView: View {
    @Environment(\.presentationMode) var presentationMode

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            ScrollView {
                VStack(spacing: 16) {
                    HStack {
                        Text("Before you start")
                            .font(.system(size: 26, weight: .heavy))
                            .foregroundColor(.white)
                        Spacer()
                        Text("R")
                            .font(.system(size: 22, weight: .heavy))
                            .foregroundColor(.white)
                            .frame(width: 46, height: 46)
                            .background(Theme.gradient)
                            .cornerRadius(14)
                    }
                    GlassCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Roku blocks third-party remotes by default")
                                .font(.system(size: 19, weight: .bold))
                                .foregroundColor(.white)
                            Text("Out of the box, a Roku's Network access is Limited. Rokie can still find the Roku, and some things may work, but remote keys get rejected. One setting on the TV fixes it — Rokie can't change it for you.")
                                .foregroundColor(.white.opacity(0.85))
                            VStack(alignment: .leading, spacing: 8) {
                                helpStep("1", "Grab the Roku's physical remote.")
                                helpStep("2", "Settings > System > Advanced system settings > Control by mobile apps > Network access.")
                                helpStep("3", "Choose Enabled if your phone is on the same Wi-Fi as the Roku. Choose Permissive if you use a VPN or a different network/subnet.")
                            }
                            Text("Also keep your iPhone on the same Wi-Fi as the Roku, and allow Local Network access if iOS asks. Volume, power, input and channel keys only work on Roku TVs.")
                                .foregroundColor(.white.opacity(0.75))
                                .font(.system(size: 14))
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    Button(action: {
                        UserDefaults.standard.set(true, forKey: "rokie.sawRemoteAccessHelp")
                        presentationMode.wrappedValue.dismiss()
                    }) {
                        Text("Got it")
                            .font(.system(size: 17, weight: .bold))
                            .foregroundColor(.white)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 15)
                            .background(Theme.gradient)
                            .cornerRadius(16)
                    }
                }
                .padding(20)
                .padding(.bottom, 40)
            }
        }
    }

    private func helpStep(_ number: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(number)
                .font(.system(size: 13, weight: .heavy))
                .foregroundColor(.white)
                .frame(width: 24, height: 24)
                .background(Theme.gradient)
                .cornerRadius(12)
            Text(text)
                .foregroundColor(.white.opacity(0.9))
                .font(.system(size: 15))
            Spacer()
        }
    }
}

// MARK: - Remote

struct RemoteView: View {
    @EnvironmentObject var store: RemoteStore
    @Binding var selection: Int
    @State private var showKeyboard = false
    @State private var confirmPower = false

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            ScrollView {
                VStack(spacing: 16) {
                    ScreenHeader(title: "Rokie")

                    if store.networkAccessBlocked {
                        NetworkAccessBanner(mode: store.info?.ecpSettingMode ?? "limited")
                    }

                    if !store.hasDevice {
                        GlassCard {
                            VStack(spacing: 10) {
                                Image(systemName: "tv")
                                    .font(.system(size: 34))
                                    .foregroundColor(Theme.pink)
                                Text("Connect your Roku")
                                    .font(.system(size: 19, weight: .bold))
                                    .foregroundColor(.white)
                                Text("Same Wi-Fi as your Roku, then scan or type its IP address.")
                                    .font(.system(size: 14))
                                    .foregroundColor(.white.opacity(0.7))
                                    .multilineTextAlignment(.center)
                                Button("Find my Roku") { selection = 2 }
                                    .font(.system(size: 16, weight: .bold))
                                    .foregroundColor(.white)
                                    .padding(.horizontal, 22)
                                    .padding(.vertical, 12)
                                    .background(Theme.gradient)
                                    .cornerRadius(16)
                            }
                            .frame(maxWidth: .infinity)
                        }
                    }

                    HStack(spacing: 12) {
                        RemoteButton(systemImage: "arrow.uturn.backward", label: "Back") { store.send(.back) }
                        RemoteButton(text: "*", label: "Options") { store.send(.info) }
                        RemoteButton(systemImage: "house.fill", label: "Home") { store.send(.home) }
                        RemoteButton(systemImage: "power", label: "Power", danger: true, isDisabled: !store.powerKeyAllowed) { confirmPower = true }
                    }

                    // D-pad
                    VStack(spacing: 10) {
                        HStack(spacing: 10) {
                            Color.clear.frame(maxWidth: .infinity).frame(height: 74)
                            RemoteButton(systemImage: "chevron.up", height: 74) { store.send(.up) }
                            Color.clear.frame(maxWidth: .infinity).frame(height: 74)
                        }
                        HStack(spacing: 10) {
                            RemoteButton(systemImage: "chevron.left", height: 74) { store.send(.left) }
                            Button(action: { store.send(.select) }) {
                                Text("OK")
                                    .font(.system(size: 26, weight: .heavy))
                                    .foregroundColor(.white)
                                    .frame(maxWidth: .infinity)
                                    .frame(height: 74)
                                    .background(Theme.gradient)
                                    .cornerRadius(37)
                                    .overlay(RoundedRectangle(cornerRadius: 37).stroke(Color.white.opacity(0.35), lineWidth: 1))
                            }
                            .buttonStyle(.plain)
                            RemoteButton(systemImage: "chevron.right", height: 74) { store.send(.right) }
                        }
                        HStack(spacing: 10) {
                            Color.clear.frame(maxWidth: .infinity).frame(height: 74)
                            RemoteButton(systemImage: "chevron.down", height: 74) { store.send(.down) }
                            Color.clear.frame(maxWidth: .infinity).frame(height: 74)
                        }
                    }

                    HStack(spacing: 12) {
                        RemoteButton(systemImage: "backward.fill", label: "Rewind") { store.send(.rev) }
                        RemoteButton(systemImage: "playpause.fill", label: "Play / Pause", accent: true) { store.send(.play) }
                        RemoteButton(systemImage: "forward.fill", label: "Fast fwd") { store.send(.fwd) }
                    }

                    HStack(spacing: 12) {
                        RemoteButton(systemImage: "arrow.counterclockwise", label: "Replay") { store.send(.instantReplay) }
                        RemoteButton(systemImage: "keyboard", label: "Keyboard") { showKeyboard = true }
                        RemoteButton(systemImage: "magnifyingglass", label: "Find remote", isDisabled: !store.findRemoteAllowed) { store.send(.findRemote) }
                    }

                    HStack(spacing: 12) {
                        RemoteButton(systemImage: "speaker.slash.fill", label: "Mute", isDisabled: !store.volumeKeysAllowed) { store.send(.volumeMute) }
                        RemoteButton(systemImage: "speaker.wave.1.fill", label: "Vol −", isDisabled: !store.volumeKeysAllowed) { store.send(.volumeDown) }
                        RemoteButton(systemImage: "speaker.wave.3.fill", label: "Vol +", isDisabled: !store.volumeKeysAllowed) { store.send(.volumeUp) }
                    }

                    HStack(spacing: 12) {
                        RemoteButton(systemImage: "chevron.up", label: "Channel +", isDisabled: !store.tvOnlyKeysAllowed) { store.send(.channelUp) }
                        RemoteButton(systemImage: "chevron.down", label: "Channel −", isDisabled: !store.tvOnlyKeysAllowed) { store.send(.channelDown) }
                    }

                    if store.hasDevice && (!store.volumeKeysAllowed || !store.tvOnlyKeysAllowed || !store.powerKeyAllowed) {
                        Text("Greyed-out keys are Roku-TV-only — \(store.displayName) is a streaming player, so it would reject them.")
                            .font(.system(size: 13))
                            .foregroundColor(.white.opacity(0.65))
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }

                    VStack(alignment: .leading, spacing: 10) {
                        Text("TV inputs")
                            .font(.system(size: 14, weight: .bold))
                            .foregroundColor(.white.opacity(0.8))
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 10) {
                                inputChip("HDMI 1", .inputHDMI1)
                                inputChip("HDMI 2", .inputHDMI2)
                                inputChip("HDMI 3", .inputHDMI3)
                                inputChip("HDMI 4", .inputHDMI4)
                                inputChip("AV", .inputAV1)
                                inputChip("Tuner", .inputTuner)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(20)
                .padding(.bottom, 100)
            }
        }
        .alert(isPresented: $confirmPower) {
            Alert(
                title: Text("Power"),
                message: Text("Send the power key to \(store.displayName)?"),
                primaryButton: .destructive(Text("Power")) { store.send(store.info?.powerMode == "PowerOn" ? .powerOff : .powerOn) },
                secondaryButton: .cancel()
            )
        }
        .sheet(isPresented: $showKeyboard) {
            KeyboardSheet()
                .environmentObject(store)
        }
    }

    private func inputChip(_ title: String, _ key: RokuKey) -> some View {
        Button(action: { store.send(key) }) {
            Text(title)
                .font(.system(size: 14, weight: .semibold))
                .foregroundColor(.white)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
                .background(Theme.glass)
                .cornerRadius(14)
                .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.glassBorder, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .disabled(!store.tvOnlyKeysAllowed)
        .opacity(store.tvOnlyKeysAllowed ? 1 : 0.35)
    }
}

struct KeyboardSheet: View {
    @EnvironmentObject var store: RemoteStore
    @Environment(\.presentationMode) var presentationMode
    @State private var text = ""

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            VStack(spacing: 16) {
                HStack {
                    Text("Keyboard")
                        .font(.system(size: 24, weight: .heavy))
                        .foregroundColor(.white)
                    Spacer()
                    Button("Done") { presentationMode.wrappedValue.dismiss() }
                        .foregroundColor(Theme.pink)
                        .font(.system(size: 16, weight: .bold))
                }
                Text("Type here, then send it to \(store.displayName). Open a search or sign-in box on the Roku first.")
                    .font(.system(size: 14))
                    .foregroundColor(.white.opacity(0.7))
                    .frame(maxWidth: .infinity, alignment: .leading)

                TextField("Type to send…", text: $text)
                    .foregroundColor(.white)
                    .padding(14)
                    .background(Theme.glass)
                    .cornerRadius(16)
                    .overlay(RoundedRectangle(cornerRadius: 16).stroke(Theme.glassBorder, lineWidth: 1))
                    .autocapitalization(.none)
                    .disableAutocorrection(true)

                Button(action: { store.sendText(text, thenEnter: false) }) {
                    Text("Send text")
                        .font(.system(size: 16, weight: .bold))
                        .foregroundColor(.white)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 14)
                        .background(Theme.gradient)
                        .cornerRadius(16)
                }
                Button(action: { store.sendText(text, thenEnter: true) }) {
                    Text("Send + Enter")
                        .font(.system(size: 16, weight: .bold))
                        .foregroundColor(.white)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 14)
                        .background(Theme.glass)
                        .cornerRadius(16)
                        .overlay(RoundedRectangle(cornerRadius: 16).stroke(Theme.glassBorder, lineWidth: 1))
                }
                HStack(spacing: 12) {
                    RemoteButton(systemImage: "delete.left", label: "Backspace") { store.send(.backspace) }
                    RemoteButton(systemImage: "return", label: "Enter") { store.send(.enter) }
                }
                Button(action: {
                    if text.trimmingCharacters(in: .whitespaces).isEmpty {
                        store.showToast("Type something to search for first.")
                    } else {
                        store.searchRoku(text)
                    }
                }) {
                    HStack {
                        Image(systemName: "magnifyingglass")
                        Text("Search Roku for this")
                    }
                    .font(.system(size: 16, weight: .bold))
                    .foregroundColor(.white)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 14)
                    .background(Theme.glass)
                    .cornerRadius(16)
                    .overlay(RoundedRectangle(cornerRadius: 16).stroke(Theme.glassBorder, lineWidth: 1))
                }
                Spacer()
            }
            .padding(20)
        }
    }
}

// MARK: - Channels

struct ChannelsView: View {
    @EnvironmentObject var store: RemoteStore
    @State private var filter = ""

    private var visibleChannels: [RokuChannel] {
        if filter.isEmpty { return store.channels }
        return store.channels.filter { $0.name.lowercased().contains(filter.lowercased()) }
    }

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            ScrollView {
                VStack(spacing: 16) {
                    ScreenHeader(title: "Channels")

                    if store.networkAccessBlocked {
                        NetworkAccessBanner(mode: store.info?.ecpSettingMode ?? "limited")
                    }

                    if !store.hasDevice {
                        GlassCard {
                            Text("Connect a Roku in the Devices tab and its channels will show up here.")
                                .foregroundColor(.white.opacity(0.8))
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    } else {
                        HStack(spacing: 10) {
                            HStack {
                                Image(systemName: "magnifyingglass")
                                    .foregroundColor(.white.opacity(0.6))
                                TextField("Filter channels", text: $filter)
                                    .foregroundColor(.white)
                                    .autocapitalization(.none)
                                    .disableAutocorrection(true)
                            }
                            .padding(12)
                            .background(Theme.glass)
                            .cornerRadius(14)
                            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.glassBorder, lineWidth: 1))

                            Button(action: { Task { await store.loadChannels() } }) {
                                Image(systemName: "arrow.clockwise")
                                    .font(.system(size: 18, weight: .semibold))
                                    .foregroundColor(.white)
                                    .frame(width: 48, height: 48)
                                    .background(Theme.gradient)
                                    .cornerRadius(14)
                            }
                            .buttonStyle(.plain)
                        }

                        if store.loadingChannels {
                            ProgressView()
                                .progressViewStyle(CircularProgressViewStyle(tint: Theme.pink))
                                .padding(.top, 24)
                            Text("Loading channels…")
                                .foregroundColor(.white.opacity(0.7))
                        } else if visibleChannels.isEmpty {
                            GlassCard {
                                Text(store.channels.isEmpty
                                     ? "No channels loaded yet. Tap refresh — the Roku has to be awake and on the same Wi-Fi."
                                     : "No channels match \"\(filter)\".")
                                    .foregroundColor(.white.opacity(0.8))
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                        } else {
                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 104), spacing: 14)], spacing: 14) {
                                ForEach(visibleChannels) { channel in
                                    Button(action: { store.launch(channel) }) {
                                        VStack(spacing: 8) {
                                            channelIcon(channel)
                                                .frame(width: 84, height: 56)
                                                .cornerRadius(12)
                                                .clipped()
                                            Text(channel.name)
                                                .font(.system(size: 13, weight: .semibold))
                                                .foregroundColor(.white)
                                                .lineLimit(2)
                                                .multilineTextAlignment(.center)
                                        }
                                        .frame(maxWidth: .infinity)
                                        .padding(.vertical, 14)
                                        .padding(.horizontal, 8)
                                        .background(Theme.glass)
                                        .cornerRadius(18)
                                        .overlay(RoundedRectangle(cornerRadius: 18).stroke(Theme.glassBorder, lineWidth: 1))
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                    }
                }
                .padding(20)
                .padding(.bottom, 100)
            }
        }
        .onAppear {
            if store.hasDevice && store.channels.isEmpty && !store.loadingChannels {
                Task { await store.loadChannels() }
            }
        }
    }

    @ViewBuilder
    private func channelIcon(_ channel: RokuChannel) -> some View {
        // Fetched through the Wi-Fi-bound transport, not AsyncImage —
        // URLSession image loads can go through the VPN tunnel.
        if let data = store.iconCache[channel.id], let uiImage = UIImage(data: data) {
            Image(uiImage: uiImage).resizable().aspectRatio(contentMode: .fill)
        } else {
            iconFallback(channel)
                .onAppear { Task { await store.fetchIcon(for: channel) } }
        }
    }

    private func iconFallback(_ channel: RokuChannel) -> some View {
        ZStack {
            Theme.gradient
            Text(String(channel.name.prefix(1)).uppercased())
                .font(.system(size: 26, weight: .heavy))
                .foregroundColor(.white)
        }
    }
}

// MARK: - Devices

struct DevicesView: View {
    @EnvironmentObject var store: RemoteStore
    @Binding var selection: Int
    @State private var manualIP = ""

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            ScrollView {
                VStack(spacing: 16) {
                    ScreenHeader(title: "Devices")

                    if store.networkAccessBlocked {
                        NetworkAccessBanner(mode: store.info?.ecpSettingMode ?? "limited")
                    }

                    if store.hasDevice {
                        GlassCard {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Circle()
                                        .fill(store.networkAccessBlocked ? Color.orange : (store.connected ? Color.green : Color.gray))
                                        .frame(width: 10, height: 10)
                                    Text(store.displayName)
                                        .font(.system(size: 19, weight: .bold))
                                        .foregroundColor(.white)
                                    Spacer()
                                    Text(store.host)
                                        .font(.system(size: 14, weight: .medium))
                                        .foregroundColor(.white.opacity(0.65))
                                }
                                if let info = store.info {
                                    infoRow("Model", "\(info.modelName) \(info.modelNumber)".trimmingCharacters(in: .whitespaces))
                                    infoRow("Software", info.softwareVersion)
                                    infoRow("Serial", info.serialNumber)
                                    infoRow("Network", info.networkType)
                                    infoRow("Power", info.powerMode)
                                    if !info.ecpSettingMode.isEmpty {
                                        HStack {
                                            Text("Mobile control")
                                                .font(.system(size: 13, weight: .semibold))
                                                .foregroundColor(.white.opacity(0.55))
                                                .frame(width: 104, alignment: .leading)
                                            Text(info.ecpSettingLabel)
                                                .font(.system(size: 14, weight: info.ecpAccessBlocked ? .bold : .regular))
                                                .foregroundColor(info.ecpAccessBlocked ? .orange : .white.opacity(0.9))
                                            Spacer()
                                        }
                                    }
                                    infoRow("Type", info.isTV ? "Roku TV" : (info.isStick ? "Streaming Stick" : "Roku player"))
                                }
                                if !store.lastRejection.isEmpty {
                                    Text("Last rejection: \(store.lastRejection)")
                                        .font(.system(size: 13))
                                        .foregroundColor(.orange)
                                }
                                HStack(spacing: 10) {
                                    Button("Refresh") { Task { await store.refresh() } }
                                        .font(.system(size: 15, weight: .bold))
                                        .foregroundColor(.white)
                                        .padding(.horizontal, 18)
                                        .padding(.vertical, 10)
                                        .background(Theme.gradient)
                                        .cornerRadius(14)
                                    Button("Forget") { store.forgetDevice() }
                                        .font(.system(size: 15, weight: .bold))
                                        .foregroundColor(.white)
                                        .padding(.horizontal, 18)
                                        .padding(.vertical, 10)
                                        .background(Theme.glass)
                                        .cornerRadius(14)
                                        .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.glassBorder, lineWidth: 1))
                                }
                                .padding(.top, 4)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }

                    GlassCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Find on Wi-Fi")
                                .font(.system(size: 18, weight: .bold))
                                .foregroundColor(.white)
                            Text("Your iPhone and Roku must be on the same Wi-Fi. On the Roku, Network access must be Enabled (Settings > System > Advanced system settings > Control by mobile apps > Network access) — Limited lets Rokie find the Roku but blocks every key.")
                                .font(.system(size: 14))
                                .foregroundColor(.white.opacity(0.7))
                            Button(action: { store.scan() }) {
                                HStack {
                                    if store.scanning {
                                        ProgressView()
                                            .progressViewStyle(CircularProgressViewStyle(tint: .white))
                                    }
                                    Text(store.scanning ? "Scanning…" : "Scan for Roku devices")
                                }
                                .font(.system(size: 16, weight: .bold))
                                .foregroundColor(.white)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 14)
                                .background(Theme.gradient)
                                .cornerRadius(16)
                            }
                            .disabled(store.scanning)
                            if !store.scanStatus.isEmpty {
                                Text(store.scanStatus)
                                    .font(.system(size: 13))
                                    .foregroundColor(.white.opacity(0.75))
                            }
                            ForEach(store.discovered) { device in
                                Button(action: {
                                    store.connect(host: device.host)
                                    selection = 0
                                }) {
                                    HStack {
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(device.info.displayName)
                                                .font(.system(size: 16, weight: .bold))
                                                .foregroundColor(.white)
                                            Text("\(device.info.modelName) · \(device.host)")
                                                .font(.system(size: 13))
                                                .foregroundColor(.white.opacity(0.65))
                                            if device.info.ecpAccessBlocked {
                                                Text("Network access \(device.info.ecpSettingLabel) — set it to Enabled on the Roku or keys won't work.")
                                                    .font(.system(size: 12, weight: .semibold))
                                                    .foregroundColor(.orange)
                                            }
                                        }
                                        Spacer()
                                        Image(systemName: "chevron.right")
                                            .foregroundColor(Theme.pink)
                                    }
                                    .padding(14)
                                    .background(Theme.glass)
                                    .cornerRadius(16)
                                    .overlay(RoundedRectangle(cornerRadius: 16).stroke(Theme.glassBorder, lineWidth: 1))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }

                    GlassCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("Connect manually")
                                .font(.system(size: 18, weight: .bold))
                                .foregroundColor(.white)
                            Text("Roku IP is under Settings > Network > About on the Roku.")
                                .font(.system(size: 14))
                                .foregroundColor(.white.opacity(0.7))
                            TextField("192.168.1.50", text: $manualIP)
                                .foregroundColor(.white)
                                .keyboardType(.decimalPad)
                                .padding(14)
                                .background(Theme.glass)
                                .cornerRadius(16)
                                .overlay(RoundedRectangle(cornerRadius: 16).stroke(Theme.glassBorder, lineWidth: 1))
                            Button(action: {
                                store.connect(host: manualIP)
                                selection = 0
                            }) {
                                Text("Connect")
                                    .font(.system(size: 16, weight: .bold))
                                    .foregroundColor(.white)
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 14)
                                    .background(Theme.gradient)
                                    .cornerRadius(16)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .padding(20)
                .padding(.bottom, 100)
            }
        }
    }

    private func infoRow(_ label: String, _ value: String) -> some View {
        HStack {
            Text(label)
                .font(.system(size: 13, weight: .semibold))
                .foregroundColor(.white.opacity(0.55))
                .frame(width: 104, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
                .font(.system(size: 14))
                .foregroundColor(.white.opacity(0.9))
            Spacer()
        }
    }
}

// MARK: - About

struct AboutView: View {
    @State private var showHelp = false
    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            ScrollView {
                VStack(spacing: 16) {
                    ScreenHeader(title: "About")
                    GlassCard {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Rokie 1.0.1")
                                .font(.system(size: 22, weight: .heavy))
                                .foregroundColor(.white)
                            Text("A native iPhone remote for Roku players and Roku TVs, by SERFIX. Free — no key needed.")
                                .foregroundColor(.white.opacity(0.8))
                            Text("Included: Wi-Fi device scan + manual IP, full remote (D-pad, transport, volume, channel, power, TV inputs, find-remote), keyboard text entry, Roku search, channel list with launch, and device info.")
                                .foregroundColor(.white.opacity(0.8))
                            Text("Not included: private listening (audio streaming to your phone).")
                                .foregroundColor(.white.opacity(0.8))
                            Button("Roku rejecting keys? Setup help") { showHelp = true }
                                .font(.system(size: 15, weight: .bold))
                                .foregroundColor(Theme.pink)
                                .padding(.top, 4)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    GlassCard {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Credit")
                                .font(.system(size: 18, weight: .bold))
                                .foregroundColor(.white)
                            Text("Rokie is a clean-room iOS rebuild inspired by RoMote, the open-source Android Roku remote by William Seemann, licensed under the Apache License 2.0. No RoMote code was copied; thank you to its author and contributors.")
                                .foregroundColor(.white.opacity(0.8))
                            Text("Roku is a trademark of Roku, Inc. Rokie is not affiliated with or endorsed by Roku, Inc.")
                                .foregroundColor(.white.opacity(0.6))
                                .font(.system(size: 13))
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                .padding(20)
                .padding(.bottom, 100)
            }
        }
        .sheet(isPresented: $showHelp) {
            RemoteAccessHelpView()
        }
    }
}
