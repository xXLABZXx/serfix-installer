// Rokie — native iOS Roku remote by SERFIX.
// Clean-room Swift/SwiftUI rebuild inspired by RoMote (Android) by
// William Seemann, Apache License 2.0. See About tab / NOTICE.md.

import SwiftUI
import UIKit
import Foundation

// MARK: - Store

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
    /// True after a control endpoint answered HTTP 403: the Roku is
    /// reachable, but its Network access setting (Limited/Disabled)
    /// blocks keys. Drives the persistent warning banner.
    @Published var controlForbidden: Bool = false

    private let defaults = UserDefaults.standard

    init() {
        host = defaults.string(forKey: "rokie.host") ?? ""
        deviceName = defaults.string(forKey: "rokie.deviceName") ?? ""
        if !host.isEmpty {
            Task { await refresh(silent: true) }
        }
    }

    var hasDevice: Bool { !host.isEmpty }

    /// Reachable-but-blocked: device-info reports Limited/Disabled, or
    /// a key/launch/search already came back 403.
    var networkAccessBlocked: Bool {
        controlForbidden || (info?.ecpAccessBlocked ?? false)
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
    private func handleControlResponse(_ response: URLResponse, action: String) -> Bool {
        guard let http = response as? HTTPURLResponse else {
            connected = true
            return true
        }
        connected = true
        if http.statusCode == 403 {
            controlForbidden = true
        }
        if let message = RokuECP.controlErrorMessage(statusCode: http.statusCode, action: action) {
            showToast(message)
            return false
        }
        return true
    }

    // MARK: Keypress / text / launch / search

    func send(_ key: RokuKey) {
        guard hasDevice, let url = RokuECP.keypressURL(host: host, key: key) else {
            showToast("Pick a Roku first (Devices tab).")
            return
        }
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
        Task {
            do {
                var request = URLRequest(url: url)
                request.httpMethod = "POST"
                let (_, response) = try await makeSession(timeout: 4).data(for: request)
                handleControlResponse(response, action: "key")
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
                let session = makeSession(timeout: 4)
                for character in text {
                    guard let url = RokuECP.litURL(host: targetHost, character: character) else { continue }
                    var request = URLRequest(url: url)
                    request.httpMethod = "POST"
                    let (_, response) = try await session.data(for: request)
                    // Stop at the first rejection (e.g. 403 Limited) —
                    // don't keep typing into the void or claim success.
                    if !handleControlResponse(response, action: "text") { return }
                }
                if thenEnter, let url = RokuECP.keypressURL(host: targetHost, key: .enter) {
                    var request = URLRequest(url: url)
                    request.httpMethod = "POST"
                    let (_, response) = try await session.data(for: request)
                    if !handleControlResponse(response, action: "key") { return }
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
        guard hasDevice, let url = RokuECP.searchURL(host: host, keyword: keyword) else {
            showToast("Pick a Roku first (Devices tab).")
            return
        }
        Task {
            do {
                var request = URLRequest(url: url)
                request.httpMethod = "POST"
                let (_, response) = try await makeSession(timeout: 5).data(for: request)
                if handleControlResponse(response, action: "search") {
                    showToast("Searching Roku for \"\(keyword)\"…")
                }
            } catch {
                connected = false
                showToast(friendlyError(error))
            }
        }
    }

    func launch(_ channel: RokuChannel) {
        guard hasDevice, let url = RokuECP.launchURL(host: host, channelId: channel.id) else {
            showToast("Pick a Roku first (Devices tab).")
            return
        }
        UIImpactFeedbackGenerator(style: .medium).impactOccurred()
        Task {
            do {
                var request = URLRequest(url: url)
                request.httpMethod = "POST"
                let (_, response) = try await makeSession(timeout: 5).data(for: request)
                if handleControlResponse(response, action: "channel launch") {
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
        guard hasDevice, let url = RokuECP.deviceInfoURL(host: host) else { return }
        do {
            let (data, response) = try await makeSession(timeout: 4).data(from: url)
            if let http = response as? HTTPURLResponse, http.statusCode >= 400 {
                // Reachable but refusing even queries (e.g. Disabled).
                handleControlResponse(response, action: "request")
                return
            }
            if let parsed = RokuECP.parseDeviceInfo(data) {
                info = parsed
                deviceName = parsed.displayName
                defaults.set(deviceName, forKey: "rokie.deviceName")
                connected = true
                // Fresh device-info is the truth about the setting:
                // clear a stale 403 flag once it reports Enabled.
                controlForbidden = parsed.ecpAccessBlocked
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
        guard hasDevice, let url = RokuECP.appsURL(host: host) else { return }
        loadingChannels = true
        defer { loadingChannels = false }
        do {
            let (data, response) = try await makeSession(timeout: 6).data(from: url)
            if let http = response as? HTTPURLResponse, http.statusCode >= 400 {
                handleControlResponse(response, action: "channel list request")
                return
            }
            let parsed = RokuECP.parseApps(data)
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
            guard let url = RokuECP.deviceInfoURL(host: trimmed) else { return }
            do {
                let (data, response) = try await makeSession(timeout: 4).data(from: url)
                if let http = response as? HTTPURLResponse, http.statusCode >= 400 {
                    handleControlResponse(response, action: "request")
                    return
                }
                guard let parsed = RokuECP.parseDeviceInfo(data) else {
                    showToast("No Roku answered at \(trimmed).")
                    return
                }
                host = trimmed
                info = parsed
                deviceName = parsed.displayName
                connected = true
                controlForbidden = parsed.ecpAccessBlocked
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

    func forgetDevice() {
        host = ""
        deviceName = ""
        info = nil
        connected = false
        controlForbidden = false
        channels = []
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
    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 22))
                .foregroundColor(.orange)
            VStack(alignment: .leading, spacing: 4) {
                Text(RokuECP.networkAccessBlockedTitle)
                    .font(.system(size: 16, weight: .bold))
                    .foregroundColor(.white)
                Text(RokuECP.networkAccessBlockedBody)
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
                        NetworkAccessBanner()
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
                        RemoteButton(systemImage: "power", label: "Power", danger: true) { confirmPower = true }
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
                        RemoteButton(systemImage: "magnifyingglass", label: "Find remote") { store.send(.findRemote) }
                    }

                    HStack(spacing: 12) {
                        RemoteButton(systemImage: "speaker.slash.fill", label: "Mute") { store.send(.volumeMute) }
                        RemoteButton(systemImage: "speaker.wave.1.fill", label: "Vol −") { store.send(.volumeDown) }
                        RemoteButton(systemImage: "speaker.wave.3.fill", label: "Vol +") { store.send(.volumeUp) }
                    }

                    HStack(spacing: 12) {
                        RemoteButton(systemImage: "chevron.up", label: "Channel +") { store.send(.channelUp) }
                        RemoteButton(systemImage: "chevron.down", label: "Channel −") { store.send(.channelDown) }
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
                .padding(.bottom, 12)
            }
        }
        .alert(isPresented: $confirmPower) {
            Alert(
                title: Text("Power"),
                message: Text("Send the power key to \(store.displayName)?"),
                primaryButton: .destructive(Text("Power")) { store.send(.power) },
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
                        NetworkAccessBanner()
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
                .padding(.bottom, 12)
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
        if let url = RokuECP.channelIconURL(host: store.host, channelId: channel.id) {
            AsyncImage(url: url) { phase in
                if let image = phase.image {
                    image.resizable().aspectRatio(contentMode: .fill)
                } else {
                    iconFallback(channel)
                }
            }
        } else {
            iconFallback(channel)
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
                        NetworkAccessBanner()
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
                .padding(.bottom, 12)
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
                .padding(.bottom, 12)
            }
        }
    }
}
