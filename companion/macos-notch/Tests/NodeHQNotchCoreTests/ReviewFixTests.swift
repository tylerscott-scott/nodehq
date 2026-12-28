import Foundation
import Testing
@testable import NodeHQNotchCore

@Suite("Review fixes: token origin, URLs, transport, geometry")
struct ReviewFixTests {
    private final class RecordingHTTPClient: HTTPClientProtocol, @unchecked Sendable {
        private let lock = NSLock()
        private var recorded: [(URL, [String: String])] = []

        var requests: [(URL, [String: String])] {
            lock.withLock { recorded }
        }

        func get(url: URL, headers: [String: String], timeout: TimeInterval) async throws -> HTTPResponseData {
            lock.withLock { recorded.append((url, headers)) }
            throw URLError(.cannotConnectToHost)
        }
    }

    // MARK: P1-2 token origin binding

    @Test("NODEHQ_API_TOKEN is not sent after Settings moves NodeHQ to a different origin")
    func tokenNotSentToChangedOrigin() async throws {
        let launchURL = try #require(NotchConfig.parseHTTPURL("https://mac-studio.tailnet.ts.net"))
        let launch = NotchConfig(nodehqURL: launchURL, apiToken: "placeholder-token-abc")

        // Same origin, different path: token stays.
        let sameOrigin = try #require(NotchConfig.parseHTTPURL("https://mac-studio.tailnet.ts.net:443/nodehq"))
        let kept = TokenBinding.token(launch.apiToken, boundTo: launch.nodehqURL, for: sameOrigin)
        #expect(kept == "placeholder-token-abc")

        // Different host, scheme, or port: token dropped.
        for changed in ["https://other-host.tailnet.ts.net", "http://mac-studio.tailnet.ts.net", "https://mac-studio.tailnet.ts.net:8840", "http://127.0.0.1:8840"] {
            let url = try #require(NotchConfig.parseHTTPURL(changed))
            let bound = TokenBinding.token(launch.apiToken, boundTo: launch.nodehqURL, for: url)
            #expect(bound == nil, "token should be dropped for \(changed)")
            #expect(TokenBinding.isWithheld(launchToken: launch.apiToken, boundTo: launch.nodehqURL, current: url))

            let mock = RecordingHTTPClient()
            let config = NotchConfig(nodehqURL: url, apiToken: bound)
            _ = await NodeHQClient(http: mock).fetchSnapshot(config: config)
            #expect(!mock.requests.isEmpty)
            for (_, headers) in mock.requests {
                #expect(headers["Authorization"] == nil)
            }
        }

        // Returning to the launch origin restores the token.
        let restored = TokenBinding.token(launch.apiToken, boundTo: launch.nodehqURL, for: launchURL)
        let mock = RecordingHTTPClient()
        _ = await NodeHQClient(http: mock).fetchSnapshot(config: NotchConfig(nodehqURL: launchURL, apiToken: restored))
        let authed = mock.requests.filter { $0.1["Authorization"] == "Bearer placeholder-token-abc" }
        #expect(authed.count == 3)
    }

    @Test("Cleartext warning applies only to token + non-local plain HTTP")
    func cleartextWarning() throws {
        let remoteHTTP = try #require(NotchConfig.parseHTTPURL("http://100.64.10.10:8840"))
        let localHTTP = try #require(NotchConfig.parseHTTPURL("http://127.0.0.1:8840"))
        let localhostHTTP = try #require(NotchConfig.parseHTTPURL("http://localhost:8840"))
        let remoteHTTPS = try #require(NotchConfig.parseHTTPURL("https://mac-studio.tailnet.ts.net"))
        #expect(TokenBinding.warnsCleartext(token: "t", url: remoteHTTP))
        #expect(!TokenBinding.warnsCleartext(token: "t", url: localHTTP))
        #expect(!TokenBinding.warnsCleartext(token: "t", url: localhostHTTP))
        #expect(!TokenBinding.warnsCleartext(token: "t", url: remoteHTTPS))
        #expect(!TokenBinding.warnsCleartext(token: nil, url: remoteHTTP))
    }

    // MARK: P2 URL building and userinfo

    @Test("Base URLs strip user:pass@, query, and fragment before saving or display")
    func stripsUserinfoQueryAndFragment() throws {
        let parsed = try #require(NotchConfig.parseHTTPURL("http://user:pass@127.0.0.1:8840/?x=1#frag"))
        #expect(parsed.absoluteString == "http://127.0.0.1:8840")
        #expect(!parsed.absoluteString.contains("user"))
        #expect(!parsed.absoluteString.contains("pass"))

        let suiteName = "nodehq.notch.tests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }
        NotchConfig(nodehqURL: parsed, llmURL: parsed).saveUserPreferences(to: defaults)
        let saved = try #require(defaults.string(forKey: NotchConfig.DefaultsKey.nodehqURL))
        #expect(!saved.contains("@"))
        #expect(!saved.contains("x=1"))

        let constructed = NotchConfig(nodehqURL: URL(string: "https://user:secret@example.invalid:8840/base/")!)
        #expect(constructed.nodehqURL.absoluteString == "https://example.invalid:8840/base")
    }

    @Test("Endpoint URLs are built with URLComponents and keep a base path prefix")
    func endpointURLBuilding() throws {
        let base = try #require(NotchConfig.parseHTTPURL("http://127.0.0.1:8840/?x=1"))
        let health = try #require(NotchConfig.endpointURL(baseURL: base, path: "/api/health"))
        #expect(health.absoluteString == "http://127.0.0.1:8840/api/health")

        let prefixed = try #require(NotchConfig.parseHTTPURL("https://example.invalid/nodehq/"))
        let fleet = try #require(NotchConfig.endpointURL(baseURL: prefixed, path: "api/fleet"))
        #expect(fleet.absoluteString == "https://example.invalid/nodehq/api/fleet")

        let creds = URL(string: "http://user:pass@127.0.0.1:8840")!
        let meta = try #require(NotchConfig.endpointURL(baseURL: creds, path: "/api/meta"))
        #expect(meta.absoluteString == "http://127.0.0.1:8840/api/meta")
    }

    // MARK: P2 env precedence

    @Test("Environment variables keep precedence over Settings saves")
    func envPrecedenceOverSettings() throws {
        let suiteName = "nodehq.notch.tests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let current = NotchConfig.load(
            environment: ["NODEHQ_URL": "http://127.0.0.1:9100", "NODEHQ_POLL_INTERVAL": "7"],
            userDefaults: defaults
        )
        #expect(current.nodehqURLFromEnv)
        #expect(!current.llmURLFromEnv)

        let resolved = SettingsResolver.resolve(
            current: current,
            requestedNodeHQ: URL(string: "http://127.0.0.1:9200")!,
            requestedLLM: URL(string: "http://127.0.0.1:12345")!,
            requestedPoll: 45
        )
        #expect(resolved.nodehqURL.absoluteString == "http://127.0.0.1:9100")
        #expect(resolved.llmURL.absoluteString == "http://127.0.0.1:12345")
        #expect(resolved.pollInterval == 7)

        let updated = NotchConfig(
            nodehqURL: resolved.nodehqURL,
            llmURL: resolved.llmURL,
            pollInterval: resolved.pollInterval,
            nodehqURLFromEnv: current.nodehqURLFromEnv,
            llmURLFromEnv: current.llmURLFromEnv,
            pollIntervalFromEnv: current.pollIntervalFromEnv
        )
        updated.saveUserPreferences(to: defaults)
        #expect(defaults.string(forKey: NotchConfig.DefaultsKey.nodehqURL) == nil)
        #expect(defaults.string(forKey: NotchConfig.DefaultsKey.llmURL) == "http://127.0.0.1:12345")
        #expect(defaults.object(forKey: NotchConfig.DefaultsKey.pollInterval) == nil)
    }

    // MARK: P2 stale refresh

    @Test("Refresh gate rejects results started before a settings change")
    func refreshGateDropsStaleResults() {
        var gate = RefreshGate()
        let started = gate.generation
        #expect(gate.isCurrent(started))
        gate.advance()
        #expect(!gate.isCurrent(started))
        #expect(gate.isCurrent(gate.generation))
    }

    // MARK: P2 redirects and body cap

    @Test("Cross-origin redirects are refused; same-origin redirects are allowed")
    func redirectPolicy() {
        let origin = URL(string: "https://mac-studio.tailnet.ts.net/api/fleet")!
        #expect(SameOriginRedirectDelegate.allowsRedirect(from: origin, to: URL(string: "https://mac-studio.tailnet.ts.net:443/login")))
        #expect(!SameOriginRedirectDelegate.allowsRedirect(from: origin, to: URL(string: "https://evil.example.invalid/api/fleet")))
        #expect(!SameOriginRedirectDelegate.allowsRedirect(from: origin, to: URL(string: "http://mac-studio.tailnet.ts.net/api/fleet")))
        #expect(!SameOriginRedirectDelegate.allowsRedirect(from: origin, to: URL(string: "https://mac-studio.tailnet.ts.net:8443/api/fleet")))
        #expect(!SameOriginRedirectDelegate.allowsRedirect(from: origin, to: nil))
    }

    @Test("Response bodies larger than the cap are rejected")
    func responseBodyCap() async throws {
        StubURLProtocol.handler = { request in
            let url = request.url!
            if url.path == "/small" {
                return (200, [:], Data(repeating: 0x61, count: 100))
            }
            return (200, [:], Data(repeating: 0x61, count: 5000))
        }
        defer { StubURLProtocol.handler = nil }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StubURLProtocol.self]
        let client = URLSessionHTTPClient(session: URLSession(configuration: config), maxResponseBytes: 1024)

        let small = try await client.get(url: URL(string: "https://stub.example.invalid/small")!, headers: [:], timeout: 2)
        #expect(small.data.count == 100)

        await #expect(throws: URLError.self) {
            _ = try await client.get(url: URL(string: "https://stub.example.invalid/big")!, headers: [:], timeout: 2)
        }
        #expect(URLSessionHTTPClient.defaultMaxResponseBytes == 2 * 1024 * 1024)
    }

    @Test("Live URLSession does not follow a cross-origin redirect")
    func liveCrossOriginRedirectBlocked() async throws {
        let target = try LocalHTTPServer.start(status: "200 OK", headers: [], body: "reached-other-origin")
        defer { target.stop() }
        let redirector = try LocalHTTPServer.start(
            status: "302 Found",
            headers: ["Location: http://127.0.0.1:\(target.port)/landed"],
            body: ""
        )
        defer { redirector.stop() }

        let client = URLSessionHTTPClient()
        let response = try await client.get(
            url: URL(string: "http://127.0.0.1:\(redirector.port)/api/fleet")!,
            headers: ["Authorization": "Bearer placeholder"],
            timeout: 3
        )
        #expect(response.statusCode == 302)
        #expect(String(decoding: response.data, as: UTF8.self) != "reached-other-origin")
        #expect(target.requestCount == 0)
    }

    // MARK: P2 geometry

    @Test("Preferred screen is the notched display, else the first display")
    func preferredScreenSelection() {
        #expect(NotchGeometry.preferredScreenIndex(notchFlags: [false, true, false]) == 1)
        #expect(NotchGeometry.preferredScreenIndex(notchFlags: [false, false]) == 0)
        #expect(NotchGeometry.preferredScreenIndex(notchFlags: [true]) == 0)
        #expect(NotchGeometry.preferredScreenIndex(notchFlags: []) == nil)
    }

    @Test("Drawn widths follow clamped geometry on wide-notch and narrow screens")
    func drawnWidthsFollowGeometry() {
        let wideNotch = ScreenMetrics(
            frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
            safeAreaTop: 38,
            auxiliaryTopLeft: CGRect(x: 0, y: 944, width: 600, height: 38),
            auxiliaryTopRight: CGRect(x: 912, y: 944, width: 600, height: 38)
        )
        #expect(wideNotch.hardwareNotchWidth == 312)
        #expect(NotchGeometry.compactContentWidth(for: wideNotch) == NotchGeometry.compactPillFrame(for: wideNotch).width)
        #expect(NotchGeometry.compactContentWidth(for: wideNotch) >= 312)

        let narrow = ScreenMetrics(frame: CGRect(x: 0, y: 0, width: 320, height: 600))
        #expect(NotchGeometry.expandedContentWidth(for: narrow) == NotchGeometry.expandedPanelFrame(for: narrow).width)
        #expect(NotchGeometry.expandedContentWidth(for: narrow) < NotchLayoutSpec.default.expandedContentSize.width)
        #expect(NotchGeometry.compactContentWidth(for: narrow) == NotchLayoutSpec.default.compactContentSize.width)
    }

    @Test("Transparent shadow margin does not count as part of the clickable shell")
    func shadowMarginPassesClicksThrough() {
        let spec = NotchLayoutSpec.default
        let window = CGSize(
            width: spec.compactContentSize.width + spec.horizontalShadowPadding * 2,
            height: spec.compactContentSize.height + spec.bottomShadowPadding
        )
        let shell = NotchGeometry.visibleShellRect(
            windowSize: window,
            visibleWidth: spec.compactContentSize.width,
            visibleHeight: spec.compactContentSize.height,
            spec: spec
        )
        #expect(shell.minX == spec.horizontalShadowPadding)
        #expect(shell.width == spec.compactContentSize.width)

        // Center of the pill is clickable.
        #expect(NotchGeometry.shellContains(CGPoint(x: window.width / 2, y: 10), shell: shell, bottomRadius: 18))
        // Left, right, and bottom shadow margins are not.
        #expect(!NotchGeometry.shellContains(CGPoint(x: 4, y: 10), shell: shell, bottomRadius: 18))
        #expect(!NotchGeometry.shellContains(CGPoint(x: window.width - 4, y: 10), shell: shell, bottomRadius: 18))
        #expect(!NotchGeometry.shellContains(CGPoint(x: window.width / 2, y: window.height - 4), shell: shell, bottomRadius: 18))
        // Rounded bottom corner: the extreme corner point is outside the curve.
        #expect(!NotchGeometry.shellContains(CGPoint(x: shell.minX + 0.5, y: shell.maxY - 0.5), shell: shell, bottomRadius: 18))
        // Top corners are square.
        #expect(NotchGeometry.shellContains(CGPoint(x: shell.minX + 0.5, y: 0.5), shell: shell, bottomRadius: 18))
    }
}

/// Minimal URLProtocol stub for body-size tests.
final class StubURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: (@Sendable (URLRequest) -> (Int, [String: String], Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler, let url = request.url else {
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        let (status, headers, body) = handler(request)
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

/// Tiny loopback HTTP/1.1 server for redirect tests.
final class LocalHTTPServer: @unchecked Sendable {
    let port: UInt16
    private let listenFD: Int32
    private let lock = NSLock()
    private var count = 0
    private var stopped = false

    var requestCount: Int { lock.withLock { count } }

    private init(port: UInt16, listenFD: Int32) {
        self.port = port
        self.listenFD = listenFD
    }

    static func start(status: String, headers: [String], body: String) throws -> LocalHTTPServer {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { throw URLError(.cannotOpenFile) }
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = 0
        addr.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))
        let bound = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bound == 0, listen(fd, 8) == 0 else {
            close(fd)
            throw URLError(.cannotConnectToHost)
        }
        var actual = sockaddr_in()
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        _ = withUnsafeMutablePointer(to: &actual) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                getsockname(fd, $0, &len)
            }
        }
        let server = LocalHTTPServer(port: UInt16(bigEndian: actual.sin_port), listenFD: fd)
        let headerText = (["HTTP/1.1 \(status)", "Content-Length: \(body.utf8.count)", "Connection: close"] + headers)
            .joined(separator: "\r\n") + "\r\n\r\n" + body
        Thread.detachNewThread {
            while true {
                let client = accept(fd, nil, nil)
                if client < 0 { break }
                let shouldStop = server.lock.withLock { server.stopped }
                if shouldStop {
                    close(client)
                    break
                }
                server.lock.withLock { server.count += 1 }
                var buffer = [UInt8](repeating: 0, count: 4096)
                _ = read(client, &buffer, buffer.count)
                let bytes = Array(headerText.utf8)
                bytes.withUnsafeBytes { raw in
                    _ = write(client, raw.baseAddress, raw.count)
                }
                close(client)
            }
        }
        return server
    }

    func stop() {
        lock.withLock { stopped = true }
        // Wake the accept loop.
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        if fd >= 0 {
            var addr = sockaddr_in()
            addr.sin_family = sa_family_t(AF_INET)
            addr.sin_port = port.bigEndian
            addr.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))
            _ = withUnsafePointer(to: &addr) { ptr in
                ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                    connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
            close(fd)
        }
        close(listenFD)
    }
}
