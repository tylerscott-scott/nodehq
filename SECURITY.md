# Security policy

## Supported versions

NodeHQ 1.0.x receives security fixes. Use the latest patch in that series. Earlier releases are unsupported.

## Deployment and trust

Run NodeHQ on a trusted, single-user or administratively controlled host. Bind to `127.0.0.1` and publish the loopback upstream through Tailscale Serve over HTTPS. Reserve `TAILSCALE_ALLOWED_USERS` and `NODEHQ_API_TOKEN` for admins. For monitoring, use `TAILSCALE_VIEWER_USERS` or a separate `NODEHQ_VIEWER_TOKEN`. Viewers can see the fleet's device names, IPs and telemetry. The optional `TAILSCALE_ALLOWED_DEVICES` check applies to both roles. The launcher preserves the actual transport peer when checking identity headers. [Tailscale Serve](https://tailscale.com/kb/1312/serve)

**Processes on the host are trusted.** Another process with access to the loopback listener can supply identity and forwarding headers that look like a Serve request. Protect local accounts and restrict who can run processes on the host. Keep `NODEHQ_ALLOW_NO_AUTH` off for deployments. Reserve it for an unpublished loopback preview. Store tokens in a secret store or a private environment file and send them in a header.

A public hosted demo is a separate mode: `NODEHQ_DEMO=1` plus `PORT` or `NODEHQ_HOSTED_DEMO=1`. That mode is read-only, uses only sanitized sample data, and never enables live shell, filesystem, screen, or Wake-on-LAN adapters. Live deployments must leave `NODEHQ_DEMO` off and keep the loopback bind.

**Scope and Docker.** NodeHQ is built for one trusted operator on one host; it is not a multi-tenant service. With Docker Compose, publish the container only on the host loopback, `127.0.0.1:8840`. Never publish port `8840` on a public or LAN interface: Docker's port forwarder delivers that traffic from inside the container, so requests can look like they came from loopback and bypass the peer check. Live Docker mode also needs the host's Tailscale CLI or socket available to the container so it can read the tailnet.

## Host capabilities

- The default sandbox terminal has a limited command set. Setting `TERMINAL_MODE=tmux` enables commands in real sessions as the NodeHQ OS user and requires a configured Tailscale login allowlist. Use an account with only the permissions these sessions need.
- Live macOS screen capture and pointer input require `NODEHQ_ENABLE_SCREEN_CONTROL=1`. Grant Screen Recording for capture and Accessibility for pointer control only to the process that runs NodeHQ.
- Use a dedicated `FILE_BROWSER_ROOT` for files you intend to share with every admin. Never point it at your home directory. Keep databases, credentials, and private configuration outside it.
- Limit Wake-on-LAN to the device IDs and MAC addresses you configure in `devices.local.json`, `WOL_ALLOWLIST_JSON`, or `WOL_DEVICES_JSON`. Review the allowlist before enabling a device.

## Private vulnerability reports

Use **Security → Report a vulnerability** in the NodeHQ GitHub repository to open a private advisory. Include the affected version, deployment settings with secrets redacted, observed behavior, and impact. Keep vulnerability details and credentials out of public issues and pull requests. [Report privately through GitHub Security Advisories](https://github.com/tylerscott-scott/nodehq/security/advisories/new)
