import AppKit
import NodeHQNotchCore
import SwiftUI

final class NotchPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

@MainActor
final class NotchPanelController {
    private let store: TelemetryStore
    private let layoutSpec: NotchLayoutSpec
    private let panel: NotchPanel
    private var screenObserver: NSObjectProtocol?
    private var collapseResizeTask: Task<Void, Never>?

    init(store: TelemetryStore, layoutSpec: NotchLayoutSpec = .default) {
        self.store = store
        self.layoutSpec = layoutSpec

        let initialMetrics = Self.activeScreenMetrics()
        let initialFrame = NotchGeometry.windowFrame(
            for: initialMetrics,
            expanded: false,
            spec: layoutSpec
        )

        let panel = NotchPanel(
            contentRect: initialFrame,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.hidesOnDeactivate = false
        panel.isMovable = false
        panel.ignoresMouseEvents = false
        panel.acceptsMouseMovedEvents = true
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true

        let hostingView = NSHostingView(
            rootView: NotchHUDView(store: store, layoutSpec: layoutSpec)
        )
        hostingView.autoresizingMask = [.width, .height]
        panel.contentView = hostingView

        self.panel = panel

        store.updateScreenLayout(metrics: initialMetrics)
        store.onExpansionChange = { [weak self] expanded in
            self?.handleExpansionChange(expanded)
        }

        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.reposition(expanded: self?.store.isExpanded ?? false)
            }
        }
    }

    func show() {
        reposition(expanded: store.isExpanded)
        panel.orderFrontRegardless()
    }

    func close() {
        collapseResizeTask?.cancel()
        if let screenObserver {
            NotificationCenter.default.removeObserver(screenObserver)
        }
        panel.close()
    }

    private func handleExpansionChange(_ expanded: Bool) {
        collapseResizeTask?.cancel()
        if expanded {
            reposition(expanded: true)
        } else {
            // Allow SwiftUI collapse transition to finish before shrinking window bounds.
            let delayNs: UInt64 = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
                ? 130_000_000
                : 280_000_000
            collapseResizeTask = Task { [weak self] in
                try? await Task.sleep(nanoseconds: delayNs)
                guard let self, !Task.isCancelled, !self.store.isExpanded else { return }
                self.reposition(expanded: false)
            }
        }
    }

    private func reposition(expanded: Bool) {
        let metrics = Self.activeScreenMetrics()
        store.updateScreenLayout(metrics: metrics)
        let targetFrame = NotchGeometry.windowFrame(
            for: metrics,
            expanded: expanded,
            spec: layoutSpec
        )
        panel.setFrame(targetFrame, display: true, animate: false)
    }

    static func activeScreenMetrics() -> ScreenMetrics {
        let screen = NSScreen.main ?? NSScreen.screens.first
        guard let screen else {
            return ScreenMetrics(frame: CGRect(x: 0, y: 0, width: 1440, height: 900))
        }
        return ScreenMetrics(
            frame: screen.frame,
            visibleFrame: screen.visibleFrame,
            safeAreaTop: screen.safeAreaInsets.top,
            auxiliaryTopLeft: screen.auxiliaryTopLeftArea,
            auxiliaryTopRight: screen.auxiliaryTopRightArea
        )
    }
}
