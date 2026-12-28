import Darwin
import Foundation

public protocol MemoryReaderProtocol: Sendable {
    func readSnapshot() -> MemorySnapshot
}

public struct RawMemoryMetrics: Sendable, Equatable {
    public let totalBytes: UInt64
    public let usedBytes: UInt64
    public let swapUsedBytes: UInt64
    public let swapTotalBytes: UInt64

    public init(
        totalBytes: UInt64,
        usedBytes: UInt64,
        swapUsedBytes: UInt64,
        swapTotalBytes: UInt64
    ) {
        self.totalBytes = totalBytes
        self.usedBytes = usedBytes
        self.swapUsedBytes = swapUsedBytes
        self.swapTotalBytes = swapTotalBytes
    }
}

/// Native Darwin unified memory & swap reader.
/// Uses `sysctlbyname("hw.memsize")`, `host_statistics64(HOST_VM_INFO64)`, and `sysctlbyname("vm.swapusage")`
/// directly via Darwin C APIs with zero subprocesses.
public final class DarwinMemoryReader: MemoryReaderProtocol, @unchecked Sendable {
    private static let bytesPerGiB: Double = 1_073_741_824.0

    private let lock = NSLock()
    private var baselineSwapUsedGB: Double?
    private let sampler: @Sendable () -> RawMemoryMetrics

    public init(
        baselineSwapUsedGB: Double? = nil,
        sampler: @escaping @Sendable () -> RawMemoryMetrics = DarwinMemoryReader.readSystemMemoryMetrics
    ) {
        self.baselineSwapUsedGB = baselineSwapUsedGB
        self.sampler = sampler
    }

    public func readSnapshot() -> MemorySnapshot {
        let raw = sampler()
        let currentSwapUsedGB = Double(raw.swapUsedBytes) / Self.bytesPerGiB

        let baseline: Double = lock.withLock {
            if let existing = baselineSwapUsedGB {
                return existing
            }
            baselineSwapUsedGB = currentSwapUsedGB
            return currentSwapUsedGB
        }

        return Self.computeSnapshot(from: raw, baselineSwapUsedGB: baseline)
    }

    public static func computeSnapshot(
        from raw: RawMemoryMetrics,
        baselineSwapUsedGB: Double
    ) -> MemorySnapshot {
        let totalGB = Double(raw.totalBytes) / bytesPerGiB
        let clampedUsedBytes = min(raw.usedBytes, raw.totalBytes)
        let usedGB = Double(clampedUsedBytes) / bytesPerGiB
        let usedPercent = totalGB > 0 ? min(100.0, max(0.0, (usedGB / totalGB) * 100.0)) : 0.0

        let swapUsedGB = Double(raw.swapUsedBytes) / bytesPerGiB
        let swapTotalGB = Double(raw.swapTotalBytes) / bytesPerGiB
        let swapDeltaGB = swapUsedGB - baselineSwapUsedGB

        return MemorySnapshot(
            usedGB: usedGB,
            totalGB: totalGB,
            usedPercent: usedPercent,
            swapUsedGB: swapUsedGB,
            swapTotalGB: swapTotalGB,
            swapDeltaGB: swapDeltaGB
        )
    }

    public static func readSystemMemoryMetrics() -> RawMemoryMetrics {
        let totalBytes = readPhysicalMemoryBytes()
        let usedBytes = readUsedMemoryBytes(totalBytes: totalBytes)
        let (swapUsed, swapTotal) = readSwapUsageBytes()
        return RawMemoryMetrics(
            totalBytes: totalBytes,
            usedBytes: usedBytes,
            swapUsedBytes: swapUsed,
            swapTotalBytes: swapTotal
        )
    }

    private static func readPhysicalMemoryBytes() -> UInt64 {
        var memsize: UInt64 = 0
        var size = MemoryLayout<UInt64>.size
        let status = sysctlbyname("hw.memsize", &memsize, &size, nil, 0)
        return status == 0 ? memsize : 0
    }

    private static func readUsedMemoryBytes(totalBytes: UInt64) -> UInt64 {
        let hostPort = mach_host_self()
        defer { mach_port_deallocate(mach_task_self_, hostPort) }

        var pageSize: vm_size_t = 0
        if host_page_size(hostPort, &pageSize) != KERN_SUCCESS || pageSize == 0 {
            let fallback = sysconf(_SC_PAGESIZE)
            pageSize = fallback > 0 ? vm_size_t(fallback) : 4096
        }

        var vmStats = vm_statistics64()
        var count = mach_msg_type_number_t(
            MemoryLayout<vm_statistics64_data_t>.stride / MemoryLayout<integer_t>.stride
        )

        let kr: kern_return_t = withUnsafeMutablePointer(to: &vmStats) { statsPtr in
            statsPtr.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { intPtr in
                host_statistics64(hostPort, HOST_VM_INFO64, intPtr, &count)
            }
        }
        guard kr == KERN_SUCCESS else {
            return 0
        }

        // Matches macOS Activity Monitor "Memory Used": App (internal - purgeable) + Wired + Compressed.
        let internalPages = UInt64(vmStats.internal_page_count)
        let purgeablePages = UInt64(vmStats.purgeable_count)
        let wiredPages = UInt64(vmStats.wire_count)
        let compressedPages = UInt64(vmStats.compressor_page_count)

        let usedPages: UInt64
        if internalPages > 0 {
            let appPages = internalPages > purgeablePages ? (internalPages - purgeablePages) : 0
            usedPages = appPages + wiredPages + compressedPages
        } else {
            usedPages = UInt64(vmStats.active_count) + wiredPages + compressedPages
        }

        let usedBytes = usedPages &* UInt64(pageSize)
        return totalBytes > 0 ? min(usedBytes, totalBytes) : usedBytes
    }

    private static func readSwapUsageBytes() -> (used: UInt64, total: UInt64) {
        var swap = xsw_usage()
        var size = MemoryLayout<xsw_usage>.size
        let status = sysctlbyname("vm.swapusage", &swap, &size, nil, 0)
        guard status == 0 else {
            return (0, 0)
        }
        return (swap.xsu_used, swap.xsu_total)
    }
}
