"""Real WebView2 rendering with delayed replies and a synthetic, changing log."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from session_vault.vault import Source, Vault
from tests.desktop_smoke import run_desktop
from tests.test_logs import event, response


def smoke():
    gate, waiting = Event(), Event()
    gate.set()
    stage = "startup"
    passed = False

    def gated_detail(key, *, local):
        data = original_detail(key, local=local)
        if local and not gate.is_set():
            waiting.set()
            if not gate.wait(15):
                return None
        return data

    def append(*records):
        with sample.open("a", encoding="utf-8") as stream:
            for row in records:
                # Deliberately tie timestamps. A new event must not renumber
                # already expanded disclosures in the newest-first view.
                stream.write(json.dumps(dict(timestamp=1000, **row)) + "\n")

    def inspect(window):
        nonlocal stage, passed

        def wait(condition):
            deadline = monotonic() + 8
            while monotonic() < deadline:
                if window.evaluate_js(condition):
                    return
                sleep(.06)
            raise AssertionError()

        def refresh(*records):
            append(*records)
            app.scan()
            window.evaluate_js("document.querySelector('#refresh').click()")

        try:
            wait("!!document.querySelector('.batch details') && !!document.querySelector('.user details')")
            stage = "hold current report"
            window.evaluate_js("""(() => {
                const q = s => document.querySelector(s)
                const story = q('#story'), batch = q('.batch details')
                const text = q('.user details'), entry = q('.entry.selected')
                const summary = text.querySelector('summary')
                batch.open = true
                window.check = { q, story, batch, text, entry, summary, blanks: 0 }
                new MutationObserver(changes => {
                    for (const change of changes) {
                        if ([...change.addedNodes].some(el => el.matches?.('.empty')) ||
                            [...change.removedNodes].includes(story)) check.blanks++
                    }
                }).observe(q('#report'), {childList:true, subtree:true})
            })()""")
            gate.clear()
            refresh(event("agent_message", message="New synthetic reply"), event("task_complete"))
            assert waiting.wait(5)
            stage = "read while request is pending"
            assert window.evaluate_js("""(() => {
                const {q, story, batch, text, summary} = check
                if (q('#story') !== story || !batch.open) return false
                text.open = true
                summary.focus({preventScroll:true})
                const article = text.closest('article')
                story.scrollTop += article.getBoundingClientRect().top - story.getBoundingClientRect().top + 4
                check.y = article.getBoundingClientRect().top
                return document.activeElement === summary && story.scrollTop > 100 &&
                    Math.abs(check.y - story.getBoundingClientRect().top) < 6
            })()""")
            gate.set()
            stage = "same-second insertion, focus, open state and scroll anchor"
            wait("!!document.querySelector('.overline .badge.done') && document.querySelector('.timeline').textContent.includes('New synthetic reply')")
            sleep(.2)
            stable = window.evaluate_js("""(() => {
                const {q, story, batch, text, entry, summary, blanks, y} = check
                return [!blanks, q('#story') === story, q('.entry.selected') === entry,
                    batch.isConnected && batch.open, text.isConnected && text.open,
                    document.activeElement === summary,
                    Math.abs(text.closest('article').getBoundingClientRect().top - y) < 2]
            })()""")
            for label, ok in zip(("no blanks", "story", "entry", "batch", "long text", "focus", "anchor"),
                                 stable, strict=True):
                stage = label
                assert ok
            stage = "Markdown updates without resetting scroll"
            window.evaluate_js("""(() => {
                const {q} = check
                q('[data-action=source]').click()
                check.markdown = q('.source')
                q('#story').scrollTop=100
            })()""")
            refresh(event("user_message", message="Another synthetic request"))
            wait("check.markdown.textContent.includes('Another synthetic request')")
            assert window.evaluate_js("check.markdown.isConnected && Math.abs(check.q('#story').scrollTop-100)<1")
            stage = "clear rejected snapshot before its replacement arrives"
            waiting.clear()
            gate.clear()
            with patch("session_vault.vault.version", side_effect=OSError):
                app.scan()
                window.evaluate_js("check.q('#refresh').click()")
                assert waiting.wait(5)
                assert window.evaluate_js("""!check.markdown.isConnected &&
                    !document.body.innerHTML.includes('Another synthetic request')""")
                gate.set()
                wait("!!check.q('.source') && !check.q('.source').textContent.includes('synthetic')")
            stage = "recover verified snapshot"
            app.scan()
            window.evaluate_js("check.q('#refresh').click()")
            wait("check.q('.source')?.textContent.includes('Another synthetic request')")
            stage = "discard delayed private response after share switch"
            waiting.clear()
            gate.clear()
            refresh(event("agent_message", message="Private synthetic reply"))
            assert waiting.wait(5)
            window.evaluate_js("check.q('[data-action=share]').click()")
            wait("!!document.querySelector('mark')")
            gate.set()
            sleep(.3)
            assert window.evaluate_js("""document.body.classList.contains('share') &&
                !document.querySelector('.entry,.handoff') && !document.body.innerHTML.includes('synthetic')""")
            passed = True
        except Exception:
            pass  # Only the test stage, never WebView content, reaches the log.
        finally:
            gate.set()
            window.destroy()

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "client/sessions"
        source.mkdir(parents=True)
        sample = source / "example.jsonl"
        for i in range(18):
            append(event("user_message", message=f"Synthetic question {i}. " + "Detail " * 65),
                   response("function_call", name="test_command", call_id=str(i)),
                   response("function_call_output", call_id=str(i), output="ok"),
                   event("agent_message", message=f"Synthetic reply {i}"))
        app = Vault([Source("codex", source, 0)], state_home=root / "state")
        original_detail = app.detail
        app.detail = gated_detail
        run_desktop(app, inspect)
        assert passed, stage
        assert not app.state.home.exists()
    print("PASS delayed refresh, live status, stable DOM, scroll, focus, disclosures, Markdown, rejection/recovery and share isolation")


if __name__ == "__main__":
    smoke()
