import AppKit
import NodeHQNotchCore
import SwiftUI

final class NotchPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

/// Hosting view that only accepts clicks inside the visible glass shell. The transparent
/// shadow margin around the shell passes clicks through to the menu bar or windows below.
final class NotchHostingView: NSHostingView<NotchHUDView> {
    private let store: TelemetryStore
    private let layoutSpec: NotchLayoutSpec

    init(store: TelemetryStore, layoutSpec: NotchLayoutSpec) {
        self.store = store
        self.layoutSpec = layoutSpec
        super.init(rootView: NotchHUDView(store: store, layoutSpec: layoutSpec))
    }

    @available(*, unavailable)
    required init(rootView: NotchHUDView) {
        fatalError("init(rootView:) is unavailable")
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) is unavailable")
    }

    override func hitTest(_ point: NSPoint) -> NSView? {
        let local = convert(point, from: superview)
        let topLeft = isFlipped
            ? CGPoint(x: local.x, y: local.y)
            : CGPoint(x: local.x, y: bounds.height - local.y)
        let expanded = store.isExpanded
        let visibleWidth = expanded ? store.expandedContentWidth : store.compactContentWidth
        let visibleHeight = (expanded
            ? layoutSpec.expandedContentSize.height
            : layoutSpec.compactContentSize.height) + store.topContentInset
        let shell = NotchGeometry.visibleShellRect(
            windowSize: bounds.size,
            visibleWidth: visibleWidth,
            visibleHeight: visibleHeight,
            spec: layoutSpec
        )
        guard NotchGeometry.shellContains(topLeft, shell: shell, bottomRadius: expanded ? 22 : 18) else {
            return nil
        }
        return super.hitTest(point)
    }
}

@MainActor
final class NotchPanelController {
    private let store: TelemetryStore
    private let layoutSpec: NotchLayoutSpec
    private let panel: NotchPanel
    private var screenObserver: NSObjectProtocol?
    private var collapseResizeTask: Task<Void, Never>?
    private var mouseMonitors: [Any] = []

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

        let hostingView = NotchHostingView(store: store, layoutSpec: layoutSpec)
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
        installMousePassthroughMonitors()
    }

    /// The transparent shadow margin must not swallow clicks meant for windows underneath.
    /// A view-level `hitTest` returning nil does not pass clicks through the window, so the
    /// panel ignores mouse events whenever the cursor is inside its frame but outside the
    /// visible glass shell. Mouse-moved monitors need no Accessibility permission.
    private func installMousePassthroughMonitors() {
        guard mouseMonitors.isEmpty else { return }
        let mask: NSEvent.EventTypeMask = [.mouseMoved, .leftMouseDragged, .rightMouseDragged]
        if let global = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.updateMousePassthrough() }
        }) {
            mouseMonitors.append(global)
        }
        if let local = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] event in
            MainActor.assumeIsolated { self?.updateMousePassthrough() }
            return event
        }) {
            mouseMonitors.append(local)
        }
    }

    private func updateMousePassthrough() {
        let mouse = NSEvent.mouseLocation
        guard panel.frame.contains(mouse) else {
            if panel.ignoresMouseEvents { panel.ignoresMouseEvents = false }
            return
        }
        // Keep the panel interactive while Settings is open so the popover is not disturbed.
        if store.isSettingsPresented {
            if panel.ignoresMouseEvents { panel.ignoresMouseEvents = false }
            return
        }
        let local = CGPoint(x: mouse.x - panel.frame.minX, y: panel.frame.maxY - mouse.y)
        let expanded = store.isExpanded
        let shell = NotchGeometry.visibleShellRect(
            windowSize: panel.frame.size,
            visibleWidth: expanded ? store.expandedContentWidth : store.compactContentWidth,
            visibleHeight: (expanded
                ? layoutSpec.expandedContentSize.height
                : layoutSpec.compactContentSize.height) + store.topContentInset,
            spec: layoutSpec
        )
        let inside = NotchGeometry.shellContains(local, shell: shell, bottomRadius: expanded ? 22 : 18)
        if panel.ignoresMouseEvents == inside {
            panel.ignoresMouseEvents = !inside
        }
    }

    func close() {
        collapseResizeTask?.cancel()
        for monitor in mouseMonitors {
            NSEvent.removeMonitor(monitor)
        }
        mouseMonitors.removeAll()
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
        let screens = NSScreen.screens
        let flags = screens.map { $0.safeAreaInsets.top > 0 }
        let screen: NSScreen?
        if let index = NotchGeometry.preferredScreenIndex(notchFlags: flags), index < screens.count {
            screen = screens[index]
        } else {
            screen = screens.first
        }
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
