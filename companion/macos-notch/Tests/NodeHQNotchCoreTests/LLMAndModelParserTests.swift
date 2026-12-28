import Foundation
import Testing
@testable import NodeHQNotchCore

@Suite("LLM, Prometheus & Model Name Parsing")
struct LLMAndModelParserTests {
    @Test("Prometheus parser handles colon/underscore metrics, quoted labels, timestamps, and NaN/Inf")
    func prometheusParsing() {
        let sample = """
        # HELP llamacpp:predicted_tokens_seconds Generation throughput
        # TYPE llamacpp:predicted_tokens_seconds gauge
        llamacpp:predicted_tokens_seconds{model="qwen 32b",note="a}b"} 54.36 1735390000
        llamacpp_prompt_tokens_seconds 618.42
        llamacpp:kv_cache_usage_ratio 0.42
        llamacpp:requests_processing 1
        llamacpp:ignored_nan NaN
        llamacpp:ignored_inf +Inf
        """

        let metrics = PrometheusParser.parse(sample)
        #expect(metrics.predictedTokensPerSecond == 54.4)
        #expect(metrics.promptTokensPerSecond == 618.4)
        #expect(abs((metrics.kvCacheUsageRatio ?? -1) - 0.42) < 0.0001)
        #expect(metrics.requestsProcessing == 1)
        #expect(metrics.values["llamacpp:ignored_nan"] == nil)
        #expect(metrics.values["llamacpp:ignored_inf"] == nil)
    }

    @Test("Prometheus counter rate fallback computes tokens per second")
    func prometheusCounterRateFallback() {
        let sample = """
        llamacpp_predicted_tokens_total 1200
        llamacpp_predicted_tokens_seconds_total 24.0
        """
        let metrics = PrometheusParser.parse(sample)
        #expect(metrics.predictedTokensPerSecond == 50.0)
    }

    @Test("llama-server /health + /props + /slots + /metrics snapshot assembly")
    func llamaServerPropsSlotsMetricsParsing() throws {
        let health = Data(#"{"status":"ok"}"#.utf8)
        let props = Data(#"""
        {
          "model_path": "/opt/models/qwen2.5-coder-32b-q4_k_m.gguf",
          "model_draft": "/opt/models/qwen2.5-coder-0.5b-q8_0.gguf",
          "total_slots": 4
        }
        """#.utf8)
        let slots = Data(#"""
        [
          {
            "id": 0,
            "is_processing": true,
            "timings": {
              "predicted_per_second": 67.84,
              "prompt_per_second": 742.19,
              "prompt_ms": 112.4
            }
          },
          {
            "id": 1,
            "is_processing": false
          }
        ]
        """#.utf8)
        let metrics = """
        llamacpp:predicted_tokens_seconds 41.0
        llamacpp:kv_cache_usage_ratio 0.35
        """

        let rawSnap = LLMParser.buildLlamaServerSnapshot(
            healthData: health,
            propsData: props,
            slotsData: slots,
            metricsText: metrics,
            modelsData: nil,
            manifestResolver: { _ in nil }
        )
        let snap = try #require(rawSnap)

        #expect(snap.reachable == true)
        #expect(snap.isProcessing == true)
        #expect(snap.statusLabel == "Generating")
        #expect(snap.modelName == "qwen2.5-coder-32b-q4_k_m + draft")
        #expect(snap.genTps == 67.8)
        #expect(snap.promptTps == 742.2)
        #expect(snap.ttftMs == 112.4)
        #expect(abs((snap.kvCacheUsageRatio ?? -1) - 0.35) < 0.001)
        #expect(snap.activeSlots == 1)
        #expect(snap.totalSlots == 2)
    }

    @Test("llama-server grouped {active, idle} /slots payload")
    func llamaServerGroupedSlotsFormat() {
        let groupedSlots = Data(#"""
        {
          "active": [{"id": 0, "timings": {"predicted_per_second": 38.6, "prompt_ms": 88.2}}],
          "idle": [{"id": 1}]
        }
        """#.utf8)

        let entries = LLMParser.parseLlamaSlots(groupedSlots)
        #expect(entries.count == 2)
        #expect(entries[0].effectivelyProcessing == true)
        #expect(entries[1].effectivelyProcessing == false)
        #expect(entries[0].timings?.predictedPerSecond == 38.6)
    }

    @Test("sha256 blob paths are cleaned and never expose raw 64-char hex digests")
    func sha256ModelNameCleanup() {
        let shaBlob = "/Users/example/.ollama/models/blobs/sha256-0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

        let fallback = ModelNameCleaner.clean(
            modelPath: shaBlob,
            draftModel: nil,
            manifestResolver: { _ in nil }
        )
        #expect(fallback == "Local model")
        #expect(!fallback.contains("sha256"))
        #expect(!fallback.contains("0123456789abcdef"))

        let fromManifest = ModelNameCleaner.clean(
            modelPath: shaBlob,
            draftModel: "draft.gguf",
            manifestResolver: { digest in
                digest.hasPrefix("01234567") ? "qwen3:32b" : nil
            }
        )
        #expect(fromManifest == "qwen3:32b + draft")

        let fromEnv = ModelNameCleaner.clean(
            modelPath: "sha256:fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210",
            envAlias: "Local Coder 32B",
            manifestResolver: { _ in nil }
        )
        #expect(fromEnv == "Local Coder 32B")

        let fromPropsAlias = ModelNameCleaner.clean(
            modelPath: shaBlob,
            modelAlias: "DeepSeek-R1-Distill.gguf",
            manifestResolver: { _ in nil }
        )
        #expect(fromPropsAlias == "DeepSeek-R1-Distill")
    }

    @Test("Ollama /api/ps with empty running models returns Idle state")
    func ollamaEmptyRunningModelsReturnsIdle() throws {
        let ps = Data(#"{"models":[]}"#.utf8)
        let rawSnap = LLMParser.buildOllamaSnapshot(psData: ps, manifestResolver: { _ in nil })
        let snap = try #require(rawSnap)
        #expect(snap.reachable == true)
        #expect(snap.backend == .ollama)
        #expect(snap.modelName == "No model loaded")
        #expect(snap.statusLabel == "Idle")
    }
}
