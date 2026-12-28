import NodeHQNotchCore
import SwiftUI

struct SettingsPopoverView: View {
    @Bindable var store: TelemetryStore

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Label("Notch HUD Settings", systemImage: "slider.horizontal.3")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(GlacierTheme.inkPrimary)
                Spacer()
                Text("v\(NodeHQNotchVersion.current)")
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundStyle(GlacierTheme.inkMuted)
            }

            Divider()

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("NodeHQ URL")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkSecondary)
                    Spacer()
                    if store.config.nodehqURLFromEnv {
                        envBadge("NODEHQ_URL")
                    }
                }
                TextField("http://127.0.0.1:8840", text: $store.draftNodeHQURL)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12, design: .monospaced))
                    .disabled(store.config.nodehqURLFromEnv)
                    .help(store.config.nodehqURLFromEnv ? "Set by NODEHQ_URL. Unset it to edit here." : "NodeHQ base URL")
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Local LLM URL")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkSecondary)
                    Spacer()
                    if store.config.llmURLFromEnv {
                        envBadge("NODEHQ_LLM_URL")
                    }
                }
                TextField("http://127.0.0.1:11435", text: $store.draftLLMURL)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12, design: .monospaced))
                    .disabled(store.config.llmURLFromEnv)
                    .help(store.config.llmURLFromEnv ? "Set by NODEHQ_LLM_URL. Unset it to edit here." : "Local LLM runtime URL")
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Poll Interval")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(GlacierTheme.inkSecondary)
                    Spacer()
                    if store.config.pollIntervalFromEnv {
                        envBadge("NODEHQ_POLL_INTERVAL")
                    }
                    Text("\(Int(store.draftPollInterval.rounded()))s")
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                        .foregroundStyle(GlacierTheme.glacierBlue)
                }
                Slider(
                    value: $store.draftPollInterval,
                    in: NotchConfig.minPollInterval...NotchConfig.maxPollInterval,
                    step: 1.0
                )
                .tint(GlacierTheme.glacierBlue)
                .disabled(store.config.pollIntervalFromEnv)
            }

            HStack(alignment: .top, spacing: 6) {
                Image(systemName: tokenIcon)
                    .font(.system(size: 10))
                    .foregroundStyle(tokenColor)
                Text(tokenMessage)
                    .font(.system(size: 10))
                    .foregroundStyle(store.tokenWithheldForOrigin || store.tokenOverCleartextRemote
                        ? GlacierTheme.statusIdle
                        : GlacierTheme.inkMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if store.tokenOverCleartextRemote {
                Text("Warning: NODEHQ_API_TOKEN is sent unencrypted over plain HTTP. Use https:// (for example the Tailscale Serve URL) or localhost.")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(GlacierTheme.statusAlert)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if store.config.nodehqURLFromEnv || store.config.llmURLFromEnv || store.config.pollIntervalFromEnv {
                Text("Fields marked env are set by environment variables and always take precedence over Settings.")
                    .font(.system(size: 10))
                    .foregroundStyle(GlacierTheme.inkMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let validationError = store.settingsValidationError {
                Text(validationError)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(GlacierTheme.statusAlert)
            }

            HStack {
                Button("Reset") {
                    store.resetSettings()
                    store.syncSettingsDraftFromConfig()
                }
                .buttonStyle(GlacierPillButtonStyle(prominent: false))

                Spacer()

                Button("Cancel") {
                    store.settingsValidationError = nil
                    store.isSettingsPresented = false
                }
                .buttonStyle(GlacierPillButtonStyle(prominent: false))

                Button("Save") {
                    if let error = store.applySettings(
                        nodehqURLString: store.draftNodeHQURL,
                        llmURLString: store.draftLLMURL,
                        pollInterval: store.draftPollInterval
                    ) {
                        store.settingsValidationError = error
                    } else {
                        store.settingsValidationError = nil
                        store.isSettingsPresented = false
                    }
                }
                .buttonStyle(GlacierPillButtonStyle(prominent: true))
            }
        }
        .padding(14)
        .frame(width: 310)
        .background(GlacierTheme.opaqueShellBackground)
        .environment(\.colorScheme, .light)
        .onAppear {
            store.syncSettingsDraftFromConfig()
        }
    }

    private var tokenIcon: String {
        if store.tokenWithheldForOrigin { return "lock.slash" }
        return store.config.apiToken != nil ? "lock.shield.fill" : "lock.open"
    }

    private var tokenColor: Color {
        if store.tokenWithheldForOrigin { return GlacierTheme.statusIdle }
        return store.config.apiToken != nil ? GlacierTheme.statusOnline : GlacierTheme.inkMuted
    }

    private var tokenMessage: String {
        if store.tokenWithheldForOrigin {
            return "Token not sent: URL differs from launch URL. The NODEHQ_API_TOKEN is only sent to the NodeHQ origin used at launch."
        }
        return store.config.apiToken != nil
            ? "NODEHQ_API_TOKEN active (memory only, bound to launch URL)"
            : "Optional auth: set NODEHQ_API_TOKEN env var"
    }

    private func envBadge(_ name: String) -> some View {
        Text("env: \(name)")
            .font(.system(size: 9, weight: .semibold, design: .monospaced))
            .foregroundStyle(GlacierTheme.glacierBlue)
            .padding(.horizontal, 5)
            .padding(.vertical, 2)
            .background(Capsule().fill(GlacierTheme.glacierBlue.opacity(0.12)))
    }
}
