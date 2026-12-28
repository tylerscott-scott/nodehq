import NodeHQNotchCore
import SwiftUI

struct NotchHUDView: View {
    @Bindable var store: TelemetryStore
    let layoutSpec: NotchLayoutSpec

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    private var effectiveLLM: LLMSnapshot {
        store.snapshot.effectiveLLM
    }

    private var transitionAnimation: Animation {
        reduceMotion
            ? .easeOut(duration: 0.12)
            : .spring(response: 0.30, dampingFraction: 0.86)
    }

    var body: some View {
        VStack(spacing: 0) {
            shellContent
                .padding(.top, store.topContentInset)
                .frame(
                    width: store.isExpanded ? store.expandedContentWidth : compactWidth,
                    height: (store.isExpanded ? layoutSpec.expandedContentSize.height : layoutSpec.compactContentSize.height) + store.topContentInset,
                    alignment: .top
                )
                .background(
                    GlacierGlassShellBackground(bottomRadius: store.isExpanded ? 22 : 18)
                )
                .contentShape(NotchShellShape(bottomRadius: store.isExpanded ? 22 : 18))
                .onHover { hovering in
                    store.setHovered(hovering)
                }
                .animation(transitionAnimation, value: store.isExpanded)

            Spacer(minLength: 0)
        }
        .padding(.horizontal, layoutSpec.horizontalShadowPadding)
        .padding(.bottom, layoutSpec.bottomShadowPadding)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .environment(\.colorScheme, .light)
        .onAppear {
            if !reduceMotion {
                withAnimation(.easeInOut(duration: 2.0).repeatForever(autoreverses: true)) {
                    store.pulseActive = true
                }
            }
        }
    }

    private var compactWidth: CGFloat {
        store.compactContentWidth
    }

    @ViewBuilder
    private var shellContent: some View {
        if store.isExpanded {
            expandedView
                .transition(reduceMotion ? .opacity : .opacity.combined(with: .scale(scale: 0.98, anchor: .top)))
        } else {
            compactPillView
                .transition(.opacity)
        }
    }

    // MARK: - Compact Pill

    private var compactPillView: some View {
        HStack(spacing: 8) {
            pulseIndicator(size: 8)

            fleetCompactChip

            dividerDot

            llmCompactChip

            dividerDot

            ramCompactChip
        }
        .padding(.horizontal, 12)
        .frame(height: layoutSpec.compactContentSize.height)
        .contentShape(Rectangle())
        .onTapGesture {
            store.toggleExpandedByClick()
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel(compactAccessibilityLabel)
        .accessibilityHint("Hover or click to expand NodeHQ telemetry")
    }

    private var fleetCompactChip: some View {
        HStack(spacing: 5) {
            switch store.snapshot.nodehq.state {
            case .connected:
                if let summary = store.snapshot.nodehq.fleet?.summary {
                    Text("\(summary.online)/\(summary.total)")
                        .font(.system(size: 11.5, weight: .bold, design: .rounded).monospacedDigit())
                        .foregroundStyle(GlacierTheme.inkPrimary)
                    compactStatusDots(summary: summary)
                } else {
                    Text("NodeHQ")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkPrimary)
                }
            case .authRequired:
                Text("Auth")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(GlacierTheme.statusIdle)
            case .offline:
                Text("Offline")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(GlacierTheme.inkMuted)
            }
        }
    }

    private func compactStatusDots(summary: FleetSummary) -> some View {
        HStack(spacing: 2.5) {
            if summary.online > 0 {
                Circle().fill(GlacierTheme.statusOnline).frame(width: 5.5, height: 5.5)
            }
            if summary.idle > 0 {
                Circle().fill(GlacierTheme.statusIdle).frame(width: 5.5, height: 5.5)
            }
            if summary.offline + summary.notJoined > 0 {
                Circle().fill(GlacierTheme.statusOffline).frame(width: 5.5, height: 5.5)
            }
        }
    }

    private var llmCompactChip: some View {
        HStack(spacing: 4) {
            Image(systemName: effectiveLLM.reachable ? "sparkles" : "bolt.slash")
                .font(.system(size: 9.5, weight: .semibold))
                .foregroundStyle(effectiveLLM.reachable ? GlacierTheme.glacierBlue : GlacierTheme.inkMuted)

            Text(effectiveLLM.compactBadge)
                .font(.system(size: 11, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(effectiveLLM.reachable ? GlacierTheme.inkPrimary : GlacierTheme.inkMuted)
                .lineLimit(1)
        }
    }

    private var ramCompactChip: some View {
        HStack(spacing: 3.5) {
            Image(systemName: "memorychip")
                .font(.system(size: 9.5, weight: .medium))
                .foregroundStyle(ramTintColor)

            Text(store.snapshot.memory.compactRAMLabel)
                .font(.system(size: 11, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(GlacierTheme.inkPrimary)
                .lineLimit(1)
        }
    }

    private var dividerDot: some View {
        Circle()
            .fill(GlacierTheme.glacierBlue.opacity(0.28))
            .frame(width: 3, height: 3)
    }

    // MARK: - Expanded Glass Panel

    private var expandedView: some View {
        VStack(alignment: .leading, spacing: 10) {
            headerBar

            fleetSection

            llmSection

            memorySection

            Spacer(minLength: 0)

            footerActions
        }
        .padding(.horizontal, 14)
        .padding(.top, 10)
        .padding(.bottom, 12)
    }

    private var headerBar: some View {
        HStack(spacing: 8) {
            pulseIndicator(size: 9)

            Text("NodeHQ")
                .font(.system(size: 13.5, weight: .bold, design: .rounded))
                .foregroundStyle(GlacierTheme.inkPrimary)

            statusBadgePill

            Spacer()

            if let version = store.snapshot.nodehq.meta?.version {
                Text("v\(version)")
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundStyle(GlacierTheme.inkMuted)
            }

            Button {
                store.togglePin()
            } label: {
                Image(systemName: store.isPinned ? "pin.fill" : "pin")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(store.isPinned ? GlacierTheme.glacierBlue : GlacierTheme.inkSecondary)
                    .frame(width: 22, height: 22)
                    .background(Circle().fill(Color.white.opacity(0.65)))
            }
            .buttonStyle(.plain)
            .help(store.isPinned ? "Unpin panel" : "Pin panel open")

            Button {
                store.collapse()
            } label: {
                Image(systemName: "chevron.up")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(GlacierTheme.inkSecondary)
                    .frame(width: 22, height: 22)
                    .background(Circle().fill(Color.white.opacity(0.65)))
            }
            .buttonStyle(.plain)
            .help("Collapse to pill")
        }
    }

    private var statusBadgePill: some View {
        let (label, color): (String, Color) = {
            switch store.snapshot.nodehq.state {
            case .connected:
                if store.snapshot.nodehq.meta?.demoMode == true {
                    return ("Demo", GlacierTheme.glacierBlue)
                }
                return ("Live", GlacierTheme.statusOnline)
            case .authRequired:
                return ("Auth needed", GlacierTheme.statusIdle)
            case .offline:
                return ("Offline", GlacierTheme.statusOffline)
            }
        }()

        return Text(label)
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 7)
            .padding(.vertical, 2.5)
            .background(Capsule().fill(color.opacity(0.14)))
    }

    // MARK: - Fleet Pulse Section

    private var fleetSection: some View {
        GlacierSectionCard {
            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Label("Fleet Pulse", systemImage: "network")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkPrimary)

                    Spacer()

                    if let summary = store.snapshot.nodehq.fleet?.summary {
                        HStack(spacing: 6) {
                            miniCountPill("\(summary.online) on", color: GlacierTheme.statusOnline)
                            if summary.idle > 0 {
                                miniCountPill("\(summary.idle) idle", color: GlacierTheme.statusIdle)
                            }
                            if summary.offline + summary.notJoined > 0 {
                                miniCountPill("\(summary.offline + summary.notJoined) off", color: GlacierTheme.statusOffline)
                            }
                        }
                    }
                }

                switch store.snapshot.nodehq.state {
                case .authRequired:
                    HStack(spacing: 8) {
                        Image(systemName: "key.horizontal.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(GlacierTheme.statusIdle)
                        VStack(alignment: .leading, spacing: 1) {
                            Text("Authentication required for /api/fleet")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(GlacierTheme.inkPrimary)
                            Text("Export NODEHQ_API_TOKEN before launching to enable fleet telemetry.")
                                .font(.system(size: 10))
                                .foregroundStyle(GlacierTheme.inkSecondary)
                        }
                    }
                    .padding(.vertical, 4)

                case .offline:
                    HStack(spacing: 8) {
                        Image(systemName: "wifi.slash")
                            .font(.system(size: 12))
                            .foregroundStyle(GlacierTheme.inkMuted)
                        VStack(alignment: .leading, spacing: 1) {
                            Text("NodeHQ server unreachable")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(GlacierTheme.inkPrimary)
                            Text(store.config.nodehqURL.absoluteString)
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundStyle(GlacierTheme.inkMuted)
                        }
                    }
                    .padding(.vertical, 4)

                case .connected:
                    if let fleet = store.snapshot.nodehq.fleet, !fleet.devices.isEmpty {
                        // Indicators hidden so an overlay scroller never covers the trailing status labels.
                        ScrollView(.vertical, showsIndicators: false) {
                            VStack(spacing: 0) {
                                ForEach(Array(fleet.devices.enumerated()), id: \.element.id) { index, device in
                                    deviceRow(device)
                                    if index < fleet.devices.count - 1 {
                                        Divider()
                                            .padding(.leading, 18)
                                            .opacity(0.45)
                                    }
                                }
                            }
                        }
                        .frame(maxHeight: 116)
                    } else {
                        Text(store.snapshot.nodehq.fleet?.notice?.nilIfEmpty ?? "No peers reported yet.")
                            .font(.system(size: 11))
                            .foregroundStyle(GlacierTheme.inkSecondary)
                            .padding(.vertical, 4)
                    }
                }
            }
        }
    }

    private func deviceRow(_ device: FleetDevice) -> some View {
        HStack(spacing: 8) {
            Circle()
                .fill(statusColor(for: device.statusKind))
                .frame(width: 7, height: 7)

            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 4) {
                    Text(device.name)
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkPrimary)
                        .lineLimit(1)
                        .truncationMode(.tail)

                    if device.isSelf == true {
                        Text("This Mac")
                            .font(.system(size: 9, weight: .semibold))
                            .foregroundStyle(GlacierTheme.glacierBlue)
                            .padding(.horizontal, 4.5)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(GlacierTheme.glacierBlue.opacity(0.12)))
                    }
                }

                let subtitle = [device.role, device.os].filter { !$0.isEmpty }.joined(separator: " · ")
                if !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 10))
                        .foregroundStyle(GlacierTheme.inkMuted)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
            .layoutPriority(0)

            Spacer(minLength: 6)

            // Status labels (e.g. "DERP den") keep their full width; the device name truncates first.
            Text(device.statusLabel)
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(statusColor(for: device.statusKind))
                .lineLimit(1)
                .fixedSize(horizontal: true, vertical: false)
                .layoutPriority(1)
        }
        .padding(.vertical, 4.5)
    }

    // MARK: - Local LLM Runtime Section

    private var llmSection: some View {
        GlacierSectionCard {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label("Local LLM Runtime", systemImage: "cpu")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkPrimary)

                    Spacer()

                    let badgeColor: Color = effectiveLLM.reachable
                        ? (effectiveLLM.isProcessing ? GlacierTheme.glacierBlue : GlacierTheme.statusOnline)
                        : GlacierTheme.statusOffline

                    miniCountPill(effectiveLLM.statusLabel, color: badgeColor)
                }

                if effectiveLLM.reachable {
                    HStack(alignment: .firstTextBaseline) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(effectiveLLM.modelName)
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(GlacierTheme.inkPrimary)
                                .lineLimit(1)
                                .truncationMode(.middle)

                            if let detail = llmDetailSubtitle {
                                Text(detail)
                                    .font(.system(size: 10))
                                    .foregroundStyle(GlacierTheme.inkMuted)
                                    .lineLimit(1)
                            }
                        }

                        Spacer(minLength: 8)

                        if let tps = effectiveLLM.genTps {
                            HStack(alignment: .firstTextBaseline, spacing: 2) {
                                Text(String(format: "%.1f", tps))
                                    .font(.system(size: 16, weight: .bold, design: .rounded).monospacedDigit())
                                    .foregroundStyle(GlacierTheme.glacierBlue)
                                Text("tok/s")
                                    .font(.system(size: 10, weight: .medium))
                                    .foregroundStyle(GlacierTheme.inkSecondary)
                            }
                        }
                    }

                    if effectiveLLM.promptTps != nil || effectiveLLM.ttftMs != nil || effectiveLLM.kvCacheUsageRatio != nil {
                        HStack(spacing: 12) {
                            if let promptTps = effectiveLLM.promptTps {
                                metricMicroStat(label: "Prompt", value: String(format: "%.1f t/s", promptTps))
                            }
                            if let ttft = effectiveLLM.ttftMs {
                                metricMicroStat(label: "TTFT", value: String(format: "%.0f ms", ttft))
                            }
                            if let kv = effectiveLLM.kvCacheUsageRatio {
                                metricMicroStat(label: "KV Cache", value: String(format: "%.0f%%", kv * 100))
                            }
                            Spacer()
                        }
                        .padding(.top, 2)
                    }
                } else {
                    HStack(spacing: 6) {
                        Text("No local inference server detected at")
                            .font(.system(size: 10.5))
                            .foregroundStyle(GlacierTheme.inkSecondary)
                        Text(store.config.llmURL.host ?? "127.0.0.1")
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(GlacierTheme.inkMuted)
                    }
                }
            }
        }
    }

    private var llmDetailSubtitle: String? {
        let parts = [effectiveLLM.accelerator, effectiveLLM.quant].compactMap { $0?.nilIfEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    // MARK: - Unified Memory Section

    private var memorySection: some View {
        GlacierSectionCard {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label("Unified Memory", systemImage: "memorychip")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkPrimary)

                    Spacer()

                    Text(store.snapshot.memory.detailedRAMLabel)
                        .font(.system(size: 11, weight: .semibold, design: .rounded).monospacedDigit())
                        .foregroundStyle(GlacierTheme.inkPrimary)
                }

                GeometryReader { proxy in
                    let fraction = min(1.0, max(0.0, store.snapshot.memory.usedPercent / 100.0))
                    ZStack(alignment: .leading) {
                        Capsule()
                            .fill(GlacierTheme.glacierBlue.opacity(0.12))
                        Capsule()
                            .fill(
                                LinearGradient(
                                    colors: [ramTintColor, GlacierTheme.glacierSky],
                                    startPoint: .leading,
                                    endPoint: .trailing
                                )
                            )
                            .frame(width: max(6, proxy.size.width * fraction))
                    }
                }
                .frame(height: 6)

                HStack {
                    Text("Swap")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(GlacierTheme.inkSecondary)

                    Spacer()

                    Text(store.snapshot.memory.formattedSwapLabel)
                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(
                            store.snapshot.memory.swapDeltaGB > 0.25
                                ? GlacierTheme.statusIdle
                                : GlacierTheme.inkSecondary
                        )
                }
            }
        }
    }

    // MARK: - Footer Actions

    private var footerActions: some View {
        HStack(spacing: 6) {
            Button {
                store.openNodeHQ()
            } label: {
                Label("Open NodeHQ", systemImage: "arrow.up.right.square")
            }
            .buttonStyle(GlacierPillButtonStyle(prominent: true))

            Button {
                Task { await store.refreshNow() }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .rotationEffect(.degrees(store.isRefreshing && !reduceMotion ? 360 : 0))
                    .animation(
                        store.isRefreshing && !reduceMotion
                            ? .linear(duration: 0.7).repeatForever(autoreverses: false)
                            : .default,
                        value: store.isRefreshing
                    )
            }
            .buttonStyle(GlacierPillButtonStyle(prominent: false))
            .help("Refresh telemetry")

            Button {
                store.isSettingsPresented.toggle()
            } label: {
                Image(systemName: "gearshape")
            }
            .buttonStyle(GlacierPillButtonStyle(prominent: false))
            .help("Settings")
            .popover(isPresented: $store.isSettingsPresented, arrowEdge: .bottom) {
                SettingsPopoverView(store: store)
            }

            Spacer()

            Button {
                store.quitApp()
            } label: {
                Text("Quit")
            }
            .buttonStyle(GlacierPillButtonStyle(prominent: false))
            .help("Quit nodehq-notch")
        }
    }

    // MARK: - Shared Micro Components

    private func pulseIndicator(size: CGFloat) -> some View {
        let color: Color = {
            switch store.snapshot.nodehq.state {
            case .connected:
                return GlacierTheme.glacierBlue
            case .authRequired:
                return GlacierTheme.statusIdle
            case .offline:
                return GlacierTheme.statusOffline
            }
        }()

        return ZStack {
            if !reduceMotion && store.snapshot.nodehq.state == .connected {
                Circle()
                    .fill(GlacierTheme.glacierSky.opacity(store.pulseActive ? 0.16 : 0.42))
                    .frame(width: size * (store.pulseActive ? 1.9 : 1.25), height: size * (store.pulseActive ? 1.9 : 1.25))
            }
            Circle()
                .fill(color)
                .frame(width: size, height: size)
        }
        .frame(width: size + 6, height: size + 6)
    }

    private func miniCountPill(_ text: String, color: Color) -> some View {
        Text(text)
            .font(.system(size: 9.5, weight: .semibold, design: .rounded))
            .foregroundStyle(color)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Capsule().fill(color.opacity(0.13)))
    }

    private func metricMicroStat(label: String, value: String) -> some View {
        HStack(spacing: 3) {
            Text(label)
                .font(.system(size: 10))
                .foregroundStyle(GlacierTheme.inkMuted)
            Text(value)
                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                .foregroundStyle(GlacierTheme.inkPrimary)
        }
    }

    private var ramTintColor: Color {
        let pct = store.snapshot.memory.usedPercent
        if pct >= 88 { return GlacierTheme.statusAlert }
        if pct >= 75 { return GlacierTheme.statusIdle }
        return GlacierTheme.glacierBlue
    }

    private func statusColor(for kind: DeviceStatusKind) -> Color {
        switch kind {
        case .online: return GlacierTheme.statusOnline
        case .idle: return GlacierTheme.statusIdle
        case .offline, .notJoined, .unknown: return GlacierTheme.statusOffline
        }
    }

    private var compactAccessibilityLabel: String {
        let fleetText: String
        switch store.snapshot.nodehq.state {
        case .connected:
            if let s = store.snapshot.nodehq.fleet?.summary {
                fleetText = "\(s.online) of \(s.total) nodes online"
            } else {
                fleetText = "NodeHQ connected"
            }
        case .authRequired:
            fleetText = "NodeHQ authentication required"
        case .offline:
            fleetText = "NodeHQ offline"
        }
        return "NodeHQ HUD. \(fleetText). LLM \(effectiveLLM.compactBadge). RAM \(store.snapshot.memory.compactRAMLabel)."
    }
}

private extension String {
    var nilIfEmpty: String? {
        isEmpty ? nil : self
    }
}
