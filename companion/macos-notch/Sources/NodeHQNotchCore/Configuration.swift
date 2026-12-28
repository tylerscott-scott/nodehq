import Foundation

public enum NodeHQNotchVersion {
    public static let current = "1.1.0"
    public static let appName = "nodehq-notch"
    public static let versionLine = "\(appName) \(current)"
}

public struct NotchConfig: Sendable, Equatable {
    public static let defaultNodeHQURL = URL(string: "http://127.0.0.1:8840")!
    public static let defaultLLMURL = URL(string: "http://127.0.0.1:11435")!
    public static let defaultPollInterval: TimeInterval = 3.0
    public static let minPollInterval: TimeInterval = 1.0
    public static let maxPollInterval: TimeInterval = 60.0

    public enum DefaultsKey {
        public static let nodehqURL = "nodehq.notch.nodehqURL"
        public static let llmURL = "nodehq.notch.llmURL"
        public static let pollInterval = "nodehq.notch.pollInterval"
    }

    public enum EnvKey {
        public static let nodehqURL = "NODEHQ_URL"
        public static let llmURL = "NODEHQ_LLM_URL"
        public static let apiToken = "NODEHQ_API_TOKEN"
        public static let pollInterval = "NODEHQ_POLL_INTERVAL"
        public static let llamaModelAlias = "LLAMA_MODEL_ALIAS"
    }

    public var nodehqURL: URL
    public var llmURL: URL
    public var pollInterval: TimeInterval
    /// Optional Bearer token loaded from `NODEHQ_API_TOKEN`. Never persisted or logged.
    public var apiToken: String?
    /// Optional model alias loaded from `LLAMA_MODEL_ALIAS` to replace sha256 blob hashes.
    public var llamaModelAlias: String?

    public var nodehqURLFromEnv: Bool
    public var llmURLFromEnv: Bool
    public var pollIntervalFromEnv: Bool

    public init(
        nodehqURL: URL = NotchConfig.defaultNodeHQURL,
        llmURL: URL = NotchConfig.defaultLLMURL,
        pollInterval: TimeInterval = NotchConfig.defaultPollInterval,
        apiToken: String? = nil,
        llamaModelAlias: String? = nil,
        nodehqURLFromEnv: Bool = false,
        llmURLFromEnv: Bool = false,
        pollIntervalFromEnv: Bool = false
    ) {
        self.nodehqURL = NotchConfig.normalizeBaseURL(nodehqURL)
        self.llmURL = NotchConfig.normalizeBaseURL(llmURL)
        self.pollInterval = NotchConfig.clampPollInterval(pollInterval)
        self.apiToken = apiToken?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        self.llamaModelAlias = llamaModelAlias?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        self.nodehqURLFromEnv = nodehqURLFromEnv
        self.llmURLFromEnv = llmURLFromEnv
        self.pollIntervalFromEnv = pollIntervalFromEnv
    }

    public static func load(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        userDefaults: UserDefaults = .standard
    ) -> NotchConfig {
        let envNodeHQ = parseHTTPURL(environment[EnvKey.nodehqURL])
        let defaultsNodeHQ = parseHTTPURL(userDefaults.string(forKey: DefaultsKey.nodehqURL))
        let resolvedNodeHQ = envNodeHQ ?? defaultsNodeHQ ?? defaultNodeHQURL

        let envLLM = parseHTTPURL(environment[EnvKey.llmURL])
        let defaultsLLM = parseHTTPURL(userDefaults.string(forKey: DefaultsKey.llmURL))
        let resolvedLLM = envLLM ?? defaultsLLM ?? defaultLLMURL

        let envPoll = parsePollInterval(environment[EnvKey.pollInterval])
        let defaultsPoll: TimeInterval? = userDefaults.object(forKey: DefaultsKey.pollInterval) != nil
            ? clampPollInterval(userDefaults.double(forKey: DefaultsKey.pollInterval))
            : nil
        let resolvedPoll = envPoll ?? defaultsPoll ?? defaultPollInterval

        let token = environment[EnvKey.apiToken]?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let alias = environment[EnvKey.llamaModelAlias]?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty

        return NotchConfig(
            nodehqURL: resolvedNodeHQ,
            llmURL: resolvedLLM,
            pollInterval: resolvedPoll,
            apiToken: token,
            llamaModelAlias: alias,
            nodehqURLFromEnv: envNodeHQ != nil,
            llmURLFromEnv: envLLM != nil,
            pollIntervalFromEnv: envPoll != nil
        )
    }

    public func saveUserPreferences(to userDefaults: UserDefaults = .standard) {
        userDefaults.set(nodehqURL.absoluteString, forKey: DefaultsKey.nodehqURL)
        userDefaults.set(llmURL.absoluteString, forKey: DefaultsKey.llmURL)
        userDefaults.set(pollInterval, forKey: DefaultsKey.pollInterval)
    }

    public static func resetUserPreferences(in userDefaults: UserDefaults = .standard) {
        userDefaults.removeObject(forKey: DefaultsKey.nodehqURL)
        userDefaults.removeObject(forKey: DefaultsKey.llmURL)
        userDefaults.removeObject(forKey: DefaultsKey.pollInterval)
    }

    public static func parseHTTPURL(_ raw: String?) -> URL? {
        guard let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
            return nil
        }
        guard let components = URLComponents(string: trimmed),
              let scheme = components.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = components.host, !host.isEmpty,
              let url = components.url else {
            return nil
        }
        return normalizeBaseURL(url)
    }

    public static func normalizeBaseURL(_ url: URL) -> URL {
        var str = url.absoluteString
        while str.count > 1 && str.hasSuffix("/") {
            str.removeLast()
        }
        return URL(string: str) ?? url
    }

    public static func parsePollInterval(_ raw: String?) -> TimeInterval? {
        guard let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines),
              let value = Double(trimmed),
              value.isFinite else {
            return nil
        }
        return clampPollInterval(value)
    }

    public static func clampPollInterval(_ value: TimeInterval) -> TimeInterval {
        guard value.isFinite else { return defaultPollInterval }
        return min(maxPollInterval, max(minPollInterval, value))
    }
}

extension String {
    var nilIfEmpty: String? {
        isEmpty ? nil : self
    }
}
