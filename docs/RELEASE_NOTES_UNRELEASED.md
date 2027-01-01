# Access controls after 1.3.0

Both settings are optional. Existing admin logins and admin tokens keep their roles. Restart NodeHQ after editing the private environment file.

## Restrict devices

Set [`TAILSCALE_ALLOWED_DEVICES`](../README.md#optional-device-allowlist) to a comma-separated list of exact IP addresses. Include your own admin devices before restarting. IPv4-mapped IPv6 addresses match the corresponding IPv4 address. The list covers health checks, assets, API calls and WebSocket connections. A listed address still needs credentials for protected routes.

In Docker, include `127.0.0.1` for the health probe. Keep the host binding on loopback and the isolated bridge in place. Only the bridge gateway can reach the forwarder. Serve requests must carry one listed client address. Local processes can supply trusted headers, so only run NodeHQ on a trusted host.

## Grant monitoring access

Add logins to [`TAILSCALE_VIEWER_USERS`](../README.md#read-only-viewers) or configure a distinct `NODEHQ_VIEWER_TOKEN` for a monitoring client. An account listed as both admin and viewer retains admin access. Check the effective role with `GET /api/auth/me`.

Viewers see device names, addresses, telemetry, topology, service health and selected Local AI readings. Usage totals, cloud costs, settings, activity, detailed device history and updates, files, clipboard, terminal, screen, all writes and all sockets remain unavailable. New routes require explicit review before viewers can use them.

To roll back, restore the previous build and configuration together. Older versions do not enforce the device list or recognize the viewer role. Keep viewer logins out of the admin list.
