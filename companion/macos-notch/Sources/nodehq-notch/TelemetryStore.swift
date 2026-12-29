import AppKit
import Foundation
import NodeHQNotchCore
import Observation

@MainActor
@Observable
final class TelemetryStore {
    var config: NotchConfig
    var snapshot: TelemetrySnapshot
    var isRefreshing: Bool = false
    var isExpanded: Bool = false
    var isPinned: Bool = false
    var isSettingsPresented: Bool = false
    var hasHardwareNotch: Bool = false
    var topContentInset: CGFloat = 0
    /// Drawn glass widths resolved from `NotchGeometry` for the active screen.
    var compactContentWidth: CGFloat = NotchLayoutSpec.default.compactContentSize.width
    var expandedContentWidth: CGFloat = NotchLayoutSpec.default.expandedContentSize.width
    /// Token loaded from `NODEHQ_API_TOKEN` at launch, and the NodeHQ origin it is bound to.
    let launchAPIToken: String?
    let tokenOriginURL: URL
    var pulseActive: Bool = false

    // Settings popover draft fields (kept on @Observable store for CommandLineTools compatibility)
    var draftNodeHQURL: String = ""
    var draftLLMURL: String = ""
    var draftPollInterval: Double = NotchConfig.defaultPollInterval
    var settingsValidationError: String?

    private let aggregator: TelemetryAggregator
    private var refreshGate = RefreshGate()
    private var refreshTask: Task<TelemetrySnapshot, Never>?
    private var activeRefreshGeneration: Int?
    private var pollingTask: Task<Void, Never>?
    private var collapseDebounceTask: Task<Void, Never>?
    private var hoverInside: Bool = false
    var onExpansionChange: ((Bool) -> Void)?

    init(
        config: NotchConfig = NotchConfig.load(),
        aggregator: TelemetryAggregator = TelemetryAggregator()
    ) {
        self.config = config
        self.launchAPIToken = config.apiToken
        self.tokenOriginURL = config.nodehqURL
        self.aggregator = aggregator
        self.snapshot = TelemetrySnapshot(memory: DarwinMemoryReader().readSnapshot())
    }

    func startPolling() {
        pollingTask?.cancel()
        pollingTask = Task { [weak self] in
            guard let self else { return }
            await self.refreshNow()
            while !Task.isCancelled {
                let intervalNs = UInt64(max(1.0, self.config.pollInterval) * 1_000_000_000)
                try? await Task.sleep(nanoseconds: intervalNs)
                if Task.isCancelled { break }
                await self.refreshNow()
            }
        }
    }

    func stopPolling() {
        pollingTask?.cancel()
        pollingTask = nil
    }

    func refreshNow() async {
        let generation = refreshGate.generation
        if isRefreshing, activeRefreshGeneration == generation {
            return
        }
        // A refresh from an older configuration is abandoned; its result is ignored below.
        refreshTask?.cancel()
        let currentConfig = config
        let aggregator = self.aggregator
        let task = Task { await aggregator.collect(config: currentConfig) }
        refreshTask = task
        activeRefreshGeneration = generation
        isRefreshing = true
        let result = await task.value
        guard refreshGate.isCurrent(generation) else { return }
        snapshot = result
        if activeRefreshGeneration == generation {
            isRefreshing = false
            activeRefreshGeneration = nil
            refreshTask = nil
        }
    }

    /// Call after any configuration change so in-flight results for the old config are dropped.
    private func invalidateInFlightRefresh() {
        refreshGate.advance()
        refreshTask?.cancel()
        refreshTask = nil
        activeRefreshGeneration = nil
        isRefreshing = false
    }

    /// True when a launch token exists but is not sent because the NodeHQ URL is on another origin.
    var tokenWithheldForOrigin: Bool {
        TokenBinding.isWithheld(launchToken: launchAPIToken, boundTo: tokenOriginURL, current: config.nodehqURL)
    }

    /// True when the active token would be sent over non-local plain HTTP.
    var tokenOverCleartextRemote: Bool {
        TokenBinding.warnsCleartext(token: config.apiToken, url: config.nodehqURL)
    }

    func updateScreenLayout(metrics: ScreenMetrics) {
        hasHardwareNotch = metrics.hasHardwareNotch
        topContentInset = NotchGeometry.topContentInset(for: metrics)
        compactContentWidth = NotchGeometry.compactContentWidth(for: metrics)
        expandedContentWidth = NotchGeometry.expandedContentWidth(for: metrics)
    }

    func setHovered(_ hovering: Bool) {
        hoverInside = hovering
        collapseDebounceTask?.cancel()

        if hovering {
            if !isExpanded {
                setExpanded(true)
            }
        } else {
            guard !isPinned && !isSettingsPresented else { return }
            collapseDebounceTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 240_000_000)
                guard let self, !Task.isCancelled else { return }
                if !self.hoverInside && !self.isPinned && !self.isSettingsPresented {
                    self.setExpanded(false)
                }
            }
        }
    }

    func toggleExpandedByClick() {
        collapseDebounceTask?.cancel()
        if isExpanded && isPinned {
            isPinned = false
            isSettingsPresented = false
            setExpanded(false)
        } else if isExpanded {
            isPinned = true
        } else {
            isPinned = true
            setExpanded(true)
        }
    }

    func togglePin() {
        isPinned.toggle()
        if !isPinned && !hoverInside && !isSettingsPresented {
            setExpanded(false)
        }
    }

    func collapse() {
        isPinned = false
        isSettingsPresented = false
        setExpanded(false)
    }

    func setExpanded(_ expanded: Bool) {
        guard isExpanded != expanded else { return }
        isExpanded = expanded
        onExpansionChange?(expanded)
    }

    func syncSettingsDraftFromConfig() {
        draftNodeHQURL = config.nodehqURL.absoluteString
        draftLLMURL = config.llmURL.absoluteString
        draftPollInterval = config.pollInterval
        settingsValidationError = nil
    }

    func openNodeHQ() {
        NSWorkspace.shared.open(config.nodehqURL)
    }

    func applySettings(
        nodehqURLString: String, llmURLString: String, pollInterval: TimeInterval,
        defaults: UserDefaults = .standard
    ) -> String? {
        guard let parsedNodeHQ = NotchConfig.parseHTTPURL(nodehqURLString) else {
            return "Enter a valid http:// or https:// NodeHQ URL."
        }
        guard let parsedLLM = NotchConfig.parseHTTPURL(llmURLString) else {
            return "Enter a valid http:// or https:// LLM runtime URL."
        }
        // Environment variables always win while set (README "Configuration").
        let resolved = SettingsResolver.resolve(
            current: config,
            requestedNodeHQ: parsedNodeHQ,
            requestedLLM: parsedLLM,
            requestedPoll: pollInterval
        )

        let updated = NotchConfig(
            nodehqURL: resolved.nodehqURL,
            llmURL: resolved.llmURL,
            pollInterval: resolved.pollInterval,
            apiToken: TokenBinding.token(launchAPIToken, boundTo: tokenOriginURL, for: resolved.nodehqURL),
            llamaModelAlias: config.llamaModelAlias,
            nodehqURLFromEnv: config.nodehqURLFromEnv,
            llmURLFromEnv: config.llmURLFromEnv,
            pollIntervalFromEnv: config.pollIntervalFromEnv
        )
        updated.saveUserPreferences(to: defaults)
        config = updated
        invalidateInFlightRefresh()
        startPolling()
        return nil
    }

    func resetSettings(
        defaults: UserDefaults = .standard,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) {
        NotchConfig.resetUserPreferences(in: defaults)
        let loaded = NotchConfig.load(environment: environment, userDefaults: defaults)
        config = NotchConfig(
            nodehqURL: loaded.nodehqURL,
            llmURL: loaded.llmURL,
            pollInterval: loaded.pollInterval,
            apiToken: TokenBinding.token(launchAPIToken, boundTo: tokenOriginURL, for: loaded.nodehqURL),
            llamaModelAlias: loaded.llamaModelAlias,
            nodehqURLFromEnv: loaded.nodehqURLFromEnv,
            llmURLFromEnv: loaded.llmURLFromEnv,
            pollIntervalFromEnv: loaded.pollIntervalFromEnv
        )
        invalidateInFlightRefresh()
        startPolling()
    }

    func quitApp() {
        stopPolling()
        NSApplication.shared.terminate(nil)
    }
}
