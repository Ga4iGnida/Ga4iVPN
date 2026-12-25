"""Replace a subscription snapshot without dropping manually imported nodes."""
import secrets
import time


def sync_nodes(nodes, sub, parsed):
    if not parsed:
        raise ValueError("Подписка пуста или формат не распознан. Старые серверы сохранены.")
    source = sub.get("source_id") or secrets.token_hex(12)
    fresh = {n["id"]: dict(n, source_id=source, group=sub["name"]) for n in parsed}
    merged = []
    for old in nodes:
        key = old["id"]
        # Older versions didn't persist ownership. Adopt only matching records.
        if old.get("source_id") != source and not (
            "source_id" not in old and old.get("group") == sub["name"] and key in fresh
        ):
            merged.append(old)
            continue
        new = fresh.pop(key, None)
        if new:
            if old.get("engine") == "xray" and new.get("outbound_xr"):
                new["engine"] = "xray"
            elif old.get("engine") == "sing-box" and new.get("supports_singbox", True):
                new["engine"] = "sing-box"
            merged.append(new)
    occupied = {n["id"] for n in merged}
    added = [n for key, n in fresh.items() if key not in occupied]
    nodes[:] = merged + added
    sub.update(source_id=source, count=len(set(n["id"] for n in parsed)), updated_at=int(time.time()))
    return len(added)
