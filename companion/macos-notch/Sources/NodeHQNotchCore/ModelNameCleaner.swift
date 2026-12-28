import Foundation

public enum ModelNameCleaner {
    public typealias ManifestResolver = @Sendable (String) -> String?

    /// Cleans a raw model path, alias, or `sha256-...` blob name into a friendly display label.
    /// Guarantees that raw 64-character sha256 digests are never surfaced in the UI.
    public static func clean(
        modelPath: String?,
        modelAlias: String? = nil,
        draftModel: String? = nil,
        hasSpeculative: Bool = false,
        envAlias: String? = nil,
        manifestResolver: ManifestResolver? = defaultOllamaManifestResolver
    ) -> String {
        let normalizedAlias = modelAlias?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let normalizedEnvAlias = envAlias?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let rawCandidate = normalizedAlias ?? modelPath?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        let baseName = extractLastPathComponent(rawCandidate)
        let hasDraft = hasSpeculative || (draftModel?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false)

        if baseName.isEmpty {
            let fallback = normalizedEnvAlias ?? "Local model"
            return appendDraftIfNeeded(fallback, hasDraft: hasDraft)
        }

        if let digest = extractSHA256Digest(from: baseName) {
            let resolved: String
            if let env = normalizedEnvAlias, !isSHA256BlobName(env) {
                resolved = cleanFilename(env)
            } else if let alias = normalizedAlias, !isSHA256BlobName(alias) {
                resolved = cleanFilename(alias)
            } else if let manifest = manifestResolver?(digest)?.trimmingCharacters(in: .whitespacesAndNewlines),
                      !manifest.isEmpty,
                      !isSHA256BlobName(manifest) {
                resolved = manifest
            } else {
                resolved = "Local model"
            }
            return appendDraftIfNeeded(resolved, hasDraft: hasDraft)
        }

        // Also guard against paths where modelAlias was non-nil but modelPath wasn't, or embedded sha256 tokens.
        let cleaned = cleanFilename(baseName)
        if cleaned.isEmpty || isRawHexDigest(cleaned) {
            let fallback = normalizedEnvAlias ?? "Local model"
            return appendDraftIfNeeded(fallback, hasDraft: hasDraft)
        }
        return appendDraftIfNeeded(cleaned, hasDraft: hasDraft)
    }

    public static func isSHA256BlobName(_ value: String) -> Bool {
        extractSHA256Digest(from: extractLastPathComponent(value)) != nil
    }

    public static func extractSHA256Digest(from name: String) -> String? {
        let lower = name.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let remainder: String
        if lower.hasPrefix("sha256-") {
            remainder = String(lower.dropFirst("sha256-".count))
        } else if lower.hasPrefix("sha256:") {
            remainder = String(lower.dropFirst("sha256:".count))
        } else {
            return nil
        }

        // Strip optional extension like .gguf or .bin
        let stem = remainder.split(separator: ".", maxSplits: 1).first.map(String.init) ?? remainder
        guard stem.count >= 16, stem.allSatisfy({ $0.isHexDigit }) else {
            return nil
        }
        return stem
    }

    public static let defaultOllamaManifestResolver: ManifestResolver = { digest in
        resolveOllamaManifest(forDigest: digest, homeDirectory: FileManager.default.homeDirectoryForCurrentUser)
    }

    public static func resolveOllamaManifest(forDigest digest: String, homeDirectory: URL) -> String? {
        let manifestsRoot = homeDirectory
            .appendingPathComponent(".ollama", isDirectory: true)
            .appendingPathComponent("models", isDirectory: true)
            .appendingPathComponent("manifests", isDirectory: true)

        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: manifestsRoot.path, isDirectory: &isDir), isDir.boolValue else {
            return nil
        }

        guard let enumerator = FileManager.default.enumerator(
            at: manifestsRoot,
            includingPropertiesForKeys: [.isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) else {
            return nil
        }

        let targetDigest = digest.lowercased()
        for case let fileURL as URL in enumerator {
            guard let values = try? fileURL.resourceValues(forKeys: [.isRegularFileKey]),
                  values.isRegularFile == true,
                  let data = try? Data(contentsOf: fileURL),
                  let manifest = try? JSONDecoder().decode(OllamaManifestFile.self, from: data) else {
                continue
            }
            for layer in manifest.layers ?? [] {
                let layerDigest = (layer.digest ?? "").replacingOccurrences(of: "sha256:", with: "").lowercased()
                let mediaType = layer.mediaType ?? ""
                if layerDigest == targetDigest && mediaType.hasSuffix("model") {
                    let components = fileURL.pathComponents
                    if components.count >= 2 {
                        let model = components[components.count - 2]
                        let tag = components[components.count - 1]
                        return tag == "latest" ? model : "\(model):\(tag)"
                    }
                }
            }
        }
        return nil
    }

    // MARK: - Helpers

    private static func extractLastPathComponent(_ raw: String) -> String {
        let normalized = raw.replacingOccurrences(of: "\\", with: "/")
        let trimmed = normalized.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "" }
        let parts = trimmed.split(separator: "/").filter { !$0.isEmpty }
        return parts.last.map(String.init) ?? trimmed
    }

    private static func cleanFilename(_ name: String) -> String {
        var result = name.trimmingCharacters(in: .whitespacesAndNewlines)
        for ext in [".gguf", ".bin", ".safetensors"] {
            if result.lowercased().hasSuffix(ext) {
                result = String(result.dropLast(ext.count))
                break
            }
        }
        return result.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func isRawHexDigest(_ value: String) -> Bool {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.count >= 40 && trimmed.allSatisfy { $0.isHexDigit }
    }

    private static func appendDraftIfNeeded(_ name: String, hasDraft: Bool) -> String {
        guard hasDraft else { return name }
        if name.lowercased().contains("draft") {
            return name
        }
        return "\(name) + draft"
    }
}

private struct OllamaManifestFile: Decodable {
    struct Layer: Decodable {
        let mediaType: String?
        let digest: String?
    }
    let layers: [Layer]?
}
