import Foundation

/// Scheme + host + effective port. Used to bind `NODEHQ_API_TOKEN` to one origin.
public struct HTTPOrigin: Sendable, Equatable, Hashable {
    public let scheme: String
    public let host: String
    public let port: Int

    public init?(url: URL) {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let scheme = components.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = components.host?.lowercased(), !host.isEmpty else {
            return nil
        }
        self.scheme = scheme
        self.host = host
        if let port = components.port {
            self.port = port
        } else {
            self.port = scheme == "https" ? 443 : 80
        }
    }

    public static func sameOrigin(_ lhs: URL, _ rhs: URL) -> Bool {
        guard let left = HTTPOrigin(url: lhs), let right = HTTPOrigin(url: rhs) else { return false }
        return left == right
    }

    public var isLoopback: Bool {
        let bare = host.trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        if bare == "localhost" || bare == "::1" || bare == "0:0:0:0:0:0:0:1" {
            return true
        }
        if bare.hasPrefix("127.") {
            let parts = bare.split(separator: ".")
            return parts.count == 4 && parts.allSatisfy { UInt8($0) != nil }
        }
        return false
    }

    /// Plain `http://` to a non-loopback host sends bytes (including a Bearer token) without TLS.
    public var isCleartextRemote: Bool {
        scheme == "http" && !isLoopback
    }
}

/// Keeps the env token tied to the NodeHQ origin that was active at launch.
public enum TokenBinding {
    /// Returns the token only when `candidate` has the same origin as `boundOrigin`.
    public static func token(_ token: String?, boundTo boundOrigin: URL, for candidate: URL) -> String? {
        guard let token, !token.isEmpty else { return nil }
        return HTTPOrigin.sameOrigin(boundOrigin, candidate) ? token : nil
    }

    /// True when a configured token is withheld because the NodeHQ URL moved to another origin.
    public static func isWithheld(launchToken: String?, boundTo boundOrigin: URL, current: URL) -> Bool {
        guard let launchToken, !launchToken.isEmpty else { return false }
        return !HTTPOrigin.sameOrigin(boundOrigin, current)
    }

    /// True when the token would travel over non-local plain HTTP.
    public static func warnsCleartext(token: String?, url: URL) -> Bool {
        guard let token, !token.isEmpty, let origin = HTTPOrigin(url: url) else { return false }
        return origin.isCleartextRemote
    }
}

/// Drops results from refreshes that started before the latest configuration change.
public struct RefreshGate: Sendable, Equatable {
    public private(set) var generation: Int = 0

    public init() {}

    @discardableResult
    public mutating func advance() -> Int {
        generation += 1
        return generation
    }

    public func isCurrent(_ startedGeneration: Int) -> Bool {
        startedGeneration == generation
    }
}

/// Resolves Settings edits against environment variables, which always win while set.
public enum SettingsResolver {
    public struct Resolution: Sendable, Equatable {
        public var nodehqURL: URL
        public var llmURL: URL
        public var pollInterval: TimeInterval
    }

    public static func resolve(
        current: NotchConfig,
        requestedNodeHQ: URL,
        requestedLLM: URL,
        requestedPoll: TimeInterval
    ) -> Resolution {
        Resolution(
            nodehqURL: current.nodehqURLFromEnv ? current.nodehqURL : requestedNodeHQ,
            llmURL: current.llmURLFromEnv ? current.llmURL : requestedLLM,
            pollInterval: current.pollIntervalFromEnv
                ? current.pollInterval
                : NotchConfig.clampPollInterval(requestedPoll)
        )
    }
}
