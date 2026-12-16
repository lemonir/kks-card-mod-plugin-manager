# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| 2.2.x | Yes |
| 2.1.x | Yes |
| 2.0.x | No |

## Security Architecture

- **Local-only binding**: The embedded FastAPI server binds exclusively to `127.0.0.1` on a local ephemeral port.
- **Self-contained portable runtime**: Portable builds store all config, logs, caches, temporary staging files, and WebView2 data strictly inside the application directory without writing to `%LOCALAPPDATA%` or `%TEMP%`.
- **Path traversal protection**: Archive extraction (`archives.py`) and file operations (`safety.py`) enforce `is_subpath` checks to prevent zip-slip and out-of-scope mutations.
- **Non-destructive defaults**: `safety.never_overwrite` is enforced in code; quarantined or modified files are backed up before mutation.

## Reporting a Vulnerability

If you discover a security issue (e.g., path traversal, arbitrary file write, or unsafe archive handling), please do **not** open a public issue with exploit details first. Instead:

1. Use [GitHub Security Advisories](https://github.com/lemonir/kks-card-mod-plugin-manager/security/advisories/new) to report it privately, or
2. Open a minimal issue asking for a private contact channel.
