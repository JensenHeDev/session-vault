"""Windows desktop benchmark. Only timings, process counts and memory aggregates leave the probe."""
from pathlib import Path
from statistics import median
from threading import Thread
from time import monotonic, sleep
import json
import subprocess
import sys


def legacy_probe():
    from session_vault import desktop
    from session_vault.__main__ import main
    sys.argv[1:] = ["--desktop"]
    launch = desktop.launch

    def inspect(window):
        observed = set()
        deadline = monotonic() + 40
        try:
            while monotonic() < deadline:
                flags = window.evaluate_js("""[
                    !!document.querySelector('.entry'),
                    !!document.querySelector('.handoff'),
                    !!document.querySelector('#sync')?.textContent.includes('已同步')
                ]""")
                for name, present in zip(("list", "detail", "synced"), flags):
                    if present and name not in observed:
                        print(name, flush=True)
                        observed.add(name)
                if len(observed) == 3:
                    sleep(2)
                    return
                sleep(.032)
        finally:
            window.destroy()

    def hidden(url, *, state):
        import webview
        create = webview.create_window
        webview.create_window = lambda *a, **kw: create(*a, **kw, hidden=True)
        launch(url, inspect, state=state)

    desktop.launch = hidden
    main()


def measure(native):
    sys.path.insert(0, str(Path("target/bench-deps").absolute()))
    import psutil
    args = (["target/release/session-vault.exe", "--desktop", "--probe"] if native else
            [".venv/Scripts/python.exe", "-B", "-m", "tests.native_bench", "--python-probe"])
    events = {}
    samples = []
    start = monotonic()
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        def listen():
            for raw in process.stdout:
                if raw.strip() in (b"list", b"detail", b"synced"):
                    events[raw.strip().decode()] = monotonic() - start
        listener = Thread(target=listen)
        listener.start()
        root = psutil.Process(process.pid)
        while process.poll() is None:
            try:
                tree = [root, *root.children(recursive=True)]
                total = [0] * 5
                for p in tree:
                    try:
                        web = p.name().lower() == "msedgewebview2.exe"
                        info = p.memory_info()
                        total[0] += info.rss
                        total[1] += info.private
                        if not web:
                            total[2] += info.rss
                            total[3] += info.private
                            total[4] += 1
                    except psutil.Error:
                        continue
                samples.append((monotonic() - start, [n / 2**20 for n in total[:4]] + total[4:]))
            except psutil.Error:
                pass
            sleep(.02)
        listener.join()
        if process.returncode or len(events) != 3:
            raise RuntimeError("Desktop probe did not complete")
    stable = [s for t, s in samples if 1 <= t - max(events.values()) <= 1.8]
    if not stable:
        raise RuntimeError("Missing settled samples")
    row = {k: round(v, 3) for k, v in events.items()}
    for i, name in enumerate(("tree_rss", "tree_private", "app_rss", "app_private", "app_processes")):
        row[name + "_peak"] = round(max(s[i] for t, s in samples), 1)
        row[name + "_settled"] = round(median(s[i] for s in stable), 1)
    row["sample_ms"] = round(median(b[0] - a[0] for a, b in zip(samples, samples[1:])) * 1000, 1)
    print("rust" if native else "python", json.dumps(row), flush=True)
    return row


if __name__ == "__main__":
    if "--python-probe" in sys.argv:
        legacy_probe()
    else:
        results = {False: [], True: []}
        for i in range(int(sys.argv[1]) if len(sys.argv) > 1 else 3):
            for native in (False, True):
                results[native].append(measure(native))
        for native, rows in results.items():
            print("median", "rust" if native else "python", json.dumps(
                {k: median(r[k] for r in rows) for k in rows[0]}))
