from __future__ import annotations

import threading
import time
from typing import Any, Callable

import requests

from core.diagnostics import redact as _redact
from core.migrate import extract_from_client, extract_from_text, merge_split_tun
from core.parsers import fetch_subscription, parse_text_or_config
from core.rpc import sanitize_node
from core.store import Store
from core.subscriptions import (
    parse_group,
    public_subscription,
    record_error,
    refresh_due,
    sync_nodes,
)
from core.supervisor import SESSION_CHANGED, Supervisor


class CatalogActions:
    """One catalog per daemon. All writes and revision reads share the supervisor lock."""

    def __init__(self, store: Store, supervisor: Supervisor, guardian: Callable[[], dict[str, str]]):
        self.store = store
        self.supervisor = supervisor
        self.guardian = guardian
        self.revision = 0
        self._refresh_lock = threading.Lock()
        self.fetch = fetch_subscription
        self.extract_text = extract_from_text

    def save_catalog(self, nodes, subs=None, *, split_tun=None):
        """Advance the UI revision only after a successful write under self.supervisor.lock."""
        if subs is None:
            self.store.save_nodes(nodes)
        else:
            self.store.save_catalog(nodes, subs, split_tun=split_tun)
        self.revision += 1

    def reconcile(self, nodes: list[dict[str, Any]]) -> None:
        """Prune orphaned probe history/stats and handle active node/relay removal after subscription refresh.
        Caller must hold self.supervisor.lock.
        """
        self.supervisor._cancel_scan()
        valid_ids = {n["id"] for n in nodes}
        if self.supervisor._selected_node_id not in valid_ids:
            self.supervisor._selected_node_id = None
        self.supervisor.last_probe_map = {k: v for k, v in self.supervisor.last_probe_map.items() if k in valid_ids}
        self.supervisor.probe_history = {k: v for k, v in self.supervisor.probe_history.items() if k in valid_ids}
        self.supervisor.probe_stats = {k: v for k, v in self.supervisor.probe_stats.items() if k in valid_ids}

        settings = self.store.get_settings()
        rr = dict(settings.get("ru_relay") or {})
        relay_id = rr.get("relay_node_id")
        relay_removed = bool(relay_id and relay_id not in valid_ids)
        if relay_removed:
            rr["relay_node_id"] = None
            self.store.save_settings({"ru_relay": rr})
            if settings.get("routing_profile") == "ru_relay":
                self.supervisor._log("Selected RU Relay was removed by subscription refresh; stopping tunnel (fail-closed).")
                self.supervisor.stop(unexpected=True)
                if self.supervisor.active_node_id not in valid_ids:
                    self.supervisor.active_node_id = None
                self.supervisor._chain_error = "Выбранный RU Relay удалён обновлением подписки"
                self.supervisor._relay_status = "error"
                self.supervisor._save_state(connected=False, node_id=self.supervisor.active_node_id, engine=None)
                self.supervisor._emit_status()
                return

        if self.supervisor.active_node_id and self.supervisor.active_node_id not in valid_ids:
            was_running = self.supervisor.is_running()
            if was_running or self.supervisor._should_be_connected:
                self.supervisor._log("Active node was removed by subscription refresh; stopping tunnel.")
                self.supervisor.stop(unexpected=True)
            self.supervisor.active_node_id = None
            self.supervisor._save_state(connected=False, node_id=None, engine=None)
            if was_running and (self.store.get_settings().get("auto_switch") or {}).get("enabled") and nodes:
                self.supervisor.trigger_balancer(connect_if_idle=True, source="recovery")
        else:
            self.supervisor._save_state(connected=self.supervisor.is_running(), node_id=self.supervisor.active_node_id, engine=self.supervisor.active_engine)

    def subscriptions(self, subs=None):
        return [public_subscription(sub) for sub in (self.store.get_subs() if subs is None else subs)]

    @staticmethod
    def subscription_error(exc):
        # requests exceptions frequently contain the complete private subscription URL.
        if isinstance(exc, requests.Timeout):
            return "Сервер подписки не ответил вовремя"
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            return f"Ошибка сервера подписки HTTP {exc.response.status_code}"
        if isinstance(exc, requests.RequestException):
            return "Не удалось связаться с сервером подписки"
        if isinstance(exc, ValueError):
            return _redact(str(exc))[:200] or "Неверные данные подписки"
        return "Не удалось обновить подписку"

    def scheduled_hold(self):
        # A provider removing the active server or relay forces a disconnect.
        return self.supervisor._stop_watchdog.is_set() or (self.supervisor.is_running() and bool(self.guardian()["reason"]))

    def conflict(self, nodes, expected):
        """Recheck a potentially disruptive provider response under self.supervisor.lock."""
        if not self.supervisor.is_running():
            return None
        kept = {n["id"] for n in nodes}
        if all(not key or key in kept for key in (self.supervisor.active_node_id, self.supervisor._active_relay_id)):
            return None
        if self.supervisor.session_changed(expected):
            return SESSION_CHANGED
        guardian = self.guardian()
        if guardian.get("reason") and not guardian.get("game"):
            return {"ok": False, "conflict": True, "error":
                    "Не удалось проверить запущенные игры. Прежний список серверов сохранён, повторите позже."}
        if guardian.get("game") and guardian["game"] != (expected or {}).get("game"):
            return {"ok": False, "conflict": True, "error": (
                "Провайдер удалил активный сервер или RU Relay. Чтобы сохранить соединение, "
                "оставили прежний список. Повторите после выхода из игры или подтвердите обновление вручную.")}
        return None

    def refresh_subscriptions(self, targets, *, scheduled=False, expected=None):
        if not self._refresh_lock.acquire(blocking=False):
            return {"ok": False, "error": "Подписки уже обновляются"}
        try:
            session_id = self.supervisor._session_id
            if scheduled and self.scheduled_hold():
                return None
            fetched = []
            for sub in targets:
                if self.supervisor._stop_watchdog.is_set() or (scheduled and session_id != self.supervisor._session_id):
                    return None
                try:
                    _, parsed = self.fetch(sub["url"], group=parse_group(sub))
                    fetched.append((sub, parsed, ""))
                except Exception as exc:
                    fetched.append((sub, [], self.subscription_error(exc)))
            with self.supervisor.lock:
                if self.supervisor._stop_watchdog.is_set() or (scheduled and (session_id != self.supervisor._session_id or self.scheduled_hold())):
                    return None
                subs = self.store.get_subs()
                by_url = {s["url"]: s for s in subs}
                nodes = self.store.get_nodes()
                totals = {"added": 0, "removed": 0, "updated": 0}
                successes, errors = 0, []
                for snapshot, parsed, error in fetched:
                    target = by_url.get(snapshot["url"])
                    # Discard stale responses after a rename, deletion, or newer reimport.
                    if target != snapshot:
                        continue
                    if scheduled:
                        hours = int(self.store.get_settings().get("sub_refresh_hours") or 0)
                        if not refresh_due(target, hours, time.time()):
                            continue
                    if not error:
                        try:
                            sync_nodes(nodes, target, parsed)
                        except ValueError as exc:
                            error = self.subscription_error(exc)
                    if error:
                        record_error(target, error)
                        errors.append(f"{target.get('name') or 'Imported'} · {error}")
                        continue
                    successes += 1
                    for key in totals:
                        totals[key] += target["last_diff"][key]
                if not successes and not errors:
                    return {"ok": False, "error": "Список подписок изменился во время проверки"}
                if totals["removed"] and not scheduled and (conflict := self.conflict(nodes, expected)):
                    return dict(conflict)
                self.save_catalog(nodes, subs)
                if any(totals.values()):
                    self.supervisor.sb_tag_map = {}
                    self.reconcile(nodes)
                result = {"ok": bool(successes), **totals, "errors": errors, "catalog_revision": self.revision}
                if not successes:
                    result["error"] = "; ".join(errors[:3])
                if scheduled:
                    self.supervisor._log(f"Подписки · обновлено {successes}, ошибок {len(errors)} · "
                             f"+{totals['added']} −{totals['removed']} ~{totals['updated']}")
                return result
        finally:
            self._refresh_lock.release()

    def scheduled_refresh(self) -> None:
        hours = int(self.store.get_settings().get("sub_refresh_hours") or 0)
        if hours <= 0:
            return
        now = time.time()
        due = [s for s in self.store.get_subs() if refresh_due(s, hours, now)]
        if due:
            self.refresh_subscriptions(due, scheduled=True)

    def nodes(self) -> list[dict[str, Any]]:
        settings = self.store.get_settings()
        profile = settings.get("routing_profile")
        relay = (settings.get("ru_relay") or {}).get("relay_node_id")
        return [sanitize_node(n, self.supervisor.probe_for_route(n["id"], profile, relay)) for n in self.store.get_nodes()]

    def set_engine(self, body):
        nid = str(body.get("node_id") or "")
        eng = str(body.get("engine") or "")
        if eng not in ("sing-box", "xray"):
            return (400, {"ok": False, "error": "Неверный движок"})
        with self.supervisor.lock:
            nodes = self.store.get_nodes()
            target = next((n for n in nodes if n["id"] == nid), None)
            if not target:
                return (404, {"ok": False, "error": "Нода не найдена"})
            if eng == "xray" and not target.get("outbound_xr"):
                return (400, {"ok": False, "error": f"{(target.get('protocol') or 'протокол').upper()} не поддерживается Xray — только sing-box"})
            if eng == "sing-box" and not target.get("supports_singbox", True):
                return (400, {"ok": False, "error": "Эта нода требует Xray (постквантовый REALITY)"})
            self.supervisor._cancel_scan()
            target["engine"] = eng
            self.save_catalog(nodes)
            self.supervisor.sb_tag_map = {}
            return (200, {"ok": True, "nodes": self.nodes()})

    def set_role(self, body):
        nid = str(body.get("node_id") or "")
        role = str(body.get("role") or "auto")
        if role not in ("auto", "relay", "exit"):
            return (400, {"ok": False, "error": "Неверная роль (auto, relay, exit)"})
        with self.supervisor.lock:
            nodes = self.store.get_nodes()
            target = next((n for n in nodes if n["id"] == nid), None)
            if not target:
                return (404, {"ok": False, "error": "Нода не найдена"})
            self.supervisor._cancel_scan()
            target["role"] = role
            self.save_catalog(nodes)
            return (200, {"ok": True, "nodes": self.nodes()})

    def delete_node(self, body):
        nid = str(body.get("node_id") or "")
        with self.supervisor.lock:
            if self.supervisor.session_changed(body.get("expected")):
                return (409, SESSION_CHANGED)
            current = self.store.get_nodes()
            nodes = [n for n in current if n["id"] != nid]
            if len(nodes) == len(current):
                return (404, {"ok": False, "error": "Сервер уже удалён"})
            self.save_catalog(nodes)
            self.reconcile(nodes)
            self.supervisor.sb_tag_map = {}
            return (200, {"ok": True, "nodes": self.nodes(), "status": self.supervisor.get_status()})

    def rename_group(self, body):
        old_name = str(body.get("old_name") or "").strip()
        new_name = str(body.get("new_name") or "").strip()
        if not old_name or not new_name:
            return (400, {"ok": False, "error": "Укажи старое и новое название группы"})
        with self.supervisor.lock:
            nodes = self.store.get_nodes()
            subs = self.store.get_subs()
            if old_name != new_name and (
                any((n.get("group") or "Imported") == new_name for n in nodes)
                or any(s.get("name") == new_name for s in subs)
            ):
                return (400, {"ok": False, "error": f"Группа «{new_name}» уже существует"})
            changed = 0
            for n in nodes:
                if (n.get("group") or "Imported") == old_name:
                    n["group"] = new_name
                    changed += 1
            if not changed:
                return (404, {"ok": False, "error": "Группа не найдена"})
            for s in subs:
                if s.get("name") == old_name:
                    s.setdefault("id_group", old_name)
                    s["name"] = new_name
            self.save_catalog(nodes, subs)
            return (200, {"ok": True, "changed": changed, "nodes": self.nodes(), "subs": self.subscriptions(subs)})

    def delete_group(self, body):
        gname = str(body.get("name") or "").strip()
        if not gname:
            return (400, {"ok": False, "error": "Укажи название группы"})
        with self.supervisor.lock:
            nodes = self.store.get_nodes()
            if self.supervisor.session_changed(body.get("expected")):
                return (409, SESSION_CHANGED)
            removed_ids = {n["id"] for n in nodes if (n.get("group") or "Imported") == gname}
            expected = body.get("expected_ids")
            if expected is not None and (not isinstance(expected, list) or
                    not all(isinstance(item, str) for item in expected) or set(expected) != removed_ids):
                return (409, {"ok": False, "conflict": True,
                                             "error": "Состав группы изменился. Проверьте список серверов."})
            kept = [n for n in nodes if n["id"] not in removed_ids]
            removed = len(removed_ids)
            if not removed:
                return (404, {"ok": False, "error": "Группа не найдена"})
            subs = [s for s in self.store.get_subs() if s.get("name") != gname]
            self.save_catalog(kept, subs)
            self.supervisor.sb_tag_map = {}
            self.reconcile(kept)
            return (200, {"ok": True, "removed": removed, "nodes": self.nodes(), "subs": self.subscriptions(subs), "status": self.supervisor.get_status()})

    def refresh(self, body, path):
        targets = self.store.get_subs()
        if path == "/api/group/refresh":
            gname = str(body.get("name") or "").strip()
            targets = [s for s in targets if s.get("name") == gname]
        if not targets:
            return (400, {"ok": False, "error": "Нет подписок для обновления"})
        result = self.refresh_subscriptions(targets, expected=body.get("expected"))
        if result is None:
            return (503, {"ok": False, "error": "Служба завершает работу"})
        with self.supervisor.lock:
            result.update(nodes=self.nodes(), subs=self.subscriptions(), status=self.supervisor.get_status())
        return (409 if result.get("conflict") else 200 if result["ok"] else 400, result)

    def import_nodes(self, body):
        raw_text = str(body.get("text") or "").strip()
        group_name = str(body.get("group") or "").strip()
        if not raw_text:
            return (400, {"ok": False, "error": "Вставь ссылку, подписку или JSON"})
        try:
            if raw_text.lower().startswith(("http://", "https://")) and "\n" not in raw_text:
                cur_subs = self.store.get_subs()
                existing_sub = next((s for s in cur_subs if s["url"] == raw_text), None)
                group_label, parsed = self.fetch(
                    raw_text,
                    group=parse_group(existing_sub) if existing_sub else group_name or None,
                )
                with self.supervisor.lock:
                    subs = self.store.get_subs()
                    target = next((s for s in subs if s["url"] == raw_text), None)
                    if target != existing_sub:
                        return (409, {"ok": False, "error": "Подписка уже изменилась. Повторите импорт."})
                    if target is None:
                        target = {"url": raw_text, "name": group_label}
                        subs.append(target)
                    nodes = self.store.get_nodes()
                    added = sync_nodes(nodes, target, parsed)
                    if target["last_diff"]["removed"] and (conflict := self.conflict(nodes, body.get("expected"))):
                        return (409, conflict)
                    self.save_catalog(nodes, subs)
                    if any(target["last_diff"].values()):
                        self.supervisor.sb_tag_map = {}
                        self.reconcile(nodes)
                    return (200,
                        {
                            "ok": True,
                            "added": added,
                            "total_parsed": len(parsed),
                            "group": target["name"],
                            "nodes": self.nodes(),
                            "subs": self.subscriptions(subs),
                            "status": self.supervisor.get_status(),
                        },
                    )
            group_label = group_name or "Свои ссылки"
            parsed = parse_text_or_config(raw_text, group=group_label)
            if not parsed:
                return (400, {"ok": False, "error": "Формат не распознан (vless/vmess/trojan/tuic/hy2/ss, base64, Clash YAML, sing-box/Xray JSON)"})
        except Exception as exc:
            reason = self.subscription_error(exc) if raw_text.lower().startswith(("http://", "https://")) else _redact(str(exc))
            return (400, {"ok": False, "error": f"Ошибка импорта: {reason}"})

        with self.supervisor.lock:
            nodes = self.store.get_nodes()
            existing = {n["id"] for n in nodes}
            added = 0
            for n in parsed:
                if n["id"] not in existing:
                    existing.add(n["id"])
                    nodes.append(dict(n, source_id="manual"))
                    added += 1
            if added:
                self.save_catalog(nodes)
            return (200,
                {
                    "ok": True,
                    "added": added,
                    "total_parsed": len(parsed),
                    "group": group_label,
                    "nodes": self.nodes(),
                    "subs": self.subscriptions(),
                },
            )

    def import_client(self, body):
        client_id = str(body.get("client") or "").strip().lower()
        raw_text = str(body.get("text") or "")
        label = str(body.get("group") or "").strip()
        try:
            if client_id:
                extracted = extract_from_client(client_id)
            elif raw_text.strip():
                extracted = self.extract_text(raw_text, group=label or "Импорт")
                extracted["group"] = label or "Импорт"
            else:
                return (400, {"ok": False, "error": "Укажи клиент или выбери файл конфигурации"})
        except Exception as exc:
            return (400, {"ok": False, "error": str(exc)})

        group_label = extracted["group"]
        subs_added = 0
        nodes_added = 0
        rules_added = 0
        errors: list[str] = []
        existing_subs = {s["url"]: s for s in self.store.get_subs()}
        fetched = []
        for surl in dict.fromkeys(extracted["subs"]):
            try:
                current = existing_subs.get(surl)
                _, parsed = self.fetch(surl, group=parse_group(current) if current else group_label)
                fetched.append((surl, parsed))
            except Exception as exc:
                errors.append(self.subscription_error(exc))

        with self.supervisor.lock:
            # Check all imported rules before persisting a partial server catalog.
            old_split = self.store.get_split_tun()
            split_merged, rules_added = merge_split_tun(old_split, extracted["rules"])
            if rules_added:
                try:
                    split_merged = self.store.normalize_split_tun(split_merged)
                except ValueError as exc:
                    return (400, {"ok": False, "error": str(exc)})
                rules_added = sum(len(split_merged[key]) - len(old_split[key]) for key in old_split
                                  if isinstance(old_split[key], list))
            subs = self.store.get_subs()
            nodes = self.store.get_nodes()
            previous_nodes = list(nodes)
            for surl, parsed in fetched:
                target = next((s for s in subs if s.get("url") == surl), None)
                if target != existing_subs.get(surl):
                    errors.append("Подписка изменилась во время импорта")
                    continue
                candidate = target or {"url": surl, "name": group_label}
                try:
                    nodes_added += sync_nodes(nodes, candidate, parsed)
                except ValueError as exc:
                    errors.append(self.subscription_error(exc))
                    continue
                if not target:
                    subs.append(candidate)
                    subs_added += 1
            existing_ids = {n["id"] for n in nodes}
            for n in extracted["nodes"]:
                if n["id"] not in existing_ids:
                    existing_ids.add(n["id"])
                    nodes.append(dict(n, source_id="manual"))
                    nodes_added += 1
            if fetched and (conflict := self.conflict(nodes, body.get("expected"))):
                return (409, conflict)
            self.save_catalog(nodes, subs, split_tun=split_merged if rules_added else None)
            if rules_added and self.supervisor.is_running() and self.supervisor.split_affects_active(old_split, split_merged):
                # Import never bounces the active connection just to apply new rules.
                self.supervisor.split_pending = True
            if nodes != previous_nodes:
                self.supervisor.sb_tag_map = {}
                self.reconcile(nodes)
            return (200,
                {
                    "ok": True,
                    "group": group_label,
                    "subs_added": subs_added,
                    "nodes_added": nodes_added,
                    "rules_added": rules_added,
                    "errors": errors[:3],
                    "nodes": self.nodes(),
                    "subs": self.subscriptions(subs),
                    "split_tun": split_merged,
                    "status": self.supervisor.get_status(),
                },
            )
