"""Replace a subscription snapshot without dropping manually imported nodes."""
import secrets
import time
from urllib.parse import urlsplit

from .diagnostics import redact


def _number(value):
    """Counters and Unix seconds from older profiles may be stored as text."""
    try:
        n = int(value)
    except (ValueError, TypeError, OverflowError):
        return 0
    return n if 0 < n <= 253402300799 else 0  # Through year 9999.


def _history(sub):
    events = sub.get("history")
    if not isinstance(events, list):
        return []
    return [row for row in events[-5:] if isinstance(row, dict)]


def _diff(row):
    return {key: _number(row.get(key)) for key in ("added", "removed", "updated")}


def parse_group(sub):
    # The parser includes the original group name in the node ID. A display
    # rename must not change selected_node_id, relay roles or probe history.
    return sub.get("id_group") or sub.get("name") or "Imported"


def _record_result(sub, diff, error):
    now = int(time.time())
    history = _history(sub)
    history.append({"ts": now, **diff, "error": error})
    sub.update(history=history[-5:], last_error=error, last_attempt=now,
               refresh_seq=_number(sub.get("refresh_seq")) + 1)
    if not error:
        sub.update(updated_at=now, last_diff=diff)


def record_error(sub, message):
    _record_result(sub, dict(added=0, updated=0, removed=0), message)


def refresh_due(sub, hours, now):
    updated = _number(sub.get("updated_at"))
    if hours <= 0 or (updated and 0 <= now - updated < hours * 3600):
        return False
    failures = 0
    for event in reversed(_history(sub)):
        if not event.get("error"):
            break
        failures += 1
    attempted = _number(sub.get("last_attempt"))
    if failures and attempted:
        retry = min(3600, 300 * 2 ** min(4, failures - 1))
        if 0 <= now - attempted < retry:
            return False
    return True


def public_subscription(sub):
    """Only UI metadata. The provider may put a token in the URL path itself."""
    try:
        parsed = urlsplit(sub.get("url") or "")
        domain = parsed.hostname or ""
        if ":" in domain:
            domain = "[" + domain + "]"
        if parsed.port:
            domain += f":{parsed.port}"
        origin = f"{parsed.scheme}://{domain}" if domain and parsed.scheme in {"http", "https"} else ""
    except (TypeError, ValueError):
        origin = ""
    # Older builds saved unfiltered network exceptions, including full URLs.
    history = [
        {"ts": ts, **_diff(row), "failed": bool(row.get("error"))}
        for row in _history(sub) if (ts := _number(row.get("ts")))
    ]
    error = sub.get("last_error", "")
    if error:
        error = (redact(error)[:200] if isinstance(error, str) and _number(sub.get("refresh_seq"))
                 else "Не удалось обновить подписку")
    diff = sub.get("last_diff")
    return dict(name=sub.get("name", ""), origin=origin, count=_number(sub.get("count")),
                updated_at=_number(sub.get("updated_at")), last_diff=_diff(diff) if isinstance(diff, dict) else None,
                last_error=error, history=history)


def sync_nodes(nodes, sub, parsed):
    if not parsed:
        raise ValueError("Подписка пуста или формат не распознан. Старые серверы сохранены.")
    source = sub.get("source_id") or secrets.token_hex(12)
    group = sub.get("name") or "Imported"
    fresh = {n["id"]: dict(n, source_id=source, group=group) for n in parsed}
    merged = []
    removed = 0
    updated = 0
    for old in nodes:
        key = old["id"]
        # Older versions didn't persist ownership. Adopt only matching records.
        if old.get("source_id") != source and not (
            "source_id" not in old and old.get("group") == group and key in fresh
        ):
            merged.append(old)
            continue
        new = fresh.pop(key, None)
        if new:
            if old.get("engine") == "xray" and new.get("outbound_xr"):
                new["engine"] = "xray"
            elif old.get("engine") == "sing-box" and new.get("supports_singbox", True):
                new["engine"] = "sing-box"
            if old.get("role") in ("auto", "relay", "exit"):
                new["role"] = old["role"]
            merged.append(new)
            updated += int(new != old)
        else:
            removed += 1
    occupied = {n["id"] for n in merged}
    added = [n for key, n in fresh.items() if key not in occupied]
    nodes[:] = merged + added
    diff = {"added": len(added), "removed": removed, "updated": updated}
    sub.update(source_id=source, count=sum(n.get("source_id") == source for n in nodes))
    _record_result(sub, diff, "")
    return len(added)
