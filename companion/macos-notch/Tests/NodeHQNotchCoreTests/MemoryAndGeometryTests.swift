import CoreGraphics
import Foundation
import Testing
@testable import NodeHQNotchCore

@Suite("Darwin Memory & Notch Geometry")
struct MemoryAndGeometryTests {
    @Test("RAM and swap formatting plus swap delta from launch baseline")
    func memoryCalculationFormattingAndSwapDelta() {
        let gib: UInt64 = 1_073_741_824

        let sample1 = RawMemoryMetrics(
            totalBytes: 64 * gib,
            usedBytes: 32 * gib,
            swapUsedBytes: gib / 2,
            swapTotalBytes: 4 * gib
        )
        let snap1 = DarwinMemoryReader.computeSnapshot(from: sample1, baselineSwapUsedGB: 0.5)
        #expect(abs(snap1.totalGB - 64.0) < 0.001)
        #expect(abs(snap1.usedGB - 32.0) < 0.001)
        #expect(abs(snap1.usedPercent - 50.0) < 0.01)
        #expect(abs(snap1.swapUsedGB - 0.5) < 0.001)
        #expect(abs(snap1.swapDeltaGB - 0.0) < 0.001)
        #expect(snap1.compactRAMLabel == "32.0G")
        #expect(snap1.detailedRAMLabel == "32.0 / 64 GB (50%)")
        #expect(snap1.formattedSwapLabel == "0.50 GB (+0.00 GB)")

        let sample2 = RawMemoryMetrics(
            totalBytes: 64 * gib,
            usedBytes: 48 * gib,
            swapUsedBytes: UInt64(1.25 * Double(gib)),
            swapTotalBytes: 4 * gib
        )
        let snap2 = DarwinMemoryReader.computeSnapshot(from: sample2, baselineSwapUsedGB: 0.5)
        #expect(abs(snap2.swapDeltaGB - 0.75) < 0.001)
        #expect(snap2.formattedSwapDelta == "+0.75 GB")
        #expect(snap2.formattedSwapLabel == "1.25 GB (+0.75 GB)")
    }

    @Test("DarwinMemoryReader captures launch baseline on first read and tracks delta")
    func darwinMemoryReaderBaselineCapture() {
        let gib: UInt64 = 1_073_741_824
        let counter = LockedCounter()

        let reader = DarwinMemoryReader {
            let call = counter.next()
            let swapBytes = call == 1 ? gib : (2 * gib)
            return RawMemoryMetrics(
                totalBytes: 32 * gib,
                usedBytes: 16 * gib,
                swapUsedBytes: swapBytes,
                swapTotalBytes: 4 * gib
            )
        }

        let first = reader.readSnapshot()
        #expect(abs(first.swapDeltaGB - 0.0) < 0.001)

        let second = reader.readSnapshot()
        #expect(abs(second.swapUsedGB - 2.0) < 0.001)
        #expect(abs(second.swapDeltaGB - 1.0) < 0.001)
    }

    @Test("Live Darwin memory reader returns valid physical host metrics")
    func liveDarwinMemoryReaderReturnsValidHostStats() {
        let reader = DarwinMemoryReader()
        let snapshot = reader.readSnapshot()
        #expect(snapshot.totalGB > 0.5)
        #expect(snapshot.usedGB >= 0.0)
        #expect(snapshot.usedGB <= snapshot.totalGB + 0.01)
        #expect(snapshot.usedPercent >= 0.0)
        #expect(snapshot.usedPercent <= 100.0)
        #expect(abs(snapshot.swapDeltaGB) < 0.001)
    }

    @Test("Notch geometry adapts to MacBook hardware notch")
    func notchGeometryOnMacBookWithHardwareNotch() {
        let screen = ScreenMetrics(
            frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
            visibleFrame: CGRect(x: 0, y: 0, width: 1512, height: 944),
            safeAreaTop: 38,
            auxiliaryTopLeft: CGRect(x: 0, y: 944, width: 660, height: 38),
            auxiliaryTopRight: CGRect(x: 852, y: 944, width: 660, height: 38)
        )

        #expect(screen.hasHardwareNotch == true)
        #expect(screen.hardwareNotchWidth == 192)
        #expect(screen.hardwareNotchHeight == 38)
        #expect(NotchGeometry.topContentInset(for: screen) == 38)

        let compact = NotchGeometry.compactPillFrame(for: screen)
        #expect(compact.maxY == screen.frame.maxY)
        #expect(abs(compact.midX - screen.frame.midX) <= 1.0)
        #expect(compact.width > screen.hardwareNotchWidth)
        #expect(compact.height == NotchLayoutSpec.default.compactContentSize.height + 38)

        let expanded = NotchGeometry.expandedPanelFrame(for: screen)
        #expect(expanded.maxY == screen.frame.maxY)
        #expect(abs(expanded.midX - screen.frame.midX) <= 1.0)
        #expect(expanded.height > compact.height)
    }

    @Test("Notch geometry simulates clean top-center pill on Mac Studio / external monitor")
    func notchGeometryOnExternalMonitorWithoutNotch() {
        let screen = ScreenMetrics(
            frame: CGRect(x: 0, y: 0, width: 2560, height: 1440),
            visibleFrame: CGRect(x: 0, y: 0, width: 2560, height: 1415),
            safeAreaTop: 0,
            auxiliaryTopLeft: nil,
            auxiliaryTopRight: nil
        )

        #expect(screen.hasHardwareNotch == false)
        #expect(screen.hardwareNotchWidth == 0)
        #expect(NotchGeometry.topContentInset(for: screen) == 0)

        let compact = NotchGeometry.compactPillFrame(for: screen)
        #expect(compact.maxY == 1440)
        #expect(abs(compact.midX - 1280) <= 1.0)
        #expect(compact.width == NotchLayoutSpec.default.compactContentSize.width)
        #expect(compact.height == NotchLayoutSpec.default.compactContentSize.height)

        let windowRect = NotchGeometry.windowFrame(for: screen, expanded: false)
        #expect(windowRect.maxY == 1440)
        #expect(windowRect.width == compact.width + (NotchLayoutSpec.default.horizontalShadowPadding * 2))
    }

    @Test("Notch geometry clamps expanded panel within narrow displays")
    func notchGeometryClampsOnNarrowScreen() {
        let narrow = ScreenMetrics(
            frame: CGRect(x: 0, y: 0, width: 320, height: 600),
            safeAreaTop: 0
        )
        let expanded = NotchGeometry.expandedPanelFrame(for: narrow)
        #expect(expanded.minX >= narrow.frame.minX + NotchLayoutSpec.default.screenEdgeMargin)
        #expect(expanded.maxX <= narrow.frame.maxX - NotchLayoutSpec.default.screenEdgeMargin)
        #expect(expanded.maxY == narrow.frame.maxY)
    }
}

private final class LockedCounter: @unchecked Sendable {
    private let lock = NSLock()
    private var value = 0

    func next() -> Int {
        lock.withLock {
            value += 1
            return value
        }
    }
}
