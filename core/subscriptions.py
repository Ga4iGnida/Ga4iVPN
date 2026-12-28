"""Replace a subscription snapshot without dropping manually imported nodes."""
import secrets
import time
from urllib.parse import urlsplit


def parse_group(sub):
    # The parser includes the original group name in the node ID. A display
    # rename must not change selected_node_id, relay roles or probe history.
    return sub.get("id_group") or sub.get("name") or "Imported"


def _record_result(sub, diff, error):
    now = int(time.time())
    history = list(sub.get("history") or [])
    history.append({"ts": now, **diff, "error": error})
    sub.update(history=history[-5:], last_error=error, last_attempt=now,
               refresh_seq=sub.get("refresh_seq", 0) + 1)
    if not error:
        sub.update(updated_at=now, last_diff=diff)


def record_error(sub, message):
    _record_result(sub, dict(added=0, updated=0, removed=0), message)


def refresh_due(sub, hours, now):
    if hours <= 0 or now - float(sub.get("updated_at") or 0) < hours * 3600:
        return False
    failures = 0
    for event in reversed(sub.get("history") or []):
        if not event.get("error"):
            break
        failures += 1
    if failures and sub.get("last_attempt"):
        retry = min(3600, 300 * 2 ** min(4, failures - 1))
        if now - float(sub.get("last_attempt") or 0) < retry:
            return False
    return True


def public_subscription(sub):
    """Only UI metadata. The provider may put a token in the URL path itself."""
    try:
        parsed = urlsplit(sub["url"])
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
        {**{k: row.get(k, 0) for k in ("ts", "added", "removed", "updated")}, "failed": bool(row.get("error"))}
        for row in (sub.get("history") or [])[-5:] if isinstance(row, dict)
    ]
    error = sub.get("last_error", "")
    if error and not sub.get("refresh_seq"):
        error = "Не удалось обновить подписку"
    return dict(name=sub.get("name", ""), origin=origin, count=sub.get("count", 0),
                updated_at=sub.get("updated_at", 0), last_diff=sub.get("last_diff"),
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
