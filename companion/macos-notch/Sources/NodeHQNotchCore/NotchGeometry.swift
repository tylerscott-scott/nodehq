import CoreGraphics
import Foundation

public struct ScreenMetrics: Sendable, Equatable {
    public let frame: CGRect
    public let visibleFrame: CGRect
    public let safeAreaTop: CGFloat
    public let auxiliaryTopLeft: CGRect?
    public let auxiliaryTopRight: CGRect?

    public init(
        frame: CGRect,
        visibleFrame: CGRect? = nil,
        safeAreaTop: CGFloat = 0,
        auxiliaryTopLeft: CGRect? = nil,
        auxiliaryTopRight: CGRect? = nil
    ) {
        self.frame = frame
        self.visibleFrame = visibleFrame ?? frame
        self.safeAreaTop = max(0, safeAreaTop)
        self.auxiliaryTopLeft = auxiliaryTopLeft
        self.auxiliaryTopRight = auxiliaryTopRight
    }

    public var hasHardwareNotch: Bool {
        if safeAreaTop > 0 {
            return true
        }
        if let left = auxiliaryTopLeft, let right = auxiliaryTopRight,
           !left.isEmpty, !right.isEmpty, right.minX > left.maxX {
            return true
        }
        return false
    }

    public var hardwareNotchWidth: CGFloat {
        if let left = auxiliaryTopLeft, let right = auxiliaryTopRight,
           !left.isEmpty, !right.isEmpty, right.minX > left.maxX {
            return right.minX - left.maxX
        }
        return safeAreaTop > 0 ? 180 : 0
    }

    public var hardwareNotchHeight: CGFloat {
        if safeAreaTop > 0 {
            return safeAreaTop
        }
        if let left = auxiliaryTopLeft, let right = auxiliaryTopRight,
           !left.isEmpty, !right.isEmpty, right.minX > left.maxX {
            return max(left.height, right.height)
        }
        return 0
    }
}

public struct NotchLayoutSpec: Sendable, Equatable {
    public let compactContentSize: CGSize
    public let expandedContentSize: CGSize
    public let horizontalShadowPadding: CGFloat
    public let bottomShadowPadding: CGFloat
    public let screenEdgeMargin: CGFloat

    public init(
        compactContentSize: CGSize = CGSize(width: 286, height: 34),
        expandedContentSize: CGSize = CGSize(width: 388, height: 430),
        horizontalShadowPadding: CGFloat = 18,
        bottomShadowPadding: CGFloat = 22,
        screenEdgeMargin: CGFloat = 12
    ) {
        self.compactContentSize = compactContentSize
        self.expandedContentSize = expandedContentSize
        self.horizontalShadowPadding = horizontalShadowPadding
        self.bottomShadowPadding = bottomShadowPadding
        self.screenEdgeMargin = screenEdgeMargin
    }

    public static let `default` = NotchLayoutSpec()
}

public enum NotchGeometry {
    /// Top inset reserved inside the glass shell so content is never occluded by a physical MacBook camera notch.
    public static func topContentInset(for screen: ScreenMetrics) -> CGFloat {
        screen.hasHardwareNotch ? screen.hardwareNotchHeight : 0
    }

    /// Computes the visible glass pill bounds (excluding shadow padding) in screen coordinates.
    public static func compactPillFrame(
        for screen: ScreenMetrics,
        spec: NotchLayoutSpec = .default
    ) -> CGRect {
        let minWidth = screen.hasHardwareNotch
            ? max(spec.compactContentSize.width, screen.hardwareNotchWidth + 56)
            : spec.compactContentSize.width
        let maxAllowedWidth = max(160, screen.frame.width - (spec.screenEdgeMargin * 2))
        let width = min(minWidth, maxAllowedWidth)
        let height = spec.compactContentSize.height + topContentInset(for: screen)
        return anchoredTopCenterRect(
            width: width,
            height: height,
            in: screen.frame,
            edgeMargin: spec.screenEdgeMargin
        )
    }

    /// Computes the visible expanded glass panel bounds (excluding shadow padding) in screen coordinates.
    public static func expandedPanelFrame(
        for screen: ScreenMetrics,
        spec: NotchLayoutSpec = .default
    ) -> CGRect {
        let maxAllowedWidth = max(240, screen.frame.width - (spec.screenEdgeMargin * 2))
        let width = min(spec.expandedContentSize.width, maxAllowedWidth)
        let maxAllowedHeight = max(220, screen.frame.height - 48)
        let desiredHeight = spec.expandedContentSize.height + topContentInset(for: screen)
        let height = min(desiredHeight, maxAllowedHeight)
        return anchoredTopCenterRect(
            width: width,
            height: height,
            in: screen.frame,
            edgeMargin: spec.screenEdgeMargin
        )
    }

    /// Computes the full transparent NSPanel window frame (including shadow bleed padding) for the active state.
    public static func windowFrame(
        for screen: ScreenMetrics,
        expanded: Bool,
        spec: NotchLayoutSpec = .default
    ) -> CGRect {
        let visibleRect = expanded
            ? expandedPanelFrame(for: screen, spec: spec)
            : compactPillFrame(for: screen, spec: spec)
        return CGRect(
            x: visibleRect.minX - spec.horizontalShadowPadding,
            y: visibleRect.minY - spec.bottomShadowPadding,
            width: visibleRect.width + (spec.horizontalShadowPadding * 2),
            height: visibleRect.height + spec.bottomShadowPadding
        )
    }

    /// Index of the screen the HUD should attach to: the first screen with a hardware notch
    /// (`safeAreaInsets.top > 0` or auxiliary notch areas), otherwise the first screen
    /// (the menu-bar display). Never follows keyboard focus the way `NSScreen.main` does.
    public static func preferredScreenIndex(notchFlags: [Bool]) -> Int? {
        if let notched = notchFlags.firstIndex(of: true) {
            return notched
        }
        return notchFlags.isEmpty ? nil : 0
    }

    /// Visible glass width of the compact pill, matching `compactPillFrame` (widens past a
    /// hardware notch and clamps to narrow screens).
    public static func compactContentWidth(
        for screen: ScreenMetrics,
        spec: NotchLayoutSpec = .default
    ) -> CGFloat {
        compactPillFrame(for: screen, spec: spec).width
    }

    /// Visible glass width of the expanded panel, matching `expandedPanelFrame`.
    public static func expandedContentWidth(
        for screen: ScreenMetrics,
        spec: NotchLayoutSpec = .default
    ) -> CGFloat {
        expandedPanelFrame(for: screen, spec: spec).width
    }

    /// The visible glass shell inside the transparent window, in window coordinates with a
    /// top-left origin. The window adds shadow padding on the left, right, and bottom.
    public static func visibleShellRect(
        windowSize: CGSize,
        visibleWidth: CGFloat,
        visibleHeight: CGFloat,
        spec: NotchLayoutSpec = .default
    ) -> CGRect {
        let width = min(visibleWidth, max(0, windowSize.width - (spec.horizontalShadowPadding * 2)))
        let height = min(visibleHeight, max(0, windowSize.height - spec.bottomShadowPadding))
        let x = ((windowSize.width - width) / 2).rounded()
        return CGRect(x: x, y: 0, width: width, height: height)
    }

    /// Hit test for the shell shape (square top corners, rounded bottom corners), using a
    /// top-left origin. Points in the transparent shadow margin return false so clicks pass
    /// through to whatever is underneath.
    public static func shellContains(
        _ point: CGPoint,
        shell: CGRect,
        bottomRadius: CGFloat
    ) -> Bool {
        guard point.x >= shell.minX, point.x <= shell.maxX,
              point.y >= shell.minY, point.y <= shell.maxY else {
            return false
        }
        let r = max(0, min(bottomRadius, min(shell.width / 2, shell.height)))
        guard r > 0, point.y > shell.maxY - r else {
            return true
        }
        let dy = point.y - (shell.maxY - r)
        if point.x < shell.minX + r {
            let dx = point.x - (shell.minX + r)
            return (dx * dx) + (dy * dy) <= r * r
        }
        if point.x > shell.maxX - r {
            let dx = point.x - (shell.maxX - r)
            return (dx * dx) + (dy * dy) <= r * r
        }
        return true
    }

    private static func anchoredTopCenterRect(
        width: CGFloat,
        height: CGFloat,
        in screenFrame: CGRect,
        edgeMargin: CGFloat
    ) -> CGRect {
        let rawX = screenFrame.midX - (width / 2.0)
        let minX = screenFrame.minX + edgeMargin
        let maxX = max(minX, screenFrame.maxX - edgeMargin - width)
        let clampedX = min(max(rawX, minX), maxX)
        let y = screenFrame.maxY - height
        return CGRect(x: clampedX.rounded(), y: y.rounded(), width: width.rounded(), height: height.rounded())
    }
}
