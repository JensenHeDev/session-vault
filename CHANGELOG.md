# Changelog

All notable changes to **Session Vault** are documented in this file.

## [0.2.0] - 2027-01-01

### Added
- **Rust Native Desktop Workbench**: Migrated the desktop runtime to Rust (`Tao` / `Wry` / `Axum`) with parallel scanning (up to 3 worker threads, 48 MiB DB queue budget), LZ4-compressed search text, and fast clean shutdown (`0.36s`–`0.53s`).
- **Standalone Single-File Desktop Binary**: Added `session-vault-desktop` (`SessionVault.exe`) with Windows GUI subsystem (no console window) and zero Python/Rust runtime dependencies beyond Microsoft Edge WebView2.
- **Application Icon**: Generated `session_vault/mark.ico` from `session_vault/web/mark.svg` (12 sizes from 16px to 256px) and embedded it into both `.exe` resources, window title bars, and taskbar icons.
- **Audit Review & Hardened Privacy**: Added per-source session identity isolation, version-aware anomaly fingerprints, strict symlink/junction rejection, and masked Share Preview isolation.
- **Bilingual Documentation**: Added `README.en.md`, `CHANGELOG.md`, and synthetic `--demo` UI showcase screenshot.

### Fixed
- **Flicker-Free Auto-Refresh**: Eliminated report pane flicker during periodic background sync by updating changed sections in place while preserving scroll position, expanded folds, and keyboard focus.
- **Window Lifecycle & Shutdown**: Resolved window close timeouts and ensured WebView2 child processes, loopback ports, and temporary profiles are released cleanly on exit.

## [0.1.0] - 2027-01-01

### Added
- Initial read-only Python web MVP supporting Codex / Orca, Claude Code, and Antigravity sessions.
- Project overview, timeline, relay chain inference, attention queue, and masked share preview.
