import Foundation

// MARK: - NodeHQ API Models

public struct HealthResponse: Codable, Sendable, Equatable {
    public let status: String

    public init(status: String) {
        self.status = status
    }

    public var isOK: Bool {
        status.lowercased() == "ok"
    }
}

public struct MetaResponse: Codable, Sendable, Equatable {
    public let demoMode: Bool
    public let version: String
    public let localAIConfigured: Bool
    public let localLLMLabel: String
    public let readOnly: Bool

    enum CodingKeys: String, CodingKey {
        case demoMode = "demo_mode"
        case version
        case localAIConfigured = "local_ai_configured"
        case localLLMLabel = "local_llm_label"
        case readOnly = "read_only"
    }

    public init(
        demoMode: Bool = false,
        version: String = "unknown",
        localAIConfigured: Bool = false,
        localLLMLabel: String = "Local AI",
        readOnly: Bool = false
    ) {
        self.demoMode = demoMode
        self.version = version
        self.localAIConfigured = localAIConfigured
        self.localLLMLabel = localLLMLabel
        self.readOnly = readOnly
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.demoMode = try container.decodeIfPresent(Bool.self, forKey: .demoMode) ?? false
        self.version = try container.decodeIfPresent(String.self, forKey: .version) ?? "unknown"
        self.localAIConfigured = try container.decodeIfPresent(Bool.self, forKey: .localAIConfigured) ?? false
        self.localLLMLabel = try container.decodeIfPresent(String.self, forKey: .localLLMLabel) ?? "Local AI"
        self.readOnly = try container.decodeIfPresent(Bool.self, forKey: .readOnly) ?? false
    }
}

public struct FleetSummary: Codable, Sendable, Equatable {
    public let total: Int
    public let online: Int
    public let idle: Int
    public let offline: Int
    public let notJoined: Int

    enum CodingKeys: String, CodingKey {
        case total
        case online
        case idle
        case offline
        case notJoined = "not_joined"
    }

    public init(total: Int = 0, online: Int = 0, idle: Int = 0, offline: Int = 0, notJoined: Int = 0) {
        self.total = total
        self.online = online
        self.idle = idle
        self.offline = offline
        self.notJoined = notJoined
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.total = try container.decodeIfPresent(Int.self, forKey: .total) ?? 0
        self.online = try container.decodeIfPresent(Int.self, forKey: .online) ?? 0
        self.idle = try container.decodeIfPresent(Int.self, forKey: .idle) ?? 0
        self.offline = try container.decodeIfPresent(Int.self, forKey: .offline) ?? 0
        self.notJoined = try container.decodeIfPresent(Int.self, forKey: .notJoined) ?? 0
    }
}

public enum DeviceStatusKind: String, Sendable, Equatable, Codable {
    case online
    case idle
    case offline
    case notJoined = "not_joined"
    case unknown

    public init(rawStatus: String) {
        switch rawStatus.lowercased() {
        case "online":
            self = .online
        case "idle", "stalled", "degraded", "warning":
            self = .idle
        case "offline":
            self = .offline
        case "not_joined", "not-joined":
            self = .notJoined
        default:
            self = .unknown
        }
    }
}

public struct FleetDevice: Codable, Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String
    public let hostname: String
    public let ip: String
    public let role: String
    public let os: String
    public let status: String
    public let statusLabel: String
    public let footer: String?
    public let isSelf: Bool?

    enum CodingKeys: String, CodingKey {
        case id
        case name
        case hostname
        case ip
        case role
        case os
        case status
        case statusLabel = "status_label"
        case footer
        case isSelf = "is_self"
    }

    public init(
        id: String,
        name: String,
        hostname: String,
        ip: String,
        role: String,
        os: String,
        status: String,
        statusLabel: String,
        footer: String? = nil,
        isSelf: Bool? = nil
    ) {
        self.id = id
        self.name = name
        self.hostname = hostname
        self.ip = ip
        self.role = role
        self.os = os
        self.status = status
        self.statusLabel = statusLabel
        self.footer = footer
        self.isSelf = isSelf
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try container.decodeIfPresent(String.self, forKey: .id) ?? UUID().uuidString
        self.name = try container.decodeIfPresent(String.self, forKey: .name) ?? "Unnamed Device"
        self.hostname = try container.decodeIfPresent(String.self, forKey: .hostname) ?? ""
        self.ip = try container.decodeIfPresent(String.self, forKey: .ip) ?? "—"
        self.role = try container.decodeIfPresent(String.self, forKey: .role) ?? ""
        self.os = try container.decodeIfPresent(String.self, forKey: .os) ?? ""
        self.status = try container.decodeIfPresent(String.self, forKey: .status) ?? "offline"
        self.statusLabel = try container.decodeIfPresent(String.self, forKey: .statusLabel) ?? self.status.capitalized
        self.footer = try container.decodeIfPresent(String.self, forKey: .footer)
        self.isSelf = try container.decodeIfPresent(Bool.self, forKey: .isSelf)
    }

    public var statusKind: DeviceStatusKind {
        DeviceStatusKind(rawStatus: status)
    }
}

public struct FleetResponse: Codable, Sendable, Equatable {
    public let mode: String
    public let tailnet: String
    public let notice: String?
    public let updatedAt: Double?
    public let summary: FleetSummary
    public let devices: [FleetDevice]

    enum CodingKeys: String, CodingKey {
        case mode
        case tailnet
        case notice
        case updatedAt = "updated_at"
        case summary
        case devices
    }

    public init(
        mode: String = "live",
        tailnet: String = "",
        notice: String? = nil,
        updatedAt: Double? = nil,
        summary: FleetSummary = FleetSummary(),
        devices: [FleetDevice] = []
    ) {
        self.mode = mode
        self.tailnet = tailnet
        self.notice = notice
        self.updatedAt = updatedAt
        self.summary = summary
        self.devices = devices
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.mode = try container.decodeIfPresent(String.self, forKey: .mode) ?? "live"
        self.tailnet = try container.decodeIfPresent(String.self, forKey: .tailnet) ?? ""
        self.notice = try container.decodeIfPresent(String.self, forKey: .notice)
        self.updatedAt = try container.decodeIfPresent(Double.self, forKey: .updatedAt)
        self.summary = try container.decodeIfPresent(FleetSummary.self, forKey: .summary) ?? FleetSummary()
        self.devices = try container.decodeIfPresent([FleetDevice].self, forKey: .devices) ?? []
    }
}

public struct LocalAIModelInfo: Codable, Sendable, Equatable {
    public let name: String
    public let quant: String?
    public let accelerator: String?

    public init(name: String, quant: String? = nil, accelerator: String? = nil) {
        self.name = name
        self.quant = quant
        self.accelerator = accelerator
    }
}

public struct LocalAIPerformanceInfo: Codable, Sendable, Equatable {
    public let genTps: Double?
    public let promptTps: Double?
    public let ttftMs: Double?

    enum CodingKeys: String, CodingKey {
        case genTps = "gen_tps"
        case promptTps = "prompt_tps"
        case ttftMs = "ttft_ms"
    }

    public init(genTps: Double? = nil, promptTps: Double? = nil, ttftMs: Double? = nil) {
        self.genTps = genTps
        self.promptTps = promptTps
        self.ttftMs = ttftMs
    }
}

public struct LocalAIResponse: Codable, Sendable, Equatable {
    public let reachable: Bool
    public let status: String
    public let model: LocalAIModelInfo?
    public let performance: LocalAIPerformanceInfo?

    public init(
        reachable: Bool,
        status: String,
        model: LocalAIModelInfo? = nil,
        performance: LocalAIPerformanceInfo? = nil
    ) {
        self.reachable = reachable
        self.status = status
        self.model = model
        self.performance = performance
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.reachable = try container.decodeIfPresent(Bool.self, forKey: .reachable) ?? false
        self.status = try container.decodeIfPresent(String.self, forKey: .status) ?? "offline"
        self.model = try container.decodeIfPresent(LocalAIModelInfo.self, forKey: .model)
        self.performance = try container.decodeIfPresent(LocalAIPerformanceInfo.self, forKey: .performance)
    }
}

// MARK: - Aggregated Telemetry Snapshots

public enum NodeHQConnectionState: String, Codable, Sendable, Equatable {
    case connected
    case authRequired = "auth_required"
    case offline
}

public struct NodeHQSnapshot: Codable, Sendable, Equatable {
    public let healthReachable: Bool
    public let state: NodeHQConnectionState
    public let meta: MetaResponse?
    public let fleet: FleetResponse?
    public let localAI: LocalAIResponse?
    public let message: String?

    public init(
        healthReachable: Bool = false,
        state: NodeHQConnectionState = .offline,
        meta: MetaResponse? = nil,
        fleet: FleetResponse? = nil,
        localAI: LocalAIResponse? = nil,
        message: String? = nil
    ) {
        self.healthReachable = healthReachable
        self.state = state
        self.meta = meta
        self.fleet = fleet
        self.localAI = localAI
        self.message = message
    }
}

public enum LLMBackendKind: String, Codable, Sendable, Equatable {
    case llamaServer = "llama-server"
    case ollama
    case nodehqProxy = "nodehq"
    case none
}

public struct LLMSnapshot: Codable, Sendable, Equatable {
    public let reachable: Bool
    public let backend: LLMBackendKind
    public let isProcessing: Bool
    public let modelName: String
    public let quant: String?
    public let accelerator: String?
    public let genTps: Double?
    public let promptTps: Double?
    public let ttftMs: Double?
    public let kvCacheUsageRatio: Double?
    public let activeSlots: Int?
    public let totalSlots: Int?
    public let statusLabel: String

    public init(
        reachable: Bool = false,
        backend: LLMBackendKind = .none,
        isProcessing: Bool = false,
        modelName: String = "Offline",
        quant: String? = nil,
        accelerator: String? = nil,
        genTps: Double? = nil,
        promptTps: Double? = nil,
        ttftMs: Double? = nil,
        kvCacheUsageRatio: Double? = nil,
        activeSlots: Int? = nil,
        totalSlots: Int? = nil,
        statusLabel: String = "Offline"
    ) {
        self.reachable = reachable
        self.backend = backend
        self.isProcessing = isProcessing
        self.modelName = modelName
        self.quant = quant
        self.accelerator = accelerator
        self.genTps = genTps
        self.promptTps = promptTps
        self.ttftMs = ttftMs
        self.kvCacheUsageRatio = kvCacheUsageRatio
        self.activeSlots = activeSlots
        self.totalSlots = totalSlots
        self.statusLabel = statusLabel
    }

    public static let offline = LLMSnapshot()

    public var compactBadge: String {
        guard reachable else { return "LLM Off" }
        if let tps = genTps, tps > 0.05 {
            return String(format: "%.1f t/s", tps)
        }
        return isProcessing ? "Busy" : "Ready"
    }
}

public struct MemorySnapshot: Codable, Sendable, Equatable {
    public let usedGB: Double
    public let totalGB: Double
    public let usedPercent: Double
    public let swapUsedGB: Double
    public let swapTotalGB: Double
    public let swapDeltaGB: Double

    public init(
        usedGB: Double,
        totalGB: Double,
        usedPercent: Double,
        swapUsedGB: Double,
        swapTotalGB: Double,
        swapDeltaGB: Double
    ) {
        self.usedGB = usedGB
        self.totalGB = totalGB
        self.usedPercent = usedPercent
        self.swapUsedGB = swapUsedGB
        self.swapTotalGB = swapTotalGB
        self.swapDeltaGB = swapDeltaGB
    }

    public static let empty = MemorySnapshot(
        usedGB: 0,
        totalGB: 0,
        usedPercent: 0,
        swapUsedGB: 0,
        swapTotalGB: 0,
        swapDeltaGB: 0
    )

    public var compactRAMLabel: String {
        guard totalGB > 0 else { return "— RAM" }
        return String(format: "%.1fG", usedGB)
    }

    public var detailedRAMLabel: String {
        guard totalGB > 0 else { return "Unavailable" }
        return String(format: "%.1f / %.0f GB (%.0f%%)", usedGB, totalGB, usedPercent)
    }

    public var formattedSwapLabel: String {
        let base = String(format: "%.2f GB", swapUsedGB)
        let delta = formattedSwapDelta
        return "\(base) (\(delta))"
    }

    public var formattedSwapDelta: String {
        if abs(swapDeltaGB) < 0.005 {
            return "+0.00 GB"
        }
        let sign = swapDeltaGB >= 0 ? "+" : ""
        return String(format: "%@%.2f GB", sign, swapDeltaGB)
    }
}

public struct TelemetrySnapshot: Codable, Sendable, Equatable {
    public let timestamp: Date
    public let nodehq: NodeHQSnapshot
    public let llm: LLMSnapshot
    public let memory: MemorySnapshot

    public init(
        timestamp: Date = Date(),
        nodehq: NodeHQSnapshot = NodeHQSnapshot(),
        llm: LLMSnapshot = .offline,
        memory: MemorySnapshot = .empty
    ) {
        self.timestamp = timestamp
        self.nodehq = nodehq
        self.llm = llm
        self.memory = memory
    }

    /// Prefers direct LLM runtime telemetry when reachable, enriched or backed by NodeHQ `/api/local-ai`.
    public var effectiveLLM: LLMSnapshot {
        if llm.reachable {
            // Enrich missing fields from NodeHQ /api/local-ai if available.
            if let proxy = nodehq.localAI, proxy.reachable {
                let modelName: String
                if llm.modelName == "Local model" || llm.modelName == "llama-server model",
                   let proxyName = proxy.model?.name, !proxyName.isEmpty {
                    modelName = ModelNameCleaner.clean(modelPath: proxyName)
                } else {
                    modelName = llm.modelName
                }
                return LLMSnapshot(
                    reachable: true,
                    backend: llm.backend,
                    isProcessing: llm.isProcessing,
                    modelName: modelName,
                    quant: llm.quant ?? proxy.model?.quant,
                    accelerator: llm.accelerator ?? proxy.model?.accelerator,
                    genTps: llm.genTps ?? proxy.performance?.genTps,
                    promptTps: llm.promptTps ?? proxy.performance?.promptTps,
                    ttftMs: llm.ttftMs ?? proxy.performance?.ttftMs,
                    kvCacheUsageRatio: llm.kvCacheUsageRatio,
                    activeSlots: llm.activeSlots,
                    totalSlots: llm.totalSlots,
                    statusLabel: llm.statusLabel
                )
            }
            return llm
        }
        if let proxy = nodehq.localAI, proxy.reachable {
            let rawName = proxy.model?.name ?? "Local model"
            let cleaned = ModelNameCleaner.clean(modelPath: rawName)
            let gen = proxy.performance?.genTps
            return LLMSnapshot(
                reachable: true,
                backend: .nodehqProxy,
                isProcessing: (gen ?? 0) > 0,
                modelName: cleaned,
                quant: proxy.model?.quant,
                accelerator: proxy.model?.accelerator,
                genTps: gen,
                promptTps: proxy.performance?.promptTps,
                ttftMs: proxy.performance?.ttftMs,
                kvCacheUsageRatio: nil,
                activeSlots: nil,
                totalSlots: nil,
                statusLabel: proxy.status.isEmpty ? "Ready" : proxy.status.capitalized
            )
        }
        return .offline
    }
}

// MARK: - CLI --check / --dry-run JSON Output

public struct DryRunSummary: Encodable, Sendable {
    public struct NodeHQSummary: Encodable, Sendable {
        public let url: String
        public let healthReachable: Bool
        public let state: String
        public let authTokenConfigured: Bool
        public let version: String?
        public let demoMode: Bool?
        public let readOnly: Bool?
        public let fleetOnline: Int?
        public let fleetTotal: Int?
        public let message: String?

        enum CodingKeys: String, CodingKey {
            case url
            case healthReachable = "health_reachable"
            case state
            case authTokenConfigured = "auth_token_configured"
            case version
            case demoMode = "demo_mode"
            case readOnly = "read_only"
            case fleetOnline = "fleet_online"
            case fleetTotal = "fleet_total"
            case message
        }
    }

    public struct LLMSummary: Encodable, Sendable {
        public let url: String
        public let reachable: Bool
        public let backend: String
        public let model: String
        public let status: String
        public let genTps: Double?
        public let promptTps: Double?
        public let ttftMs: Double?

        enum CodingKeys: String, CodingKey {
            case url
            case reachable
            case backend
            case model
            case status
            case genTps = "gen_tps"
            case promptTps = "prompt_tps"
            case ttftMs = "ttft_ms"
        }
    }

    public struct MemorySummary: Encodable, Sendable {
        public let usedGB: Double
        public let totalGB: Double
        public let usedPercent: Double
        public let swapUsedGB: Double
        public let swapTotalGB: Double
        public let swapDeltaGB: Double

        enum CodingKeys: String, CodingKey {
            case usedGB = "used_gb"
            case totalGB = "total_gb"
            case usedPercent = "used_percent"
            case swapUsedGB = "swap_used_gb"
            case swapTotalGB = "swap_total_gb"
            case swapDeltaGB = "swap_delta_gb"
        }
    }

    public let app: String
    public let version: String
    public let timestamp: String
    public let nodehq: NodeHQSummary
    public let llm: LLMSummary
    public let memory: MemorySummary

    public init(config: NotchConfig, snapshot: TelemetrySnapshot) {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]

        let effectiveLLM = snapshot.effectiveLLM
        self.app = NodeHQNotchVersion.appName
        self.version = NodeHQNotchVersion.current
        self.timestamp = formatter.string(from: snapshot.timestamp)
        self.nodehq = NodeHQSummary(
            url: config.nodehqURL.absoluteString,
            healthReachable: snapshot.nodehq.healthReachable,
            state: snapshot.nodehq.state.rawValue,
            authTokenConfigured: config.apiToken != nil,
            version: snapshot.nodehq.meta?.version,
            demoMode: snapshot.nodehq.meta?.demoMode,
            readOnly: snapshot.nodehq.meta?.readOnly,
            fleetOnline: snapshot.nodehq.fleet?.summary.online,
            fleetTotal: snapshot.nodehq.fleet?.summary.total,
            message: snapshot.nodehq.message
        )
        self.llm = LLMSummary(
            url: config.llmURL.absoluteString,
            reachable: effectiveLLM.reachable,
            backend: effectiveLLM.backend.rawValue,
            model: effectiveLLM.modelName,
            status: effectiveLLM.statusLabel,
            genTps: effectiveLLM.genTps,
            promptTps: effectiveLLM.promptTps,
            ttftMs: effectiveLLM.ttftMs
        )
        self.memory = MemorySummary(
            usedGB: (snapshot.memory.usedGB * 100).rounded() / 100,
            totalGB: (snapshot.memory.totalGB * 100).rounded() / 100,
            usedPercent: (snapshot.memory.usedPercent * 10).rounded() / 10,
            swapUsedGB: (snapshot.memory.swapUsedGB * 100).rounded() / 100,
            swapTotalGB: (snapshot.memory.swapTotalGB * 100).rounded() / 100,
            swapDeltaGB: (snapshot.memory.swapDeltaGB * 100).rounded() / 100
        )
    }

    public func encodedJSON() throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        let data = try encoder.encode(self)
        return String(decoding: data, as: UTF8.self)
    }
}
