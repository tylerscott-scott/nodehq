import Foundation

public struct PrometheusMetrics: Sendable, Equatable {
    public let values: [String: Double]

    public init(values: [String: Double]) {
        self.values = values
    }

    public func firstValue(for keys: [String]) -> Double? {
        for key in keys {
            if let value = values[key], value.isFinite {
                return value
            }
        }
        return nil
    }

    public var predictedTokensPerSecond: Double? {
        if let gauge = firstValue(for: [
            "llamacpp:predicted_tokens_seconds",
            "llamacpp_predicted_tokens_seconds"
        ]) {
            return roundedTenth(gauge)
        }
        return counterRate(
            tokensKeys: ["llamacpp:predicted_tokens_total", "llamacpp_predicted_tokens_total"],
            secondsKeys: ["llamacpp:predicted_tokens_seconds_total", "llamacpp_predicted_tokens_seconds_total"]
        )
    }

    public var promptTokensPerSecond: Double? {
        if let gauge = firstValue(for: [
            "llamacpp:prompt_tokens_seconds",
            "llamacpp_prompt_tokens_seconds"
        ]) {
            return roundedTenth(gauge)
        }
        return counterRate(
            tokensKeys: ["llamacpp:prompt_tokens_total", "llamacpp_prompt_tokens_total"],
            secondsKeys: ["llamacpp:prompt_tokens_seconds_total", "llamacpp_prompt_tokens_seconds_total"]
        )
    }

    public var kvCacheUsageRatio: Double? {
        guard let ratio = firstValue(for: [
            "llamacpp:kv_cache_usage_ratio",
            "llamacpp_kv_cache_usage_ratio"
        ]) else {
            return nil
        }
        return min(1.0, max(0.0, ratio))
    }

    public var requestsProcessing: Int? {
        guard let raw = firstValue(for: [
            "llamacpp:requests_processing",
            "llamacpp_requests_processing"
        ]) else {
            return nil
        }
        return max(0, Int(raw.rounded()))
    }

    private func counterRate(tokensKeys: [String], secondsKeys: [String]) -> Double? {
        guard let tokens = firstValue(for: tokensKeys),
              let seconds = firstValue(for: secondsKeys),
              tokens >= 0,
              seconds > 0 else {
            return nil
        }
        return roundedTenth(tokens / seconds)
    }

    private func roundedTenth(_ value: Double) -> Double {
        (value * 10.0).rounded() / 10.0
    }
}

public enum PrometheusParser {
    /// Parses Prometheus text exposition format into metric name -> finite Double.
    /// Safely handles comments, quoted label values containing spaces/braces, trailing timestamps, and rejects NaN/Inf.
    public static func parse(_ text: String) -> PrometheusMetrics {
        var result: [String: Double] = [:]

        for rawLine in text.split(whereSeparator: \.isNewline) {
            let line = rawLine.trimmingCharacters(in: .whitespaces)
            if line.isEmpty || line.hasPrefix("#") {
                continue
            }

            guard let (name, value) = parseLine(line) else {
                continue
            }
            result[name] = value
        }

        return PrometheusMetrics(values: result)
    }

    private static func parseLine(_ line: String) -> (String, Double)? {
        var index = line.startIndex

        // Parse metric name: [a-zA-Z_:][a-zA-Z0-9_:]*
        guard index < line.endIndex, isMetricNameStart(line[index]) else {
            return nil
        }
        let nameStart = index
        index = line.index(after: index)
        while index < line.endIndex, isMetricNameContinue(line[index]) {
            index = line.index(after: index)
        }
        let metricName = String(line[nameStart..<index])

        // Optional labels block {...} supporting quoted values and escaped characters.
        if index < line.endIndex, line[index] == "{" {
            index = line.index(after: index)
            var inQuotes = false
            var escaped = false
            var closed = false

            while index < line.endIndex {
                let ch = line[index]
                if inQuotes {
                    if escaped {
                        escaped = false
                    } else if ch == "\\" {
                        escaped = true
                    } else if ch == "\"" {
                        inQuotes = false
                    }
                } else {
                    if ch == "\"" {
                        inQuotes = true
                    } else if ch == "}" {
                        closed = true
                        index = line.index(after: index)
                        break
                    }
                }
                index = line.index(after: index)
            }

            guard closed else { return nil }
        }

        // Must have whitespace between metric/labels and value.
        guard index < line.endIndex, line[index].isWhitespace else {
            return nil
        }
        while index < line.endIndex, line[index].isWhitespace {
            index = line.index(after: index)
        }
        guard index < line.endIndex else { return nil }

        // Read value token up to next whitespace (ignoring optional trailing timestamp).
        let valueStart = index
        while index < line.endIndex, !line[index].isWhitespace {
            index = line.index(after: index)
        }
        let valueToken = String(line[valueStart..<index])
        guard let numeric = Double(valueToken), numeric.isFinite else {
            return nil
        }
        return (metricName, numeric)
    }

    private static func isMetricNameStart(_ ch: Character) -> Bool {
        guard let scalar = ch.unicodeScalars.first, ch.unicodeScalars.count == 1 else { return false }
        let v = scalar.value
        return (v >= 65 && v <= 90) || (v >= 97 && v <= 122) || v == 95 || v == 58
    }

    private static func isMetricNameContinue(_ ch: Character) -> Bool {
        if isMetricNameStart(ch) { return true }
        guard let scalar = ch.unicodeScalars.first, ch.unicodeScalars.count == 1 else { return false }
        let v = scalar.value
        return v >= 48 && v <= 57
    }
}
