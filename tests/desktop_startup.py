"""Native smoke test of a gated two-file cold scan, with synthetic data only."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from session_vault.vault import Source, Vault, parse_session
from tests.desktop_smoke import run_desktop
from tests.test_logs import event


def smoke():
    gate = Event()
    passed = []
    stage = ["first snapshot"]

    def parse(job):
        if job[0][1].name == "second.jsonl" and not gate.wait(25):
            raise TimeoutError()
        return parse_session(job)

    def inspect(window):
        def wait_for(condition):
            deadline = monotonic() + 10
            while monotonic() < deadline:
                if window.evaluate_js(condition):
                    return
                sleep(.08)
            raise AssertionError()

        def click(selector):
            window.evaluate_js(f"document.querySelector('{selector}').click()")

        try:
            wait_for("""document.querySelectorAll('.entry').length===1 &&
                     document.querySelector('#sync').textContent.includes('1/2') &&
                     document.querySelector('.paper h2')?.textContent==='Visible first'""")
            stage[0] = "search during preview"
            window.evaluate_js("""(() => {
                const q=document.querySelector('#q')
                q.value='Later'
                q.dispatchEvent(new Event('input'))
            })()""")
            wait_for("document.querySelector('#list').textContent.includes('正在扫描其余文件')")
            click("#reset")
            wait_for("!!document.querySelector('.handoff')")
            stage[0] = "pause and selection"
            click(".entry .record")
            click("#pause")
            wait_for("document.querySelector('#total').textContent.includes('部分结果')")
            gate.set()
            wait_for("document.querySelector('#sync').textContent==='已暂停'")
            sleep(.7)
            assert window.evaluate_js("document.querySelectorAll('.entry').length===1")
            click("#pause")
            wait_for("""document.querySelectorAll('.entry').length===2 &&
                     document.querySelector('#sync').textContent.includes('已同步') &&
                     document.querySelector('.entry .record strong').textContent==='Later arrival' &&
                     document.querySelector('.paper h2').textContent==='Visible first' &&
                     document.querySelector('.entry.selected strong').textContent==='Visible first'""")
            stage[0] = "share isolation"
            click("[data-action=share]")
            wait_for("""!!document.querySelector('mark') && !document.querySelector('.entry') &&
                     !document.body.innerHTML.includes('Visible first') &&
                     !document.body.innerHTML.includes('Later arrival')""")
            passed.append(True)
        except Exception:
            pass  # Never include webview contents or private URLs in a failure.
        finally:
            gate.set()
            window.destroy()

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "client" / "sessions"
        source.mkdir(parents=True)
        # The second file has an older filesystem timestamp but newer activity.
        for name, text, at in [("first", "Visible first", 1000), ("second", "Later arrival", 2000)]:
            path = source / (name + ".jsonl")
            row = dict(timestamp=at, **event("user_message", message=text))
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            os.utime(path, (3000-at, 3000-at))
        app = Vault([Source("codex", source, 0)], state_home=root / "state")
        with patch("session_vault.vault.parse_session", parse):
            run_desktop(app, inspect)
        assert passed, stage[0]
        assert app.synced and len(app.records) == 2 and not app.failed
        assert not app.state.home.exists()
    print("PASS: preview, search, pause/resume, pinned selection, share, shutdown")


if __name__ == "__main__":
    smoke()
