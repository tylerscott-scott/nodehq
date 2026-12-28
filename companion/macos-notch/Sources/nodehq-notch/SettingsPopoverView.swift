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
                    in: NotchConfig.minPollInterval...30.0,
                    step: 1.0
                )
                .tint(GlacierTheme.glacierBlue)
            }

            HStack(spacing: 6) {
                Image(systemName: store.config.apiToken != nil ? "lock.shield.fill" : "lock.open")
                    .font(.system(size: 10))
                    .foregroundStyle(store.config.apiToken != nil ? GlacierTheme.statusOnline : GlacierTheme.inkMuted)
                Text(
                    store.config.apiToken != nil
                        ? "NODEHQ_API_TOKEN active (memory only)"
                        : "Optional auth: set NODEHQ_API_TOKEN env var"
                )
                .font(.system(size: 10))
                .foregroundStyle(GlacierTheme.inkMuted)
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

    private func envBadge(_ name: String) -> some View {
        Text("env: \(name)")
            .font(.system(size: 9, weight: .semibold, design: .monospaced))
            .foregroundStyle(GlacierTheme.glacierBlue)
            .padding(.horizontal, 5)
            .padding(.vertical, 2)
            .background(Capsule().fill(GlacierTheme.glacierBlue.opacity(0.12)))
    }
}
