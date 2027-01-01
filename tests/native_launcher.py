"""Windows acceptance test for the normal release and its double-click entry."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

sys.path.insert(0, str(Path("target/bench-deps").absolute()))
import psutil


user32 = ctypes.WinDLL("user32", use_last_error=True)
callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
user32.SendMessageW.argtypes = user32.PostMessageW.argtypes
user32.SendMessageW.restype = wintypes.LPARAM
WM_GETICON = 0x007F
WM_CLOSE, WM_QUIT = 0x0010, 0x0012
WM_SYSCOMMAND, SC_CLOSE = 0x0112, 0xF060


def owned(hwnd, app):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == app.pid and app.is_running()


def window(app):
    matches = []

    @callback
    def find(hwnd, unused):
        if user32.IsWindowVisible(hwnd) and owned(hwnd, app):
            title = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, title, len(title))
            if title.value == "Session Vault":
                matches.append(hwnd)
        return True

    user32.EnumWindows(find, 0)
    return next(iter(matches), None)


def check_icons(hwnd, exe):
    # Explorer must find an icon group, and both slots on the real top-level
    # window must be populated (ICON_SMALL and ICON_BIG).
    extract = ctypes.WinDLL("shell32").ExtractIconExW
    extract.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON),
                        ctypes.POINTER(wintypes.HICON), wintypes.UINT]
    extract.restype = wintypes.UINT
    assert extract(str(exe), -1, None, None, 0) == 1, "Missing application icon resource"
    icons = [user32.SendMessageW(hwnd, WM_GETICON, index, 0) for index in (0, 1)]
    assert all(icons) and icons[0] != icons[1], "Missing window or taskbar icon"


def rendered(hwnd, sample, updated=False):
    # Check visible, laid-out, dynamic page content via Windows UI Automation.
    # Scope the query to this window. Never return text, URLs or screenshots.
    script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr][long]$env:SV_TEST_HWND)
$scope = [System.Windows.Automation.TreeScope]::Descendants
$condition = [System.Windows.Automation.Condition]::TrueCondition
$end = [DateTime]::UtcNow.AddSeconds(25)
$updated = $env:SV_TEST_UPDATED -eq '1'
do {
    $synced = $empty = $title = $detail = $false
    foreach ($item in $root.FindAll($scope, $condition)) {
        try { $c = $item.Current
            if ($c.IsOffscreen -or $c.BoundingRectangle.IsEmpty) { continue }
            if ($c.Name -like '已同步 *') { $synced = $true }
            if ($c.Name -eq '当前范围内没有会话') { $empty = $true }
            if (!$updated -and $c.Name -like '*Launcher sample*') { $title = $true }
            if ($updated -and $c.Name -eq 'Automatic update received' -and
                $c.BoundingRectangle.Left -gt ($root.Current.BoundingRectangle.Left +
                    0.43 * $root.Current.BoundingRectangle.Width)) { $title = $true }
            if ($c.Name -eq '复制交接') { $detail = $true }
        } catch [System.Windows.Automation.ElementNotAvailableException] {}
    }
    $ready = if ($env:SV_TEST_SAMPLE -eq '1') { $title -and $detail } else { $empty }
    if ($synced -and $ready) { exit 0 }
    Start-Sleep -Milliseconds 150
} while ([DateTime]::UtcNow -lt $end)
exit 1
"""
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            env=dict(os.environ, SV_TEST_HWND=str(hwnd), SV_TEST_SAMPLE=str(int(sample)),
                                     SV_TEST_UPDATED=str(int(updated))),
                            timeout=32,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert result.returncode == 0, "Expected synced content was not visible in WebView2"


def close(app, hwnd, system_close):
    if not hwnd or not owned(hwnd, app):
        raise AssertionError("Missing launcher window")
    start = monotonic()
    msg, param = (WM_SYSCOMMAND, SC_CLOSE) if system_close else (WM_CLOSE, 0)
    if not user32.PostMessageW(hwnd, msg, param, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        status = app.wait(timeout=5)
    except psutil.TimeoutExpired:
        # Only for recovery. An emergency quit must still fail this test.
        if owned(hwnd, app):
            user32.PostMessageW(hwnd, WM_QUIT, 0, 0)
            app.wait(timeout=8)
        elif app.is_running():
            app.wait(timeout=8)
        raise AssertionError("Window close exceeded 5 seconds") from None
    assert status == 0, f"Exit code {status}"
    return monotonic() - start


def isolated_env(base):
    tmp = str(base)
    return dict(os.environ, LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp, CODEX_HOME=str(base / "codex"),
                CLAUDE_CONFIG_DIR=str(base / "claude"), SESSION_VAULT_AG_HOME=str(base / "ag"))


def probe_demo():
    # The synthetic interaction test saves a report. Keep it out of real exports.
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        result = subprocess.run(["target/release/session-vault.exe", "--desktop", "--demo", "--probe"],
                                env=isolated_env(base), capture_output=True, timeout=50)
        assert result.returncode == 0, "Demo probe failed or desktop-probe not built"
        assert {b"list", b"detail", b"synced", b"smoke"} <= set(result.stdout.splitlines())
        assert len(list((base / "SessionVault/exports").glob("share-*.md"))) == 1
        assert not (base / "SessionVault/reviewed").exists()
        assert not any(base.glob("session-vault-*"))
    print("PASS hidden demo interactions, isolated share export, no markers, profile removed")


def smoke(pending=False, standalone=None):
    exe = (standalone or Path("target/release/session-vault.exe")).resolve()
    # The launcher also handles a fresh checkout before the executable exists.
    launch_timeout = 10 if exe.is_file() else 900
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        env = isolated_env(base)
        sample = base / "codex/sessions/sample.jsonl"
        if not pending:
            sample.parent.mkdir(parents=True)
            row = dict(timestamp=1000, type="event_msg",
                       payload=dict(type="user_message", message="Launcher sample"))
            content = (json.dumps(row) + "\n").encode()
            sample.write_bytes(content)
        if standalone:
            # No arguments, no working-directory resources or launcher.
            app = psutil.Popen([str(exe)], cwd=base, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            with subprocess.Popen(["cmd.exe", "/d", "/c", "start-session-vault.cmd"], env=env,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as launcher:
                assert launcher.wait(timeout=launch_timeout) == 0, "Default launcher failed"
                app = next(p for p in psutil.process_iter(["name"])
                           if p.info["name"] == exe.name and p.ppid() == launcher.pid
                           and Path(p.exe()).resolve() == exe)
        hwnd = None
        conn = socket.socket()
        try:
            deadline = monotonic() + 15
            while monotonic() < deadline and app.is_running():
                hwnd = window(app)
                if hwnd:
                    break
                sleep(.05)
            assert hwnd, "Window unavailable"
            rendered(hwnd, sample=not pending)
            check_icons(hwnd, exe)
            if standalone:
                # Only this fixture writer appends to the synthetic source.
                row = dict(timestamp=1001, type="event_msg",
                           payload=dict(type="agent_message", message="Automatic update received"))
                addition = (json.dumps(row) + "\n").encode()
                with sample.open("ab") as stream:
                    stream.write(addition)
                content += addition
                rendered(hwnd, sample=True, updated=True)
            assert window(app) == hwnd
            children = app.children(recursive=True)
            names = []
            for child in children:
                try:
                    names.append(child.name().lower())
                except psutil.NoSuchProcess:
                    pass
            assert "msedgewebview2.exe" in names
            assert not any(n.startswith("python") for n in names)
            listeners = [c.laddr for c in app.net_connections("tcp") if c.status == psutil.CONN_LISTEN]
            assert len(listeners) == 1 and listeners[0].ip == "127.0.0.1"
            assert len(list(base.glob("session-vault-*"))) == 1
            addr = listeners[0]
            if pending:
                # Hold one local request between headers and body. Receiving 100
                # proves the server has begun reading it before the close.
                conn.settimeout(2)
                conn.connect(addr)
                conn.sendall((f"POST /api/query HTTP/1.1\r\nHost: {addr.ip}:{addr.port}\r\n"
                              "Content-Length: 2\r\nExpect: 100-continue\r\n\r\n").encode())
                with conn.makefile("rb") as response:
                    assert response.readline().startswith(b"HTTP/1.1 100 ")
        finally:
            try:
                elapsed = close(app, hwnd, pending)
            finally:
                conn.close()
        assert not app.is_running() and not psutil.wait_procs(children, timeout=5)[1]
        with socket.socket() as check:
            check.bind(addr)
            check.listen()
        assert not any(base.glob("session-vault-*"))
        assert not any((base / name).exists() for name in ("claude", "ag", "SessionVault"))
        if pending:
            assert not (base / "codex").exists()
        else:
            assert sample.read_bytes() == content
            assert set((base / "codex").rglob("*")) == {sample.parent, sample}
    how = "empty view, SC_CLOSE with pending request" if pending else "list and detail, WM_CLOSE"
    entry = "standalone, automatic refresh" if standalone else "launcher"
    print(f"PASS {entry}, icons, visible synced WebView2, no Python children, {how} to exit 0 in "
          f"{elapsed:.3f}s, processes gone, port rebound, profile removed", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe-demo"]:
        sys.exit(probe_demo())
    if len(sys.argv) == 3 and sys.argv[1] == "--standalone":
        sys.exit(smoke(standalone=Path(sys.argv[2])))
    if sys.argv[1:]:
        sys.exit("Usage: python -B -m tests.native_launcher [--probe-demo | --standalone EXE]")
    smoke()
    smoke(pending=True)
    # --check --demo is side-effect free even if someone left a probe build.
    check = ["target/release/session-vault.exe", "--check", "--demo"]
    for extra, expected in [([], 0), (["--probe"], 2)]:
        result = subprocess.run(check + extra, capture_output=True, timeout=10)
        assert result.returncode == expected, "Expected the standard release without desktop-probe"
    print("PASS standard release accepts demo check and rejects --probe")
