"""Limit retained text and remove recognizable credentials before local matching."""
from collections import deque
import re

# Exclude the entire line before indexing or projecting local evidence.
_SENSITIVE = re.compile(
    r"""(?ix)
    \b(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key)["']?\s*[:=]
    | \bbearer\s+\S+
    | --(?:api[_-]?key|access[_-]?token|password|token|secret)(?:\s+|=|$)
    | (?:api[_-]?key|access[_-]?key|private[_-]?key|password|passwd|secret|token|密钥|密码)
      ["'\x60]?\s*(?:[:=：]|\s+is\s+)
    | (?<![a-z0-9])(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|AIza)[a-z0-9_-]{8,}
    | \beyJ[a-z0-9_-]{8,}\.[a-z0-9_-]+\.[a-z0-9_-]+
    | ://[^\s/@:]+:[^\s/@]+@
    """)
_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.I)
_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----", re.I)


def clean(value):
    if not isinstance(value, str):
        return ""
    private = continuation = False
    kept = []
    for line in value.splitlines():
        if _BEGIN.search(line):
            private = True
        if private:
            if _END.search(line):
                private = False
            continuation = False
            continue
        if _END.search(line):
            # The beginning of a clipped block may be outside this message.
            kept.clear()
            continue
        if continuation or _SENSITIVE.search(line):
            continuation = not line.strip() or line.rstrip().endswith((":", "：", "=", "\\", "\x60", "^"))
        else:
            kept.append(line)
    return "\n".join(kept).strip().encode("utf-8", "replace").decode()


def searchable(value):
    return clean(value).casefold()


class SearchBuffer:
    """Retain a prefix and a rolling suffix. The counters still cover the full stream."""
    BUDGET = 2 * 1024**2
    PREFIX = 512 * 1024

    def __init__(self):
        self.head = bytearray()
        self.parts = deque()
        self.length = 0
        self.limited = False

    def append(self, text):
        data = text.encode("utf-8", "replace") + b"\n"
        cut = min(len(data), self.PREFIX - len(self.head))
        self.head.extend(data[:cut])
        if cut == len(data):
            return
        self.parts.append(data[cut:])
        self.length += len(data)-cut
        # Reserve a separator so a cut cannot create an artificial match.
        capacity = self.BUDGET - self.PREFIX - 1
        while self.length > capacity:
            self.limited = True
            first = self.parts.popleft()
            excess = self.length - capacity
            self.length -= min(excess, len(first))
            if len(first) > excess:
                self.parts.appendleft(memoryview(first)[excess:])
        if len(self.parts) > 1024:
            self.parts = deque([b"".join(self.parts)])

    def freeze(self):
        return bytes(self.head) + (b"\n" if self.limited else b"") + b"".join(self.parts)
