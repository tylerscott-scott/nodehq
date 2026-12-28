import Foundation

public struct LlamaPropsPayload: Decodable, Sendable {
    public let modelPath: String?
    public let modelAlias: String?
    public let modelDraft: String?
    public let draftModel: String?
    public let totalSlots: Int?
    public let speculative: Bool?
    public let hasDraft: Bool?

    enum CodingKeys: String, CodingKey {
        case modelPath = "model_path"
        case modelAlias = "model_alias"
        case modelDraft = "model_draft"
        case draftModel = "draft_model"
        case totalSlots = "total_slots"
        case speculative
        case hasDraft = "has_draft"
    }
}

public struct LlamaSlotTimings: Decodable, Sendable {
    public let predictedPerSecond: Double?
    public let promptPerSecond: Double?
    public let promptMs: Double?

    enum CodingKeys: String, CodingKey {
        case predictedPerSecond = "predicted_per_second"
        case promptPerSecond = "prompt_per_second"
        case promptMs = "prompt_ms"
    }
}

public struct LlamaSlotEntry: Decodable, Sendable {
    public let id: Int?
    public let isProcessing: Bool?
    public let state: Int?
    public let timings: LlamaSlotTimings?

    enum CodingKeys: String, CodingKey {
        case id
        case isProcessing = "is_processing"
        case state
        case timings
    }

    public var effectivelyProcessing: Bool {
        if let isProcessing {
            return isProcessing
        }
        return state == 1
    }
}

public struct LlamaSlotsGroupedPayload: Decodable, Sendable {
    public let active: [LlamaSlotEntry]?
    public let idle: [LlamaSlotEntry]?
}

public struct OpenAIModelsPayload: Decodable, Sendable {
    public struct ModelItem: Decodable, Sendable {
        public let id: String
    }
    public let data: [ModelItem]?
}

public struct OllamaPSPayload: Decodable, Sendable {
    public struct Details: Decodable, Sendable {
        public let quantizationLevel: String?
        public let parameterSize: String?
        public let family: String?

        enum CodingKeys: String, CodingKey {
            case quantizationLevel = "quantization_level"
            case parameterSize = "parameter_size"
            case family
        }
    }

    public struct RunningModel: Decodable, Sendable {
        public let name: String?
        public let model: String?
        public let size: Int64?
        public let sizeVRAM: Int64?
        public let details: Details?

        enum CodingKeys: String, CodingKey {
            case name
            case model
            case size
            case sizeVRAM = "size_vram"
            case details
        }
    }

    public let models: [RunningModel]?
}

public enum LLMParser {
    /// Parses llama-server `/slots`, supporting both flat `[...]` and grouped `{"active": [...], "idle": [...]}` formats.
    public static func parseLlamaSlots(_ data: Data) -> [LlamaSlotEntry] {
        let decoder = JSONDecoder()
        if let flat = try? decoder.decode([LlamaSlotEntry].self, from: data) {
            return flat
        }
        if let grouped = try? decoder.decode(LlamaSlotsGroupedPayload.self, from: data) {
            var combined: [LlamaSlotEntry] = []
            for entry in grouped.active ?? [] {
                combined.append(
                    LlamaSlotEntry(
                        id: entry.id,
                        isProcessing: entry.isProcessing ?? true,
                        state: entry.state ?? 1,
                        timings: entry.timings
                    )
                )
            }
            for entry in grouped.idle ?? [] {
                combined.append(
                    LlamaSlotEntry(
                        id: entry.id,
                        isProcessing: entry.isProcessing ?? false,
                        state: entry.state ?? 0,
                        timings: entry.timings
                    )
                )
            }
            return combined
        }
        return []
    }

    public static func buildLlamaServerSnapshot(
        healthData: Data?,
        propsData: Data?,
        slotsData: Data?,
        metricsText: String?,
        modelsData: Data?,
        envModelAlias: String? = nil,
        manifestResolver: ModelNameCleaner.ManifestResolver? = ModelNameCleaner.defaultOllamaManifestResolver
    ) -> LLMSnapshot? {
        let decoder = JSONDecoder()

        let health = healthData.flatMap { try? decoder.decode(HealthResponse.self, from: $0) }
        let props = propsData.flatMap { try? decoder.decode(LlamaPropsPayload.self, from: $0) }
        let slots = slotsData.map { parseLlamaSlots($0) } ?? []
        let metrics = metricsText.map { PrometheusParser.parse($0) }
        let openAIModels = modelsData.flatMap { try? decoder.decode(OpenAIModelsPayload.self, from: $0) }

        let hasAnySignal = health != nil || props != nil || !slots.isEmpty || (metrics?.values.isEmpty == false) || (openAIModels?.data?.isEmpty == false)
        guard hasAnySignal else {
            return nil
        }

        let fallbackModelID = openAIModels?.data?.first?.id
        let draftName = props?.modelDraft ?? props?.draftModel
        let hasSpeculative = (props?.speculative == true) || (props?.hasDraft == true)

        let modelName = ModelNameCleaner.clean(
            modelPath: props?.modelPath ?? fallbackModelID,
            modelAlias: props?.modelAlias,
            draftModel: draftName,
            hasSpeculative: hasSpeculative,
            envAlias: envModelAlias,
            manifestResolver: manifestResolver
        )

        var activeSlots = slots.filter { $0.effectivelyProcessing }.count
        let totalSlots = slots.isEmpty ? props?.totalSlots : slots.count
        if slots.isEmpty, let metricProcessing = metrics?.requestsProcessing {
            activeSlots = metricProcessing
        }

        // Prefer live timings from an active slot, then any slot timing, then Prometheus metrics.
        let activeTimings = slots.first(where: { $0.effectivelyProcessing && $0.timings != nil })?.timings
        let anyTimings = activeTimings ?? slots.compactMap(\.timings).first

        let slotGenTps = validPositive(anyTimings?.predictedPerSecond)
        let slotPromptTps = validPositive(anyTimings?.promptPerSecond)
        let slotTtftMs = validNonNegative(anyTimings?.promptMs)

        let metricGenTps = validPositive(metrics?.predictedTokensPerSecond)
        let metricPromptTps = validPositive(metrics?.promptTokensPerSecond)

        let genTps = slotGenTps ?? metricGenTps
        let promptTps = slotPromptTps ?? metricPromptTps
        let ttftMs = slotTtftMs

        let isProcessing = activeSlots > 0
        let healthStatus = health?.status.lowercased()
        let statusLabel: String
        if healthStatus == "loading model" || healthStatus == "loading" {
            statusLabel = "Loading"
        } else if isProcessing {
            statusLabel = "Generating"
        } else {
            statusLabel = "Ready"
        }

        let accelerator = (draftName != nil || hasSpeculative)
            ? "llama.cpp + speculative draft"
            : "llama.cpp server"

        return LLMSnapshot(
            reachable: true,
            backend: .llamaServer,
            isProcessing: isProcessing,
            modelName: modelName,
            quant: nil,
            accelerator: accelerator,
            genTps: genTps.map(roundedTenth),
            promptTps: promptTps.map(roundedTenth),
            ttftMs: ttftMs.map(roundedTenth),
            kvCacheUsageRatio: metrics?.kvCacheUsageRatio,
            activeSlots: activeSlots,
            totalSlots: totalSlots,
            statusLabel: statusLabel
        )
    }

    public static func buildOllamaSnapshot(
        psData: Data?,
        envModelAlias: String? = nil,
        manifestResolver: ModelNameCleaner.ManifestResolver? = ModelNameCleaner.defaultOllamaManifestResolver
    ) -> LLMSnapshot? {
        guard let psData,
              let payload = try? JSONDecoder().decode(OllamaPSPayload.self, from: psData),
              let models = payload.models else {
            return nil
        }

        guard let running = models.first else {
            return LLMSnapshot(
                reachable: true,
                backend: .ollama,
                isProcessing: false,
                modelName: "No model loaded",
                quant: nil,
                accelerator: "Ollama",
                genTps: nil,
                promptTps: nil,
                ttftMs: nil,
                kvCacheUsageRatio: nil,
                activeSlots: 0,
                totalSlots: nil,
                statusLabel: "Idle"
            )
        }

        let rawName = running.name ?? running.model ?? "Ollama model"
        let cleanedName = ModelNameCleaner.clean(
            modelPath: rawName,
            envAlias: envModelAlias,
            manifestResolver: manifestResolver
        )
        let quant = running.details?.quantizationLevel
        let accel = (running.sizeVRAM ?? 0) > 0 ? "Ollama (GPU)" : "Ollama"

        return LLMSnapshot(
            reachable: true,
            backend: .ollama,
            isProcessing: false,
            modelName: cleanedName,
            quant: quant,
            accelerator: accel,
            genTps: nil,
            promptTps: nil,
            ttftMs: nil,
            kvCacheUsageRatio: nil,
            activeSlots: models.count,
            totalSlots: nil,
            statusLabel: "Loaded"
        )
    }

    private static func validPositive(_ value: Double?) -> Double? {
        guard let value, value.isFinite, value > 0 else { return nil }
        return value
    }

    private static func validNonNegative(_ value: Double?) -> Double? {
        guard let value, value.isFinite, value >= 0 else { return nil }
        return value
    }

    private static func roundedTenth(_ value: Double) -> Double {
        (value * 10.0).rounded() / 10.0
    }
}
