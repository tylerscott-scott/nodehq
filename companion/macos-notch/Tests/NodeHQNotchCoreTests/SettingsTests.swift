import AppKit
import SwiftUI
import Testing
import NodeHQNotchCore
@testable import nodehq_notch

@MainActor
struct SettingsTests {
    @Test("HUD uses the dashboard status colors for peers")
    func peerStatusPalette() throws {
        for status in ["idle", "stalled", "degraded", "warning"] {
            #expect(DeviceStatusKind(rawStatus: status) == .idle)
        }
        for (color, rgb) in [(GlacierTheme.statusOnline, [16, 185, 129]),
                             (GlacierTheme.statusIdle, [245, 158, 11]),
                             (GlacierTheme.statusOffline, [148, 163, 184])] {
            let srgb = try #require(NSColor(color).usingColorSpace(.sRGB))
            let channels = [srgb.redComponent, srgb.greenComponent, srgb.blueComponent]
            #expect(channels.map { Int(($0 * 255).rounded()) } == rgb)
        }
    }

    private actor Recorder: HTTPClientProtocol {
        var requests: [(URL, [String: String])] = []
        var onFirstRequest: (@Sendable () async -> Void)?

        init(onFirstRequest: (@Sendable () async -> Void)? = nil) {
            self.onFirstRequest = onFirstRequest
        }

        func get(url: URL, headers: [String: String], timeout: TimeInterval) async throws -> HTTPResponseData {
            requests.append((url, headers))
            let action = onFirstRequest
            onFirstRequest = nil
            await action?()
            if url.host == "new.invalid" {
                return HTTPResponseData(statusCode: 401, data: Data())
            }
            throw URLError(.cannotConnectToHost)
        }
    }

    @Test
    func settingsShowsCleartextWarning() throws {
        _ = NSApplication.shared
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let launch = try #require(URL(string: "http://launch.invalid"))
        let config = NotchConfig(nodehqURL: launch, apiToken: "sample")
        let store = TelemetryStore(config: config, aggregator: TelemetryAggregator(http: Recorder()))
        func height() -> CGFloat {
            NSHostingView(rootView: SettingsPopoverView(store: store)).fittingSize.height
        }
        #expect(store.tokenOverCleartextRemote)
        let warned = height()
        for address in ["https://launch.invalid", launch.absoluteString] {
            let error = store.applySettings(nodehqURLString: address, llmURLString: "https://runtime.invalid",
                                            pollInterval: 5, defaults: defaults)
            store.stopPolling()
            try #require(error == nil)
            let cleartext = address == launch.absoluteString
            #expect(store.tokenOverCleartextRemote == cleartext)
            #expect(cleartext ? height() == warned : height() < warned)
        }
    }

    @Test
    func hostedWidthsFollowScreenLayout() {
        _ = NSApplication.shared
        let store = TelemetryStore(config: NotchConfig())
        let narrow = ScreenMetrics(frame: CGRect(x: 0, y: 0, width: 260, height: 700))
        store.updateScreenLayout(metrics: narrow)
        for expanded in [false, true] {
            store.setExpanded(expanded)
            let view = NotchHostingView(store: store, layoutSpec: .default)
            let window = NotchGeometry.windowFrame(for: narrow, expanded: expanded)
            #expect(view.fittingSize.width == window.width)
        }
    }

    @Test
    func panelFollowsPreferredScreenOnExpansion() throws {
        let app = NSApplication.shared
        let store = TelemetryStore(config: NotchConfig())
        let controller = NotchPanelController(store: store)
        defer { controller.close() }
        let panel = try #require(app.windows.compactMap { $0 as? NotchPanel }.first)
        let screens = NSScreen.screens
        let selected = screens.first { $0.safeAreaInsets.top > 0 } ?? screens.first
        let metrics = NotchPanelController.activeScreenMetrics()
        if let selected {
            #expect(metrics.frame == selected.frame)
            #expect(metrics.safeAreaTop == selected.safeAreaInsets.top)
        }
        #expect(panel.contentView is NotchHostingView)
        #expect(panel.frame == NotchGeometry.windowFrame(for: metrics, expanded: false))
        store.setExpanded(true)
        #expect(panel.frame == NotchGeometry.windowFrame(for: metrics, expanded: true))
    }

    @Test
    func settingsOriginAndOverrides() async throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let launch = try #require(URL(string: "https://launch.invalid"))
        let runtime = "https://runtime.invalid"
        let config = NotchConfig(nodehqURL: launch, apiToken: "sample")
        let store = TelemetryStore(config: config, aggregator: TelemetryAggregator(http: Recorder()))
        for address in ["https://other.invalid", "http://launch.invalid", "https://launch.invalid:9000",
                        "https://launch.invalid:443/path"] {
            let error = store.applySettings(nodehqURLString: address, llmURLString: runtime,
                                            pollInterval: 5, defaults: defaults)
            store.stopPolling()
            try #require(error == nil)
            let same = address.hasSuffix("/path")
            #expect(store.tokenWithheldForOrigin == !same)
            #expect(store.config.nodehqURL == URL(string: address))
            let http = Recorder()
            _ = await NodeHQClient(http: http).fetchSnapshot(config: store.config)
            let requests = await http.requests
            #expect(requests.count == 4)
            for (url, headers) in requests {
                let authorized = same && !url.path.hasSuffix("/health")
                #expect(headers["Authorization"] == (authorized ? "Bearer sample" : nil))
            }
        }

        defaults.removePersistentDomain(forName: suite)
        let pinned = NotchConfig.load(environment: ["NODEHQ_URL": launch.absoluteString,
            "NODEHQ_POLL_INTERVAL": "7"], userDefaults: defaults)
        let locked = TelemetryStore(config: pinned, aggregator: TelemetryAggregator(http: Recorder()))
        let error = locked.applySettings(nodehqURLString: "https://other.invalid", llmURLString: runtime,
                                         pollInterval: 45, defaults: defaults)
        locked.stopPolling()
        #expect(error == nil)
        #expect(locked.config.nodehqURL == launch)
        #expect(locked.config.pollInterval == 7)
        #expect(defaults.string(forKey: NotchConfig.DefaultsKey.nodehqURL) == nil)
        #expect(defaults.object(forKey: NotchConfig.DefaultsKey.pollInterval) == nil)
        #expect(defaults.string(forKey: NotchConfig.DefaultsKey.llmURL) == runtime)
    }

    @Test
    func settingsDiscardInFlightRefresh() async throws {
        try await checkRefreshAfterChange { store, defaults in
            let error = store.applySettings(nodehqURLString: "https://new.invalid",
                llmURLString: "https://runtime.invalid", pollInterval: 5, defaults: defaults)
            #expect(error == nil)
        }
    }

    @Test
    func resetWithholdsTokenAndDiscardsInFlightRefresh() async throws {
        try await checkRefreshAfterChange { store, defaults in
            store.config.saveUserPreferences(to: defaults)
            #expect(defaults.string(forKey: NotchConfig.DefaultsKey.nodehqURL) != nil)
            store.resetSettings(defaults: defaults, environment: [
                NotchConfig.EnvKey.nodehqURL: "https://new.invalid",
                NotchConfig.EnvKey.apiToken: "sample",
            ])
            #expect(defaults.string(forKey: NotchConfig.DefaultsKey.nodehqURL) == nil)
            #expect(store.config.nodehqURL.host == "new.invalid")
            #expect(store.tokenWithheldForOrigin)
            #expect(store.config.apiToken == nil)
        }
    }

    private func checkRefreshAfterChange(_ change: (TelemetryStore, UserDefaults) -> Void) async throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        // Hold the old response until the replacement server has answered.
        let (started, signal) = AsyncStream<CheckedContinuation<Void, Never>>.makeStream()
        let http = Recorder {
            await withCheckedContinuation { continuation in
                signal.yield(continuation)
                signal.finish()
            }
        }
        let launch = try #require(URL(string: "https://launch.invalid"))
        let config = NotchConfig(nodehqURL: launch, apiToken: "sample")
        let store = TelemetryStore(config: config, aggregator: TelemetryAggregator(http: http))
        let refresh = Task {
            await store.refreshNow()
            signal.finish()
        }
        for await pending in started {
            change(store, defaults)
            store.stopPolling()
            #expect(!store.isRefreshing)
            await store.refreshNow()
            #expect(store.snapshot.nodehq.state == .authRequired)
            pending.resume()
        }
        await refresh.value
        #expect(store.snapshot.nodehq.state == .authRequired)
        let requests = await http.requests
        let changed = requests.filter { $0.0.host == "new.invalid" }
        #expect(!changed.isEmpty)
        #expect(changed.allSatisfy { $0.1["Authorization"] == nil })
    }
}
