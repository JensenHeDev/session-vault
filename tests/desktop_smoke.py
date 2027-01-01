"""Optional native WebView2 smoke test. Run with python -m tests.desktop_smoke."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import socket

from session_vault.__main__ import Server
from session_vault.demo import examples
from session_vault.desktop import launch
from session_vault.vault import Vault


def run_desktop(app, inspect):
    with Server(0, app, private=True) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        scanner = Thread(target=app.run, daemon=True)
        scanner.start()
        worker.start()
        try:
            launch(f"http://{server.host}/#{server.access}", inspect, state=app.state)
        finally:
            server.shutdown()
    worker.join(2)
    scanner.join(2)
    assert not worker.is_alive() and not scanner.is_alive()
    with socket.socket() as sock:
        sock.settimeout(1)
        assert sock.connect_ex(server.server_address) != 0


def smoke():
    passed = []
    stage = ["startup"]

    def inspect(window):
        def wait_for(condition):
            deadline = monotonic() + 15
            while monotonic() < deadline:
                if window.evaluate_js(condition):
                    return
                sleep(.15)
            raise AssertionError("Desktop check did not finish")

        def click(selector):
            window.evaluate_js(f"document.querySelector('{selector}').click()")

        try:
            wait_for("document.querySelectorAll('.entry').length > 0 && !!document.querySelector('.handoff')")
            stage[0] = "chain"
            click(".chain")
            wait_for("document.querySelectorAll('.nested').length === 4")
            stage[0] = "private clipboard callback"
            window.evaluate_js("""(() => {
              document.getElementById('q').value='Atlas'
              Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
                writeText:()=>new Promise((resolve,reject)=>{window.rejectCopy=reject})
              }})
            })()""")
            click("[data-action=copy]")
            wait_for("typeof window.rejectCopy==='function'")
            click("[data-action=share]")
            wait_for("document.querySelectorAll('mark').length === 5")
            window.evaluate_js("window.rejectCopy()")
            wait_for("document.activeElement.dataset.action==='local'")
            stage[0] = "exclusive preview"
            wait_for("""!document.querySelector('dialog[open],textarea,.entry,.handoff')
                     && !document.body.innerHTML.includes('Atlas')
                     && !document.getElementById('q').value""")
            click("[data-action=source]")
            wait_for("!!document.querySelector('pre mark') && !document.body.innerText.includes('Atlas')")
            stage[0] = "export"
            click("[data-action=save]")
            wait_for("!!document.querySelector('dialog[open] [data-action=exports]')")
            click("[data-action=close]")
            wait_for("!document.getElementById('popBody').children.length")
            click("[data-action=local]")
            wait_for("!!document.querySelector('.handoff') && document.getElementById('q').value==='Atlas'")
            stage[0] = "refresh in share mode"
            click("[data-action=share]")
            wait_for("document.querySelectorAll('mark').length === 5")
            window.evaluate_js("void setTimeout(()=>location.reload(),50)")
            sleep(.6)
            wait_for("""document.body.classList.contains('share')
                     && !!document.querySelector('.empty [data-action=local]')
                     && !document.body.innerHTML.includes('Atlas')
                     && !performance.getEntriesByType('resource').some(e=>e.name.includes('/api/'))""")
            window.evaluate_js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
            wait_for("!!document.querySelector('.handoff') && !!document.querySelector('[data-id=health]')")
            stage[0] = "review and restore"
            click("[data-action=visual]")
            click("[data-id=health]")
            wait_for("document.querySelectorAll('.entry').length === 3")
            click(".entry .badge.error")
            wait_for("!!document.querySelector('[data-action=ignore]')")
            click("[data-action=ignore]")
            wait_for("document.querySelectorAll('.entry').length === 2")
            click("[data-id=ignored]")
            wait_for("!!document.querySelector('[data-action=restore]')")
            click("[data-action=restore]")
            wait_for("!document.querySelector('.entry')")
            click("[data-id=health]")
            wait_for("document.querySelectorAll('.entry').length === 3")
            passed.append(True)
        except Exception:
            # Only report the failed check, never native exceptions or evaluated values.
            pass
        finally:
            window.destroy()

    with TemporaryDirectory() as tmp:
        app = Vault([], demo=examples(), state_home=Path(tmp) / "test")
        run_desktop(app, inspect)
        assert passed, stage[0]
        files = list(Path(tmp).rglob("share-*.md"))
        assert len(files) == 1 and "Atlas" not in files[0].read_text(encoding="utf-8")
    print("PASS: desktop, chain, clipboard isolation, sharing, Markdown, export, reload, review, shutdown")


if __name__ == "__main__":
    smoke()
