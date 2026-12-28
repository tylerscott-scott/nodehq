import Foundation

public struct HTTPResponseData: Sendable, Equatable {
    public let statusCode: Int
    public let data: Data

    public init(statusCode: Int, data: Data) {
        self.statusCode = statusCode
        self.data = data
    }
}

public protocol HTTPClientProtocol: Sendable {
    func get(url: URL, headers: [String: String], timeout: TimeInterval) async throws -> HTTPResponseData
}

/// Refuses HTTP redirects that leave the request's original origin, so an
/// `Authorization` header can never follow a redirect to another host.
public final class SameOriginRedirectDelegate: NSObject, URLSessionTaskDelegate, Sendable {
    public override init() {
        super.init()
    }

    public static func allowsRedirect(from original: URL?, to destination: URL?) -> Bool {
        guard let original, let destination else { return false }
        return HTTPOrigin.sameOrigin(original, destination)
    }

    public func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        let original = task.originalRequest?.url ?? response.url
        if Self.allowsRedirect(from: original, to: request.url) {
            completionHandler(request)
        } else {
            // Do not follow: the 3xx response itself is delivered to the caller.
            completionHandler(nil)
        }
    }
}

public struct URLSessionHTTPClient: HTTPClientProtocol, Sendable {
    /// Maximum response body accepted from any endpoint (2 MiB).
    public static let defaultMaxResponseBytes = 2 * 1024 * 1024

    private let session: URLSession
    private let maxResponseBytes: Int
    private let redirectDelegate: SameOriginRedirectDelegate?

    public init(session: URLSession? = nil, maxResponseBytes: Int = URLSessionHTTPClient.defaultMaxResponseBytes) {
        self.maxResponseBytes = max(1, maxResponseBytes)
        if let session {
            self.session = session
            self.redirectDelegate = nil
        } else {
            let config = URLSessionConfiguration.ephemeral
            config.timeoutIntervalForRequest = 2.5
            config.timeoutIntervalForResource = 4.0
            config.requestCachePolicy = .reloadIgnoringLocalCacheData
            config.urlCache = nil
            config.httpCookieAcceptPolicy = .never
            config.httpShouldSetCookies = false
            let delegate = SameOriginRedirectDelegate()
            self.redirectDelegate = delegate
            self.session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        }
    }

    public func get(url: URL, headers: [String: String], timeout: TimeInterval) async throws -> HTTPResponseData {
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        request.httpMethod = "GET"
        request.setValue("application/json, text/plain;q=0.9, */*;q=0.5", forHTTPHeaderField: "Accept")
        for (key, value) in headers {
            request.setValue(value, forHTTPHeaderField: key)
        }

        let (bytes, response) = try await session.bytes(for: request)
        guard let http = response as? HTTPURLResponse else {
            bytes.task.cancel()
            throw URLError(.badServerResponse)
        }
        if http.expectedContentLength > Int64(maxResponseBytes) {
            bytes.task.cancel()
            throw URLError(.dataLengthExceedsMaximum)
        }

        var data = Data()
        data.reserveCapacity(min(maxResponseBytes, 64 * 1024))
        for try await byte in bytes {
            if data.count >= maxResponseBytes {
                bytes.task.cancel()
                throw URLError(.dataLengthExceedsMaximum)
            }
            data.append(byte)
        }
        return HTTPResponseData(statusCode: http.statusCode, data: data)
    }
}

public struct NodeHQClient: Sendable {
    private let http: HTTPClientProtocol
    private let timeout: TimeInterval

    public init(http: HTTPClientProtocol = URLSessionHTTPClient(), timeout: TimeInterval = 2.5) {
        self.http = http
        self.timeout = timeout
    }

    public func fetchSnapshot(config: NotchConfig) async -> NodeHQSnapshot {
        let baseURL = config.nodehqURL
        var authHeaders: [String: String] = [:]
        if let token = config.apiToken, !token.isEmpty {
            authHeaders["Authorization"] = "Bearer \(token)"
        }

        async let healthResult = fetchEndpoint(baseURL: baseURL, path: "/api/health", headers: [:])
        async let metaResult = fetchEndpoint(baseURL: baseURL, path: "/api/meta", headers: authHeaders)
        async let fleetResult = fetchEndpoint(baseURL: baseURL, path: "/api/fleet", headers: authHeaders)
        async let localAIResult = fetchEndpoint(baseURL: baseURL, path: "/api/local-ai", headers: authHeaders)

        let healthResp = await healthResult
        let metaResp = await metaResult
        let fleetResp = await fleetResult
        let localAIResp = await localAIResult

        let decoder = JSONDecoder()

        let healthOK: Bool
        if let healthResp, healthResp.statusCode == 200,
           let decoded = try? decoder.decode(HealthResponse.self, from: healthResp.data) {
            healthOK = decoded.isOK
        } else {
            healthOK = false
        }

        let authBlocked = [metaResp, fleetResp].contains { resp in
            guard let code = resp?.statusCode else { return false }
            return code == 401 || code == 403
        }

        let meta: MetaResponse? = metaResp.flatMap { resp in
            resp.statusCode == 200 ? (try? decoder.decode(MetaResponse.self, from: resp.data)) : nil
        }

        let fleet: FleetResponse? = fleetResp.flatMap { resp in
            resp.statusCode == 200 ? (try? decoder.decode(FleetResponse.self, from: resp.data)) : nil
        }

        let localAI: LocalAIResponse? = localAIResp.flatMap { resp in
            resp.statusCode == 200 ? (try? decoder.decode(LocalAIResponse.self, from: resp.data)) : nil
        }

        if authBlocked {
            return NodeHQSnapshot(
                healthReachable: healthOK,
                state: .authRequired,
                meta: meta,
                fleet: fleet,
                localAI: localAI,
                message: "Auth needed (set NODEHQ_API_TOKEN)"
            )
        }

        if healthOK || meta != nil || fleet != nil {
            return NodeHQSnapshot(
                healthReachable: healthOK,
                state: .connected,
                meta: meta,
                fleet: fleet,
                localAI: localAI,
                message: nil
            )
        }

        return NodeHQSnapshot(
            healthReachable: false,
            state: .offline,
            meta: nil,
            fleet: nil,
            localAI: nil,
            message: "NodeHQ unreachable"
        )
    }

    private func fetchEndpoint(baseURL: URL, path: String, headers: [String: String]) async -> HTTPResponseData? {
        guard let url = endpointURL(baseURL: baseURL, path: path) else { return nil }
        return try? await http.get(url: url, headers: headers, timeout: timeout)
    }
}

public struct LLMClient: Sendable {
    private let http: HTTPClientProtocol
    private let timeout: TimeInterval
    private let manifestResolver: ModelNameCleaner.ManifestResolver?

    public init(
        http: HTTPClientProtocol = URLSessionHTTPClient(),
        timeout: TimeInterval = 2.0,
        manifestResolver: ModelNameCleaner.ManifestResolver? = ModelNameCleaner.defaultOllamaManifestResolver
    ) {
        self.http = http
        self.timeout = timeout
        self.manifestResolver = manifestResolver
    }

    public func fetchSnapshot(config: NotchConfig) async -> LLMSnapshot {
        let baseURL = config.llmURL

        // Probe llama-server endpoints in parallel.
        async let healthResp = fetchOKData(baseURL: baseURL, path: "/health")
        async let propsResp = fetchOKData(baseURL: baseURL, path: "/props")
        async let slotsResp = fetchOKData(baseURL: baseURL, path: "/slots")
        async let metricsResp = fetchOKData(baseURL: baseURL, path: "/metrics")

        let healthData = await healthResp
        let propsData = await propsResp
        let slotsData = await slotsResp
        let metricsData = await metricsResp
        let metricsText = metricsData.map { String(decoding: $0, as: UTF8.self) }

        // Only fetch /v1/models fallback if props didn't yield a model path/alias.
        var modelsData: Data? = nil
        let needsModelsFallback: Bool
        if let propsData,
           let props = try? JSONDecoder().decode(LlamaPropsPayload.self, from: propsData),
           (props.modelPath?.isEmpty == false || props.modelAlias?.isEmpty == false) {
            needsModelsFallback = false
        } else {
            needsModelsFallback = (healthData != nil || propsData != nil || slotsData != nil || metricsData != nil)
        }

        if needsModelsFallback {
            modelsData = await fetchOKData(baseURL: baseURL, path: "/v1/models")
        }

        if let llamaSnapshot = LLMParser.buildLlamaServerSnapshot(
            healthData: healthData,
            propsData: propsData,
            slotsData: slotsData,
            metricsText: metricsText,
            modelsData: modelsData,
            envModelAlias: config.llamaModelAlias,
            manifestResolver: manifestResolver
        ) {
            return llamaSnapshot
        }

        // Fallback: probe Ollama `/api/ps` (or `/v1/models` if OpenAI-compatible server without /health).
        if let psData = await fetchOKData(baseURL: baseURL, path: "/api/ps"),
           let ollamaSnapshot = LLMParser.buildOllamaSnapshot(
               psData: psData,
               envModelAlias: config.llamaModelAlias,
               manifestResolver: manifestResolver
           ) {
            return ollamaSnapshot
        }

        if modelsData == nil, let fallbackModels = await fetchOKData(baseURL: baseURL, path: "/v1/models"),
           let snapshot = LLMParser.buildLlamaServerSnapshot(
               healthData: nil,
               propsData: nil,
               slotsData: nil,
               metricsText: nil,
               modelsData: fallbackModels,
               envModelAlias: config.llamaModelAlias,
               manifestResolver: manifestResolver
           ) {
            return snapshot
        }

        return .offline
    }

    private func fetchOKData(baseURL: URL, path: String) async -> Data? {
        guard let url = endpointURL(baseURL: baseURL, path: path),
              let response = try? await http.get(url: url, headers: [:], timeout: timeout),
              (200..<300).contains(response.statusCode) else {
            return nil
        }
        return response.data
    }
}

public struct TelemetryAggregator: Sendable {
    private let nodehqClient: NodeHQClient
    private let llmClient: LLMClient
    private let memoryReader: MemoryReaderProtocol

    public init(
        http: HTTPClientProtocol = URLSessionHTTPClient(),
        memoryReader: MemoryReaderProtocol = DarwinMemoryReader()
    ) {
        self.nodehqClient = NodeHQClient(http: http)
        self.llmClient = LLMClient(http: http)
        self.memoryReader = memoryReader
    }

    public init(
        nodehqClient: NodeHQClient,
        llmClient: LLMClient,
        memoryReader: MemoryReaderProtocol
    ) {
        self.nodehqClient = nodehqClient
        self.llmClient = llmClient
        self.memoryReader = memoryReader
    }

    public func collect(config: NotchConfig, now: Date = Date()) async -> TelemetrySnapshot {
        async let nodehq = nodehqClient.fetchSnapshot(config: config)
        async let llm = llmClient.fetchSnapshot(config: config)
        let memory = memoryReader.readSnapshot()
        return TelemetrySnapshot(
            timestamp: now,
            nodehq: await nodehq,
            llm: await llm,
            memory: memory
        )
    }
}

private func endpointURL(baseURL: URL, path: String) -> URL? {
    NotchConfig.endpointURL(baseURL: baseURL, path: path)
}
