import AppKit
import SwiftUI

/// Palette and material helpers for the Apple Glacier Liquid Glass aesthetic.
/// Uses bright frosted glacier white-and-blue glass with directional specular highlights,
/// diffuse reading surfaces for dense telemetry, and accessible high-contrast opaque fallbacks.
enum GlacierTheme {
    // Primary glacier accent spectrum
    static let glacierBlue = Color(red: 0.0, green: 0.478, blue: 1.0)         // #007AFF
    static let glacierSky = Color(red: 0.220, green: 0.741, blue: 0.973)    // #38BDF8
    static let glacierIce = Color(red: 0.935, green: 0.968, blue: 1.0)      // crisp ice-white tint

    // Ink & neutral hierarchy (high contrast on light frosted glass)
    static let inkPrimary = Color(red: 0.059, green: 0.090, blue: 0.165)    // #0F172A
    static let inkSecondary = Color(red: 0.278, green: 0.333, blue: 0.412)  // #475569
    static let inkMuted = Color(red: 0.412, green: 0.475, blue: 0.561)      // #64748B

    // Semantic telemetry statuses
    static let statusOnline = Color(red: 0.063, green: 0.725, blue: 0.506)  // #10B981
    static let statusIdle = Color(red: 0.961, green: 0.620, blue: 0.043)    // #F59E0B
    static let statusOffline = Color(red: 0.580, green: 0.639, blue: 0.722) // #94A3B8
    static let statusAlert = Color(red: 0.937, green: 0.267, blue: 0.267)   // #EF4444

    // Accessible opaque fallbacks (Reduce Transparency)
    static let opaqueShellBackground = Color(red: 0.965, green: 0.980, blue: 0.996)
    static let opaqueCardBackground = Color.white
    static let opaqueBorder = Color(red: 0.74, green: 0.82, blue: 0.91)
}

/// Light-vibrancy NSVisualEffectView wrapper pinned to `.aqua` appearance so the notch HUD
/// always maintains its luminous Glacier Liquid Glass finish even over dark wallpapers.
struct GlacierVibrancyView: NSViewRepresentable {
    var material: NSVisualEffectView.Material = .hudWindow
    var blendingMode: NSVisualEffectView.BlendingMode = .behindWindow

    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = material
        view.blendingMode = blendingMode
        view.state = .active
        view.appearance = NSAppearance(named: .aqua)
        view.isEmphasized = true
        return view
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {
        nsView.material = material
        nsView.blendingMode = blendingMode
        nsView.state = .active
        nsView.appearance = NSAppearance(named: .aqua)
    }
}

/// Top-edge-anchored notch silhouette: flat top corners flush against the bezel/notch,
/// continuous rounded bottom corners.
struct NotchShellShape: Shape {
    var bottomRadius: CGFloat

    var animatableData: CGFloat {
        get { bottomRadius }
        set { bottomRadius = newValue }
    }

    func path(in rect: CGRect) -> Path {
        let r = min(bottomRadius, min(rect.width / 2, rect.height))
        var path = Path()
        path.move(to: CGPoint(x: rect.minX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - r))
        path.addQuadCurve(
            to: CGPoint(x: rect.maxX - r, y: rect.maxY),
            control: CGPoint(x: rect.maxX, y: rect.maxY)
        )
        path.addLine(to: CGPoint(x: rect.minX + r, y: rect.maxY))
        path.addQuadCurve(
            to: CGPoint(x: rect.minX, y: rect.maxY - r),
            control: CGPoint(x: rect.minX, y: rect.maxY)
        )
        path.closeSubpath()
        return path
    }
}

/// Full Glacier Liquid Glass shell background + directional specular rim highlight.
struct GlacierGlassShellBackground: View {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    let bottomRadius: CGFloat

    var body: some View {
        let shape = NotchShellShape(bottomRadius: bottomRadius)

        ZStack {
            if reduceTransparency {
                shape
                    .fill(GlacierTheme.opaqueShellBackground)
                    .overlay(
                        shape.stroke(GlacierTheme.opaqueBorder, lineWidth: 1.25)
                    )
            } else {
                // Base light frosted glass + ultraThinMaterial + glacier blue/white luminosity sweep
                GlacierVibrancyView(material: .popover, blendingMode: .behindWindow)
                    .overlay(Rectangle().fill(.ultraThinMaterial))
                    .overlay(
                        LinearGradient(
                            colors: [
                                Color.white.opacity(0.76),
                                GlacierTheme.glacierIce.opacity(0.62),
                                GlacierTheme.glacierSky.opacity(0.16)
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    .overlay(
                        RadialGradient(
                            colors: [
                                GlacierTheme.glacierBlue.opacity(0.11),
                                Color.clear
                            ],
                            center: .topTrailing,
                            startRadius: 6,
                            endRadius: 240
                        )
                    )
                    .clipShape(shape)
                    .overlay(
                        // Crisp directional specular glass rim highlight
                        shape
                            .stroke(
                                LinearGradient(
                                    colors: [
                                        Color.white.opacity(0.95),
                                        GlacierTheme.glacierSky.opacity(0.45),
                                        GlacierTheme.glacierBlue.opacity(0.28)
                                    ],
                                    startPoint: .top,
                                    endPoint: .bottom
                                ),
                                lineWidth: 1.0
                            )
                    )
            }
        }
        .shadow(
            color: GlacierTheme.glacierBlue.opacity(reduceTransparency ? 0.14 : 0.16),
            radius: 14,
            x: 0,
            y: 7
        )
        .shadow(
            color: Color.black.opacity(0.08),
            radius: 4,
            x: 0,
            y: 2
        )
    }
}

/// Quiet diffuse inner card surface for dense telemetry tables and readouts
/// (so text never fights wallpaper behind the glass).
struct GlacierSectionCard<Content: View>: View {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @ViewBuilder let content: () -> Content

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 12, style: .continuous)
        content()
            .padding(10)
            .background {
                if reduceTransparency {
                    shape
                        .fill(GlacierTheme.opaqueCardBackground)
                        .overlay(shape.stroke(GlacierTheme.opaqueBorder, lineWidth: 1))
                } else {
                    shape
                        .fill(Color.white.opacity(0.66))
                        .overlay(
                            shape.stroke(
                                LinearGradient(
                                    colors: [
                                        Color.white.opacity(0.9),
                                        GlacierTheme.glacierSky.opacity(0.22)
                                    ],
                                    startPoint: .topLeading,
                                    endPoint: .bottomTrailing
                                ),
                                lineWidth: 0.9
                            )
                        )
                }
            }
    }
}

struct GlacierPillButtonStyle: ButtonStyle {
    var prominent: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(prominent ? Color.white : GlacierTheme.inkPrimary)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background {
                let shape = Capsule(style: .continuous)
                if prominent {
                    shape
                        .fill(
                            LinearGradient(
                                colors: [GlacierTheme.glacierBlue, GlacierTheme.glacierSky],
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                        )
                } else {
                    shape
                        .fill(Color.white.opacity(configuration.isPressed ? 0.55 : 0.78))
                        .overlay(shape.stroke(GlacierTheme.glacierBlue.opacity(0.22), lineWidth: 0.8))
                }
            }
            .opacity(configuration.isPressed ? 0.82 : 1.0)
            .scaleEffect(configuration.isPressed ? 0.98 : 1.0)
    }
}
