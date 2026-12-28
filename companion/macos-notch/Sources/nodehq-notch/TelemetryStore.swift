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
    var pulseActive: Bool = false

    // Settings popover draft fields (kept on @Observable store for CommandLineTools compatibility)
    var draftNodeHQURL: String = ""
    var draftLLMURL: String = ""
    var draftPollInterval: Double = NotchConfig.defaultPollInterval
    var settingsValidationError: String?

    private let aggregator: TelemetryAggregator
    private var pollingTask: Task<Void, Never>?
    private var collapseDebounceTask: Task<Void, Never>?
    private var hoverInside: Bool = false
    var onExpansionChange: ((Bool) -> Void)?

    init(
        config: NotchConfig = NotchConfig.load(),
        aggregator: TelemetryAggregator = TelemetryAggregator()
    ) {
        self.config = config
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
        guard !isRefreshing else { return }
        isRefreshing = true
        defer { isRefreshing = false }
        let currentConfig = config
        let result = await aggregator.collect(config: currentConfig)
        self.snapshot = result
    }

    func updateScreenLayout(metrics: ScreenMetrics) {
        hasHardwareNotch = metrics.hasHardwareNotch
        topContentInset = NotchGeometry.topContentInset(for: metrics)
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

    func applySettings(nodehqURLString: String, llmURLString: String, pollInterval: TimeInterval) -> String? {
        guard let parsedNodeHQ = NotchConfig.parseHTTPURL(nodehqURLString) else {
            return "Enter a valid http:// or https:// NodeHQ URL."
        }
        guard let parsedLLM = NotchConfig.parseHTTPURL(llmURLString) else {
            return "Enter a valid http:// or https:// LLM runtime URL."
        }
        let clampedPoll = NotchConfig.clampPollInterval(pollInterval)

        let updated = NotchConfig(
            nodehqURL: parsedNodeHQ,
            llmURL: parsedLLM,
            pollInterval: clampedPoll,
            apiToken: config.apiToken,
            llamaModelAlias: config.llamaModelAlias,
            nodehqURLFromEnv: false,
            llmURLFromEnv: false,
            pollIntervalFromEnv: false
        )
        updated.saveUserPreferences()
        config = updated
        startPolling()
        return nil
    }

    func resetSettings() {
        NotchConfig.resetUserPreferences()
        config = NotchConfig.load()
        startPolling()
    }

    func quitApp() {
        stopPolling()
        NSApplication.shared.terminate(nil)
    }
}
