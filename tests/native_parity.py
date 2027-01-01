"""Reference side of the opt-in parity test. Only anonymous counters go to stdout."""
from collections import Counter
from hashlib import blake2s
import json
import sys

from session_vault.vault import Vault


def fingerprint(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    return blake2s(value, digest_size=10).hexdigest()


def compare():
    vault = Vault()
    vault.scan()
    reference = json.load(sys.stdin)
    diff = Counter()
    compared = changed = 0
    for key, session in vault.records.items():
        if key not in reference:
            diff["python_only"] += 1
            continue
        native = reference.pop(key)
        if session.revision != native["source"]:
            changed += 1
            continue
        compared += 1
        fields = dict(index=session.index, events=list(session.events))
        for local in (False, True):
            data = vault.detail(key, local=local)
            scope = "local" if local else "share"
            for field, value in data.items():
                if field == "row":
                    for name, item in value.items():
                        fields[scope + "." + name] = item
                else:
                    fields[scope + "." + field] = value
        for name, value in fields.items():
            if native.get(name) != fingerprint(value):
                diff[name] += 1
    if reference:
        diff["rust_only"] = len(reference)
    print("compared", compared, "different_version", changed, "mismatches", dict(diff), flush=True)
    return 0 if compared and not diff else 1


if __name__ == "__main__":
    sys.exit(compare())
