# Security Policy

## Supported versions

| Version | Supported          |
| ------- | ------------------ |
| 0.1.x (latest) | :white_check_mark: |
| < 0.1.0 | :x: |

## Reporting a vulnerability

**Please do not open a public issue for security problems.**

- Preferred: use GitHub's **private vulnerability reporting** — open the **Security** tab of this repository and click **Report a vulnerability**. The report stays private between you and the maintainer.
- If that is unavailable, open a minimal issue asking the maintainer to enable private contact — without any vulnerability details, credentials, tokens or device addresses.

Please include:

- plugin version / commit SHA and Hermes Agent version;
- OS and Python version;
- a clear description of the impact and attack scenario;
- a minimal reproduction (code, config shape, or logs with secrets redacted).

Never paste real Xiaomi account passwords, SMS codes, session tokens (`passToken` / `serviceToken`), device tokens, or LAN addresses into any issue or report.

### In scope (examples)

- **Credential leakage**: Xiaomi account passwords, session tokens (`passToken` / `serviceToken`), SMS codes or the device fingerprint reaching logs, error messages, tool output, or any host other than `account.xiaomi.com` / `api2.mina.mi.com`; cookies or headers sent across redirects to non-Xiaomi hosts.
- **Session / auth handling flaws**: downgrading an auth failure to an empty device list, caching failed discovery, or triggering unconditional silent refresh loops on business errors.
- **Unsafe code paths**: arbitrary code execution, command injection, unsafe file handling (permissions of the token store on POSIX), or malformed input crashing the plugin process.
- **Unexpected network egress**: any connection other than the documented Xiaomi hosts.

### Out of scope

- Vulnerabilities in Xiaomi's services, apps or device firmware — report those to Xiaomi.
- Xiaomi changing or blocking the unofficial endpoints used by this plugin (documented limitation).
- Risks that follow from documented disclosures (for example, an SMS code or audio URL shared with your model provider).
- Bugs in Hermes Agent itself or in python-miio — report to their maintainers.

## Response

This is a community plugin maintained on a best-effort basis by [@dashiming](https://github.com/dashiming). Reports are acknowledged as soon as possible. Confirmed issues are fixed in a `vX.Y.Z` release, recorded in [CHANGELOG.md](CHANGELOG.md), and published as a GitHub Security Advisory where appropriate. Please allow time for a fix before public disclosure.
