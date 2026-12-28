import Foundation
import Testing
@testable import NodeHQNotchCore

@Suite("Telemetry Client & Config")
struct TelemetryClientTests {
    private final class MockHTTPClient: HTTPClientProtocol, @unchecked Sendable {
        struct RecordedRequest: Sendable {
            let url: URL
            let headers: [String: String]
        }

        private let lock = NSLock()
        private var responses: [String: Result<HTTPResponseData, Error>]
        private(set) var requests: [RecordedRequest] = []

        init(responses: [String: Result<HTTPResponseData, Error>]) {
            self.responses = responses
        }

        func get(url: URL, headers: [String: String], timeout: TimeInterval) async throws -> HTTPResponseData {
            lock.withLock {
                requests.append(RecordedRequest(url: url, headers: headers))
            }
            let key = url.absoluteString
            if let result = responses[key] {
                return try result.get()
            }
            throw URLError(.cannotConnectToHost)
        }
    }

    @Test("NodeHQ full telemetry decoding, Bearer auth header, and no token leak in dry-run JSON")
    func nodeHQFullTelemetryAndBearerAuth() async throws {
        let base = "http://127.0.0.1:8840"
        let mock = MockHTTPClient(responses: [
            "\(base)/api/health": .success(HTTPResponseData(
                statusCode: 200,
                data: Data(#"{"status":"ok"}"#.utf8)
            )),
            "\(base)/api/meta": .success(HTTPResponseData(
                statusCode: 200,
                data: Data(#"{"demo_mode":false,"version":"1.1.0","local_ai_configured":true,"local_llm_label":"Local AI","read_only":false}"#.utf8)
            )),
            "\(base)/api/fleet": .success(HTTPResponseData(
                statusCode: 200,
                data: Data(#"""
                {
                  "mode": "live",
                  "tailnet": "tailnet.ts.net",
                  "notice": "",
                  "updated_at": 1735390000.5,
                  "summary": {"total": 4, "online": 2, "idle": 1, "offline": 1, "not_joined": 0},
                  "devices": [
                    {
                      "id": "node-1",
                      "name": "Mac Studio",
                      "hostname": "mac-studio.tailnet.ts.net",
                      "ip": "100.64.10.10",
                      "role": "Primary Host",
                      "os": "macOS",
                      "status": "online",
                      "status_label": "Online · Direct",
                      "footer": "100.64.10.10 · Online",
                      "is_self": true
                    },
                    {
                      "id": "node-2",
                      "name": "Linux Server",
                      "hostname": "linux-box.tailnet.ts.net",
                      "ip": "100.64.10.11",
                      "role": "Compute",
                      "os": "Linux",
                      "status": "idle",
                      "status_label": "Idle",
                      "is_self": false
                    }
                  ]
                }
                """#.utf8)
            )),
            "\(base)/api/local-ai": .success(HTTPResponseData(
                statusCode: 200,
                data: Data(#"""
                {
                  "reachable": true,
                  "status": "ok",
                  "model": {"name": "Qwen2.5-Coder-32B", "quant": "Q4_K_M", "accelerator": "Metal"},
                  "performance": {"gen_tps": 48.2, "prompt_tps": 612.4, "ttft_ms": 94.5}
                }
                """#.utf8)
            ))
        ])

        let secretToken = "test-placeholder-token-1234567890"
        let config = NotchConfig(
            nodehqURL: URL(string: base)!,
            llmURL: URL(string: "http://127.0.0.1:11435")!,
            apiToken: secretToken
        )

        let client = NodeHQClient(http: mock)
        let snapshot = await client.fetchSnapshot(config: config)

        #expect(snapshot.healthReachable == true)
        #expect(snapshot.state == .connected)
        #expect(snapshot.meta?.version == "1.1.0")
        #expect(snapshot.meta?.demoMode == false)
        #expect(snapshot.meta?.localAIConfigured == true)
        #expect(snapshot.fleet?.summary.online == 2)
        #expect(snapshot.fleet?.summary.total == 4)
        #expect(snapshot.fleet?.devices.count == 2)
        #expect(snapshot.fleet?.devices.first?.isSelf == true)
        #expect(snapshot.localAI?.model?.name == "Qwen2.5-Coder-32B")
        #expect(snapshot.localAI?.performance?.genTps == 48.2)

        // Verify Authorization header was sent to protected routes.
        let fleetReq = mock.requests.first { $0.url.path == "/api/fleet" }
        #expect(fleetReq?.headers["Authorization"] == "Bearer \(secretToken)")

        // Verify token is NEVER serialized into DryRunSummary JSON.
        let memory = MemorySnapshot(usedGB: 16, totalGB: 64, usedPercent: 25, swapUsedGB: 0, swapTotalGB: 0, swapDeltaGB: 0)
        let full = TelemetrySnapshot(nodehq: snapshot, llm: .offline, memory: memory)
        let summaryJSON = try DryRunSummary(config: config, snapshot: full).encodedJSON()
        #expect(!summaryJSON.contains(secretToken))
        #expect(summaryJSON.contains("\"auth_token_configured\" : true"))

        // Effective LLM falls back cleanly to NodeHQ /api/local-ai when direct LLM is offline.
        #expect(full.effectiveLLM.backend == .nodehqProxy)
        #expect(full.effectiveLLM.genTps == 48.2)
    }

    @Test("401/403 Auth required preserves /api/health, direct LLM telemetry, and local RAM/swap")
    func nodeHQ401AuthRequiredPreservesHealthLLMAndMemory() async {
        let base = "http://127.0.0.1:8840"
        let llmBase = "http://127.0.0.1:11435"
        let mock = MockHTTPClient(responses: [
            "\(base)/api/health": .success(HTTPResponseData(statusCode: 200, data: Data(#"{"status":"ok"}"#.utf8))),
            "\(base)/api/meta": .success(HTTPResponseData(statusCode: 401, data: Data(#"{"detail":"Unauthorized"}"#.utf8))),
            "\(base)/api/fleet": .success(HTTPResponseData(statusCode: 401, data: Data(#"{"detail":"Unauthorized"}"#.utf8))),
            "\(base)/api/local-ai": .success(HTTPResponseData(statusCode: 403, data: Data(#"{"detail":"Forbidden"}"#.utf8))),
            "\(llmBase)/health": .success(HTTPResponseData(statusCode: 200, data: Data(#"{"status":"ok"}"#.utf8))),
            "\(llmBase)/props": .success(HTTPResponseData(statusCode: 200, data: Data(#"{"model_alias":"Llama-3.3-70B"}"#.utf8)))
        ])

        let fakeMemory = DarwinMemoryReader(baselineSwapUsedGB: 0.5) {
            RawMemoryMetrics(
                totalBytes: 64 * 1_073_741_824,
                usedBytes: 24 * 1_073_741_824,
                swapUsedBytes: 1 * 1_073_741_824,
                swapTotalBytes: 4 * 1_073_741_824
            )
        }

        let aggregator = TelemetryAggregator(http: mock, memoryReader: fakeMemory)
        let config = NotchConfig(
            nodehqURL: URL(string: base)!,
            llmURL: URL(string: llmBase)!
        )
        let snapshot = await aggregator.collect(config: config)

        #expect(snapshot.nodehq.healthReachable == true)
        #expect(snapshot.nodehq.state == .authRequired)
        #expect(snapshot.nodehq.fleet == nil)
        #expect(snapshot.llm.reachable == true)
        #expect(snapshot.llm.modelName == "Llama-3.3-70B")
        #expect(abs(snapshot.memory.usedGB - 24.0) < 0.01)
        #expect(abs(snapshot.memory.swapDeltaGB - 0.5) < 0.01)
    }

    @Test("Offline fallback stays graceful without crashing")
    func offlineFallbackGraceful() async {
        let mock = MockHTTPClient(responses: [:])
        let fakeMemory = DarwinMemoryReader(baselineSwapUsedGB: 0.0) {
            RawMemoryMetrics(totalBytes: 32 * 1_073_741_824, usedBytes: 12 * 1_073_741_824, swapUsedBytes: 0, swapTotalBytes: 0)
        }
        let aggregator = TelemetryAggregator(http: mock, memoryReader: fakeMemory)
        let snapshot = await aggregator.collect(config: NotchConfig())

        #expect(snapshot.nodehq.healthReachable == false)
        #expect(snapshot.nodehq.state == .offline)
        #expect(snapshot.llm.reachable == false)
        #expect(snapshot.effectiveLLM.compactBadge == "LLM Off")
        #expect(abs(snapshot.memory.totalGB - 32.0) < 0.01)
    }

    @Test("LLMClient falls back cleanly to Ollama /api/ps and OpenAI /v1/models")
    func llmClientFallbacks() async {
        let llmBase = "http://127.0.0.1:11435"

        // Case 1: Ollama /api/ps fallback
        let ollamaMock = MockHTTPClient(responses: [
            "\(llmBase)/api/ps": .success(HTTPResponseData(
                statusCode: 200,
                data: Data(#"""
                {
                  "models": [
                    {
                      "name": "gemma3:27b",
                      "size": 17000000000,
                      "size_vram": 17000000000,
                      "details": {"quantization_level": "Q4_K_M", "parameter_size": "27B"}
                    }
                  ]
                }
                """#.utf8)
            ))
        ])
        let ollamaClient = LLMClient(http: ollamaMock, manifestResolver: { _ in nil })
        let ollamaSnap = await ollamaClient.fetchSnapshot(config: NotchConfig(llmURL: URL(string: llmBase)!))
        #expect(ollamaSnap.reachable == true)
        #expect(ollamaSnap.backend == .ollama)
        #expect(ollamaSnap.modelName == "gemma3:27b")
        #expect(ollamaSnap.quant == "Q4_K_M")

        // Case 2: /v1/models fallback when /props is absent
        let v1Mock = MockHTTPClient(responses: [
            "\(llmBase)/health": .success(HTTPResponseData(statusCode: 200, data: Data(#"{"status":"ok"}"#.utf8))),
            "\(llmBase)/v1/models": .success(HTTPResponseData(
                statusCode: 200,
                data: Data(#"{"data":[{"id":"/models/mistral-small-24b.gguf"}]}"#.utf8)
            ))
        ])
        let v1Client = LLMClient(http: v1Mock, manifestResolver: { _ in nil })
        let v1Snap = await v1Client.fetchSnapshot(config: NotchConfig(llmURL: URL(string: llmBase)!))
        #expect(v1Snap.reachable == true)
        #expect(v1Snap.backend == .llamaServer)
        #expect(v1Snap.modelName == "mistral-small-24b")
    }

    @Test("Environment variables override UserDefaults and clamp poll interval")
    func configEnvPrecedenceOverUserDefaults() throws {
        let suiteName = "nodehq.notch.tests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let saved = NotchConfig(
            nodehqURL: URL(string: "http://127.0.0.1:9000")!,
            llmURL: URL(string: "http://127.0.0.1:11434")!,
            pollInterval: 10.0
        )
        saved.saveUserPreferences(to: defaults)

        let loadedFromDefaults = NotchConfig.load(environment: [:], userDefaults: defaults)
        #expect(loadedFromDefaults.nodehqURL.absoluteString == "http://127.0.0.1:9000")
        #expect(loadedFromDefaults.llmURL.absoluteString == "http://127.0.0.1:11434")
        #expect(loadedFromDefaults.pollInterval == 10.0)
        #expect(loadedFromDefaults.nodehqURLFromEnv == false)

        let loadedFromEnv = NotchConfig.load(
            environment: [
                "NODEHQ_URL": "http://100.64.10.10:8840/",
                "NODEHQ_LLM_URL": "http://127.0.0.1:8080/",
                "NODEHQ_POLL_INTERVAL": "0.2",
                "NODEHQ_API_TOKEN": "token-example-xyz"
            ],
            userDefaults: defaults
        )
        #expect(loadedFromEnv.nodehqURL.absoluteString == "http://100.64.10.10:8840")
        #expect(loadedFromEnv.llmURL.absoluteString == "http://127.0.0.1:8080")
        #expect(loadedFromEnv.pollInterval == NotchConfig.minPollInterval)
        #expect(loadedFromEnv.apiToken == "token-example-xyz")
        #expect(loadedFromEnv.nodehqURLFromEnv == true)
        #expect(loadedFromEnv.llmURLFromEnv == true)
        #expect(loadedFromEnv.pollIntervalFromEnv == true)
    }
}
