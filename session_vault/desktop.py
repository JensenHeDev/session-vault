"""Private WebView2 window. No native methods are exposed to the page."""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from .local import directory


@contextmanager
def private_profile(state):
    # Validate the destination before tempfile or WebView2 can write a probe.
    parent = directory(os.environ.get("TEMP") or os.environ.get("TMP") or "")
    prefix = "session-vault-" + secrets.token_hex(12)
    state.isolated(parent / prefix)
    with TemporaryDirectory(prefix=prefix, dir=parent, ignore_cleanup_errors=True) as profile:
        state.isolated(Path(profile))
        previous = os.environ.get("WEBVIEW2_USER_DATA_FOLDER")
        os.environ["WEBVIEW2_USER_DATA_FOLDER"] = profile
        try:
            yield profile
        finally:
            if previous is None:
                os.environ.pop("WEBVIEW2_USER_DATA_FOLDER", None)
            else:
                os.environ["WEBVIEW2_USER_DATA_FOLDER"] = previous


def launch(url, on_ready=None, *, state):
    import webview

    logging.getLogger("pywebview").disabled = True
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    window = webview.create_window("Session Vault", url, width=1400, height=900,
                                   min_size=(900, 620), background_color="#101719",
                                   text_select=True)
    with private_profile(state) as profile:
        webview.start(on_ready, window, gui="edgechromium", private_mode=True,
                      storage_path=profile, debug=False, icon=str(Path(__file__).with_name("mark.ico")))
