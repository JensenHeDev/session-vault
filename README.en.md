<p align="center">
  <a href="README.md">简体中文</a> &nbsp;|&nbsp; <strong>English</strong>
</p>

<p align="center">
  <img src="assets/session-vault-demo.png" width="100%" alt="Session Vault · Read-only local workbench for multi-client AI sessions (synthetic demo data)">
</p>

<p align="center">
  <a href="https://github.com/JensenHeDev/session-vault/releases/latest"><img alt="Latest Release" src="https://img.shields.io/github/v/release/JensenHeDev/session-vault?color=10b981"></a>
  <a href="https://github.com/JensenHeDev/session-vault"><img alt="Windows Rust + WebView2" src="https://img.shields.io/badge/Windows-Rust%20%2B%20WebView2-0d9488"></a>
  <a href="https://github.com/JensenHeDev/session-vault"><img alt="Strict Read-Only" src="https://img.shields.io/badge/Source-Strict%20Read--Only-0f766e"></a>
  <a href="https://github.com/JensenHeDev/session-vault/blob/main/LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-516173"></a>
</p>

<p align="center">
  <a href="#launch"><strong>Quick Start</strong></a> &nbsp;·&nbsp;
  <a href="https://github.com/JensenHeDev/session-vault/releases/tag/v0.2.0"><strong>Download v0.2.0</strong></a> &nbsp;·&nbsp;
  <a href="#workbench">Workbench</a> &nbsp;·&nbsp;
  <a href="#sources-and-read-boundaries">Sources & Boundaries</a> &nbsp;·&nbsp;
  <a href="#local-data-and-privacy">Privacy & Security</a> &nbsp;·&nbsp;
  <a href="CHANGELOG.md">Changelog</a> &nbsp;·&nbsp;
  <a href="LICENSE">MIT</a>
</p>

# Session Vault v0.2

Inspect **Codex / Orca**, **Claude Code**, and **Antigravity** sessions in a single local workbench—review by project, spot anomalies, and hand off to the next window. Strictly read-only against client storage. MIT Licensed.

> The screenshot above was captured in `--demo` mode with synthetic data only—no real sessions or local paths are exposed.

## Launch

The **Windows standalone single-file build** launches directly into the desktop app by double-clicking `SessionVault.exe`, with no console window. It only requires the system Microsoft Edge WebView2 Runtime—no Python, Rust, or repository checkout needed. Closing the window stops the scanner and loopback server, frees the in-memory index, and cleans up the temporary WebView2 profile.

A standard build produces two binaries sharing the same indexing and UI core:

- `target\release\session-vault-desktop.exe` is the standalone desktop binary. Copy this single file anywhere (optionally rename to `SessionVault.exe`) to distribute. Run `.\SessionVault.exe --demo` to preview synthetic sessions only.
- `target\release\session-vault.exe` preserves CLI flags and the parameter-free local server mode. Double-clicking [start-session-vault.cmd](start-session-vault.cmd) in the repo launches it with `--desktop`.

Web assets and icons are embedded into both binaries. `session_vault/mark.ico` is generated from [mark.svg](session_vault/web/mark.svg) with 12 sizes from 16px to 256px, loaded separately for the title bar and taskbar.

If the executable is missing, the launcher script runs `cargo build --release --locked -j 3`. Building from source requires stable Rust (Windows MSVC toolchain with Cargo), Visual Studio Build Tools ("Desktop development with C++"), and the Windows SDK. After updating Rust code or web assets, close any running window and rebuild manually from the repository root.

| Goal | Run from repository root (PowerShell) |
| --- | --- |
| Build standard release binaries | `cargo build --release --locked -j 3` |
| Open standalone desktop window | `.\target\release\session-vault.exe --desktop` |
| Preview with synthetic demo data | `.\target\release\session-vault.exe --desktop --demo` |
| Open in default browser | `.\target\release\session-vault.exe --open` |
| Read-only check of local sources (prints counts and exits) | `.\target\release\session-vault.exe --check` |

Desktop mode binds an ephemeral IPv4 loopback port. Browser mode defaults to port `8765` (pass `--port 8766` on conflict; press `Ctrl+C` to stop). Both desktop mode and `--open` generate an ephemeral access token per launch. Running `session-vault.exe` without arguments (or `python -B -m session_vault`) serves <http://127.0.0.1:8765/> without an ephemeral token and is intended strictly for trusted personal devices.

### Python Compatibility Entry

A Python 3.11+ implementation is retained. Browser mode uses only the standard library (`python -B -m session_vault --open`, add `--demo` for synthetic data, or `--check` for read-only counts). For Python desktop mode, install WebView2 Runtime and [requirements-desktop.txt](requirements-desktop.txt):

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.venv\Scripts\python.exe -B -m session_vault --desktop
```

## Workbench

Each launch builds an in-memory index, prioritizing recently modified files and streaming validated sessions in batches so you can search and inspect immediately. During scanning, counts, search results, and relay chains update incrementally while keeping your selected session intact.

When at least 8 files await parsing, Rust uses up to 3 worker threads inside the app process (falling back to serial reads if thread creation fails), sharing a **48 MiB** database parse queue budget (a single large DB takes the queue exclusively). JSONL files are streamed line-by-line, and filtered search text is held in memory with LZ4 compression. Subsequent rescans reuse unchanged records by file version.

- **Overview & Timeline**: Sessions group by full project path by default. Filter by client or project, or press `/` for multi-keyword AND search across titles, paths, changed files, prompts, replies, and short IDs.
- **Relay Chains**: Shows the origin title and latest handoff summary. Click to expand the chain and inspect each leg's turns, context watermark, and latest reply. Links same-client, same-project records via explicit relay IDs, upstream references, or handoff-prompt time windows (up to 48 hours, 30s clock skew tolerance, labeled as inferred).
- **Local Review**: Displays titles, local folder quick-open (strictly rejecting files, network paths, symlinks, and junctions), reverse-chronological turns, expandable tool/command executions, separate error lists, changed files, and copyable handoff summaries.
- **Share Preview**: Switches to an isolated preview that generates summaries using only sanitized fixed topics, statuses, counts, timestamps, and rules—stripping project names, titles, IDs, message bodies, files, commands, and raw errors. Clears local lists/search/dialogs on switch and persists masking across reloads.
- **Attention & Ignored**: Surfaces explicit errors, pending user actions, suspected stalls (>= 15 min silent while running), and high context watermarks. Mark reviewed anomalies as ignored (stored per anomaly fingerprint); new activity changing the fingerprint re-alerts automatically.
- **Read-Only Sources**: Rescans every 10 seconds without flickering—updating active session details in place while preserving scroll position, expanded folds, and focus.

## Sources and Read Boundaries

| Client | Default Location (relative to home) | Parse Scope |
| --- | --- | --- |
| Codex / Orca | `.codex/sessions`, `.codex/archived_sessions`, optional `.codex/session_index.jsonl` | Codex JSONL and available titles, merging active/archived copies by root, filename, session ID, and workspace. Does not read Orca orchestration DBs or config. |
| Claude Code | `.claude/projects` | Main session JSONL, titles, and tool events (skipping deeper subagent directories). Input usage includes cache tokens. |
| Antigravity | `.gemini/antigravity/conversations` | Step tables and workspace metadata from in-memory snapshots (step types 14, 15, 132). Unknown binary structures are skipped. |

Override roots via `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, and `SESSION_VAULT_AG_HOME` (pointing to the parent directory containing `conversations`). Uses read-only file handles, rejects symlinks/junctions/irregular files, skips JSONL lines > 8 MiB, opens SQLite purely from memory copies (256 MiB static DB limit; 128 MiB DB+WAL limit), and never opens SHM or runs checkpoints.

## Local Data and Privacy

App state is stored in `%LOCALAPPDATA%\SessionVault` on Windows (`~/.local/state/session-vault` elsewhere). Only empty fingerprint markers under `reviewed` (when ignoring anomalies) and manual exports under `exports` are written. All indexing stays in memory; the server binds only to IPv4 loopback, logs no prompts or queries, loads no external scripts or fonts, and filters common credential patterns and private key blocks in local views.

## Testing and Verification

Default tests use synthetic data only. Close any running Session Vault window before running desktop UI tests.

| Check | Command |
| --- | --- |
| Rust format & Clippy | `cargo fmt --all -- --check` and `cargo clippy --locked --release --all-targets --all-features -j 3 -- -D warnings` |
| Rust synthetic tests (skips local parity) | `cargo test --locked --release -j 3` |
| Python synthetic tests | `python -B -m unittest discover` |
| WebView2 desktop & refresh tests | `.venv\Scripts\python.exe -B -m tests.desktop_smoke`, `tests.desktop_startup`, `tests.desktop_refresh` |
| Standalone EXE & launcher checks | `python -B -m tests.native_launcher` and `python -B -m tests.native_launcher --standalone target/release/session-vault-desktop.exe` |

### Local Read-Only Benchmark (Python vs Rust)

Measured on the same machine across three alternating cold-start runs (excluding WebView2 child processes from "App working set"):

| Metric | Python | Rust |
| --- | ---: | ---: |
| List & detail ready | 1.297 s | 0.516 s |
| Synced indicator | 2.844 s | 1.891 s |
| App working set (peak / steady) | 388.1 / 151.4 MiB | 141.3 / 69.5 MiB |
| Process tree working set incl. WebView2 (peak / steady) | 724.2 / 507.5 MiB | 485.0 / 451.2 MiB |
| Process tree private commit incl. WebView2 (peak / steady) | 560.4 / 309.3 MiB | 360.7 / 323.3 MiB |

[MIT License](LICENSE)
