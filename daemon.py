"""Ga4iVPN Controller Daemon Microservice (127.0.0.1:17777).
Headless controller managing sing-box.exe / xray.exe single-TUN lifecycle,
nodes, subscriptions, split-tun, auto-switch, and auto-probing via probe_service.py.
Closing GUI or tray NEVER stops this daemon or the active VPN!
"""
from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, urlparse

from core.parsers import fetch_subscription, parse_text_or_config
from core.platform import harden_data_dir, is_admin
from core.rpc import (
    DAEMON_HOST,
    DAEMON_PORT,
    PROBE_URL,
    ExclusiveThreadingHTTPServer,
    api_request,
    auth_ok,
    get_or_create_token,
    is_service_up,
    read_json_body,
    sanitize_node,
    send_json,
)
from core.store import COUNTRY_PRESETS, DATA_DIR, Store
from core.subscriptions import sync_nodes
from core.supervisor import Supervisor
from core.updates import check_for_update, get_current_version

TOKEN = get_or_create_token()
STORE = Store()
SUP = Supervisor(STORE)
_AUTO_PROBE_LOCK = threading.Lock()


def _merge_probes(results: dict[str, dict[str, Any]], *, keep_services_on_quick: bool = True) -> None:
    with SUP.lock:
        updated = dict(SUP.last_probe_map)
        for nid, res in results.items():
            prev = updated.get(nid, {})
            merged = dict(res)
            if keep_services_on_quick and not res.get("services") and prev.get("services"):
                merged["services"] = prev["services"]
            if res.get("perf_ok") is None:
                for key in ("speed_mbps", "ttfb_ms", "perf_ok", "perf_reason"):
                    if key in prev:
                        merged[key] = prev[key]
            updated[nid] = merged
        SUP.last_probe_map = updated
        SUP._save_state(connected=SUP.is_running(), node_id=SUP.active_node_id, engine=SUP.active_engine)


def run_probe_via_service(node_ids: list[str] | None, *, full_services: bool, perf_check: bool = False) -> dict[str, Any]:
    # Strict microservice boundary: never execute probes inside the elevated daemon.
    if not is_service_up(PROBE_URL, timeout=1.0):
        return {"ok": False, "results": {}, "via": "probe_service", "error": "Служба замеров недоступна (127.0.0.1:17778)"}
    resp = api_request(
        PROBE_URL,
        "POST",
        "/probe",
        {"node_ids": node_ids, "full_services": full_services, "perf_check": perf_check},
        timeout=120.0,
    )
    if resp.get("ok"):
        results = resp.get("results") or {}
        _merge_probes(results, keep_services_on_quick=not full_services)
        return {"ok": True, "results": results, "via": "probe_service"}
    return {
        "ok": False,
        "results": {},
        "via": "probe_service",
        "error": resp.get("error") or "Ошибка службы замеров",
    }


def _trigger_auto_probe(node_id: str) -> None:
    def _worker() -> None:
        if not _AUTO_PROBE_LOCK.acquire(blocking=False):
            return
        try:
            # Pause so newly connected core finishes stabilizing routes before check
            time.sleep(1.5)
            if not SUP.is_running() or SUP.active_node_id != node_id:
                return
            auto = STORE.get_settings()["auto_switch"]
            last = SUP.last_probe_map.get(node_id, {})
            fresh = time.time() - last.get("checked_at", 0) < 30
            perf = bool(auto.get("perf_check", True)) and not (fresh and last.get("perf_ok"))
            if fresh and last.get("services") and not perf:
                return
            res = run_probe_via_service([node_id], full_services=True, perf_check=perf)
            if res.get("ok"):
                p = (res.get("results") or {}).get(node_id, {})
                SUP._log(f"Auto-probe done: {p.get('summary', 'OK')}")
            elif res.get("error"):
                SUP._log(f"Auto-probe skipped: {res['error']}")
        except Exception as exc:
            SUP._log(f"Auto-probe error: {exc}")
        finally:
            _AUTO_PROBE_LOCK.release()

    threading.Thread(target=_worker, daemon=True).start()


# Wire supervisor hook so EVERY connect/switch (UI, tray, CLI, auto-switch) triggers auto-probe
SUP.on_connected_hook = _trigger_auto_probe
SUP.external_probe_fn = lambda node_ids, full_services, perf_check=False: run_probe_via_service(
    node_ids, full_services=full_services, perf_check=perf_check
)


def _sanitized_nodes() -> list[dict[str, Any]]:
    return [sanitize_node(n, SUP.last_probe_map.get(n["id"], {})) for n in STORE.get_nodes()]


def _public_settings() -> dict[str, Any]:
    s = STORE.get_settings()
    return {
        "auto_switch": s.get("auto_switch", {}),
        "ping_timeout_sec": s.get("ping_timeout_sec", 5.0),
        "services": s.get("services", []),
        "sing_box_path": s.get("sing_box_path", ""),
        "xray_path": s.get("xray_path", ""),
        "tun_interface": s.get("tun_interface", "ga4ivpn-tun"),
    }


class DaemonHandler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            return send_json(self, 200, {"ok": True, "service": "ga4ivpn-daemon"})
        if not auth_ok(self.headers.get("Authorization"), TOKEN):
            return send_json(self, 401, {"ok": False, "error": "unauthorized"})

        if path == "/api/prefs":
            return send_json(self, 200, {"ok": True, "prefs": STORE.get_prefs()})

        if path == "/api/bootstrap":
            return send_json(
                self,
                200,
                {
                    "ok": True,
                    "version": get_current_version(),
                    "status": SUP.get_status(),
                    "nodes": _sanitized_nodes(),
                    "subs": STORE.get_subs(),
                    "split_tun": STORE.get_split_tun(),
                    "country_presets": COUNTRY_PRESETS,
                    "settings": _public_settings(),
                    "is_admin": is_admin(),
                    "logs": SUP.get_log_tail(80),
                    "probe_service_up": is_service_up(PROBE_URL, 0.8),
                },
            )
        if path == "/api/status":
            return send_json(
                self,
                200,
                {
                    "ok": True,
                    "status": SUP.get_status(),
                    "probe_service_up": is_service_up(PROBE_URL, 0.8),
                },
            )
        if path == "/api/nodes":
            return send_json(self, 200, {"ok": True, "nodes": _sanitized_nodes()})
        if path == "/api/logs":
            return send_json(self, 200, {"ok": True, "logs": SUP.get_log_tail(150)})
        if path == "/api/update":
            force = parse_qs(urlparse(self.path).query).get("force") == ["1"]
            return send_json(self, 200, check_for_update(force=force))
        send_json(self, 404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not auth_ok(self.headers.get("Authorization"), TOKEN):
            return send_json(self, 401, {"ok": False, "error": "unauthorized"})
        try:
            body = read_json_body(self)
        except ValueError as exc:
            return send_json(self, 400, {"ok": False, "error": str(exc)})

        if path == "/api/prefs":
            try:
                with SUP.lock:
                    STORE.save_prefs(body)
            except ValueError as exc:
                return send_json(self, 400, {"ok": False, "error": str(exc)})
            return send_json(self, 200, {"ok": True})

        if path == "/api/connect":
            nid = body.get("node_id")
            res = SUP.start(nid if isinstance(nid, str) else None)
            return send_json(self, 200, {**res, "nodes": _sanitized_nodes()})

        if path == "/api/disconnect":
            return send_json(self, 200, SUP.stop())

        if path == "/api/toggle":
            nid = body.get("node_id")
            nid_s = nid if isinstance(nid, str) else None
            if SUP.is_running() and (nid_s is None or nid_s == SUP.active_node_id):
                res = SUP.stop()
            else:
                res = SUP.start(nid_s)
            return send_json(self, 200, res)

        if path == "/api/node/engine":
            nid = str(body.get("node_id") or "")
            eng = str(body.get("engine") or "")
            if eng not in ("sing-box", "xray"):
                return send_json(self, 400, {"ok": False, "error": "Неверный движок"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                target = next((n for n in nodes if n["id"] == nid), None)
                if not target:
                    return send_json(self, 404, {"ok": False, "error": "Нода не найдена"})
                if eng == "xray" and not target.get("outbound_xr"):
                    return send_json(self, 400, {"ok": False, "error": f"{target['protocol'].upper()} не поддерживается Xray — только sing-box"})
                if eng == "sing-box" and not target.get("supports_singbox", True):
                    return send_json(self, 400, {"ok": False, "error": "Эта нода требует Xray (постквантовый REALITY)"})
                target["engine"] = eng
                STORE.save_nodes(nodes)
                SUP.sb_tag_map = {}
                return send_json(self, 200, {"ok": True, "nodes": _sanitized_nodes()})

        if path == "/api/node/delete":
            nid = str(body.get("node_id") or "")
            with SUP.lock:
                nodes = [n for n in STORE.get_nodes() if n["id"] != nid]
                STORE.save_nodes(nodes)
                SUP.last_probe_map = {k: v for k, v in SUP.last_probe_map.items() if k != nid}
                SUP.sb_tag_map = {}
                if SUP.active_node_id == nid and SUP.is_running():
                    SUP.stop()
                elif SUP.active_node_id == nid:
                    SUP.active_node_id = None
                    SUP._save_state(connected=False, node_id=None, engine=None)
                else:
                    SUP._save_state(connected=SUP.is_running(), node_id=SUP.active_node_id, engine=SUP.active_engine)
                return send_json(self, 200, {"ok": True, "nodes": _sanitized_nodes(), "status": SUP.get_status()})

        if path == "/api/group/rename":
            old_name = str(body.get("old_name") or "").strip()
            new_name = str(body.get("new_name") or "").strip()
            if not old_name or not new_name:
                return send_json(self, 400, {"ok": False, "error": "Укажи старое и новое название группы"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                subs = STORE.get_subs()
                if old_name != new_name and (
                    any((n.get("group") or "Imported") == new_name for n in nodes)
                    or any(s.get("name") == new_name for s in subs)
                ):
                    return send_json(self, 400, {"ok": False, "error": f"Группа «{new_name}» уже существует"})
                changed = 0
                for n in nodes:
                    if (n.get("group") or "Imported") == old_name:
                        n["group"] = new_name
                        changed += 1
                if not changed:
                    return send_json(self, 404, {"ok": False, "error": "Группа не найдена"})
                STORE.save_nodes(nodes)
                for s in subs:
                    if s.get("name") == old_name:
                        s["name"] = new_name
                STORE.save_subs(subs)
                return send_json(self, 200, {"ok": True, "changed": changed, "nodes": _sanitized_nodes(), "subs": subs})

        if path == "/api/group/delete":
            gname = str(body.get("name") or "").strip()
            if not gname:
                return send_json(self, 400, {"ok": False, "error": "Укажи название группы"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                removed_ids = {n["id"] for n in nodes if (n.get("group") or "Imported") == gname}
                kept = [n for n in nodes if n["id"] not in removed_ids]
                removed = len(removed_ids)
                if not removed:
                    return send_json(self, 404, {"ok": False, "error": "Группа не найдена"})
                STORE.save_nodes(kept)
                subs = [s for s in STORE.get_subs() if s.get("name") != gname]
                STORE.save_subs(subs)
                SUP.last_probe_map = {k: v for k, v in SUP.last_probe_map.items() if k not in removed_ids}
                SUP.sb_tag_map = {}
                if SUP.active_node_id in removed_ids:
                    SUP.stop()
                    SUP.active_node_id = None
                    SUP._save_state(connected=False, node_id=None, engine=None)
                else:
                    SUP._save_state(connected=SUP.is_running(), node_id=SUP.active_node_id, engine=SUP.active_engine)
                return send_json(self, 200, {"ok": True, "removed": removed, "nodes": _sanitized_nodes(), "subs": subs, "status": SUP.get_status()})

        if path == "/api/group/refresh":
            gname = str(body.get("name") or "").strip()
            subs = STORE.get_subs()
            target = next((s for s in subs if s.get("name") == gname), None)
            if not target:
                return send_json(self, 400, {"ok": False, "error": "У этой группы нет привязанной URL-подписки"})
            target_url = target["url"]
            try:
                _, parsed = fetch_subscription(target_url, group=gname)
            except Exception as exc:
                return send_json(self, 400, {"ok": False, "error": f"Ошибка обновления: {exc}"})
            with SUP.lock:
                nodes = STORE.get_nodes()
                subs = STORE.get_subs()
                cur_sub = next((s for s in subs if s.get("url") == target_url), None)
                if not cur_sub:
                    return send_json(self, 404, {"ok": False, "error": "Подписка удалена во время обновления"})
                try:
                    added = sync_nodes(nodes, cur_sub, parsed)
                except Exception as exc:
                    return send_json(self, 400, {"ok": False, "error": f"Ошибка обновления: {exc}"})
                STORE.save_nodes(nodes)
                STORE.save_subs(subs)
                SUP.sb_tag_map = {}
                return send_json(self, 200, {"ok": True, "added": added, "nodes": _sanitized_nodes(), "subs": subs, "status": SUP.get_status()})

        if path == "/api/probe":
            node_ids = body.get("node_ids")
            if node_ids is not None and (
                not isinstance(node_ids, list) or not all(isinstance(i, str) for i in node_ids)
            ):
                return send_json(self, 400, {"ok": False, "error": "node_ids должен быть списком строк"})
            full_services = bool(body.get("full_services", False))
            perf_check = bool(body.get("perf_check", False))
            res = run_probe_via_service(node_ids, full_services=full_services, perf_check=perf_check)
            code = 200 if res.get("ok") else 503
            return send_json(self, code, {**res, "nodes": _sanitized_nodes(), "status": SUP.get_status()})

        if path == "/api/balancer/mode":
            mode = str(body.get("mode") or "fastest")
            enabled = body.get("enabled") if "enabled" in body else None
            trigger = bool(body.get("trigger", False))
            res = SUP.set_balancer_mode(mode, enabled=enabled, trigger=trigger)
            return send_json(self, 200 if res.get("ok") else 400, res)

        if path == "/api/balancer/run":
            connect_if_idle = bool(body.get("connect_if_idle", False))
            return send_json(self, 200, SUP.trigger_balancer(connect_if_idle=connect_if_idle))

        if path == "/api/import":
            raw_text = str(body.get("text") or "").strip()
            group_name = str(body.get("group") or "").strip()
            if not raw_text:
                return send_json(self, 400, {"ok": False, "error": "Вставь ссылку, подписку или JSON"})
            try:
                if raw_text.lower().startswith(("http://", "https://")) and "\n" not in raw_text:
                    cur_subs = STORE.get_subs()
                    existing_sub = next((s for s in cur_subs if s["url"] == raw_text), None)
                    group_label, parsed = fetch_subscription(
                        raw_text,
                        group=existing_sub["name"] if existing_sub else group_name or None,
                    )
                    with SUP.lock:
                        subs = STORE.get_subs()
                        target = next((s for s in subs if s["url"] == raw_text), None)
                        if target is None:
                            if any(s["name"] == group_label for s in subs):
                                return send_json(self, 400, {"ok": False, "error": "Выбери другое имя группы для этой подписки"})
                            target = {"url": raw_text, "name": group_label}
                            subs.append(target)
                        nodes = STORE.get_nodes()
                        added = sync_nodes(nodes, target, parsed)
                        STORE.save_nodes(nodes)
                        STORE.save_subs(subs)
                        SUP.sb_tag_map = {}
                        return send_json(
                            self,
                            200,
                            {
                                "ok": True,
                                "added": added,
                                "total_parsed": len(parsed),
                                "group": group_label,
                                "nodes": _sanitized_nodes(),
                                "subs": subs,
                                "status": SUP.get_status(),
                            },
                        )
                group_label = group_name or "Свои ссылки"
                parsed = parse_text_or_config(raw_text, group=group_label)
                if not parsed:
                    return send_json(self, 400, {"ok": False, "error": "Формат не распознан (vless/vmess/trojan/tuic/hy2/ss, base64, Clash YAML, sing-box/Xray JSON)"})
            except Exception as exc:
                return send_json(self, 400, {"ok": False, "error": f"Ошибка импорта: {exc}"})

            with SUP.lock:
                nodes = STORE.get_nodes()
                existing = {n["id"] for n in nodes}
                added = 0
                for n in parsed:
                    if n["id"] not in existing:
                        existing.add(n["id"])
                        nodes.append(dict(n, source_id="manual"))
                        added += 1
                STORE.save_nodes(nodes)
                return send_json(
                    self,
                    200,
                    {
                        "ok": True,
                        "added": added,
                        "total_parsed": len(parsed),
                        "group": group_label,
                        "nodes": _sanitized_nodes(),
                        "subs": STORE.get_subs(),
                    },
                )

        if path == "/api/subs/refresh":
            subs_snapshot = STORE.get_subs()
            if not subs_snapshot:
                return send_json(self, 400, {"ok": False, "error": "Нет подписок для обновления"})
            fetched: list[tuple[str, list[dict[str, Any]]]] = []
            errors: list[str] = []
            for s in subs_snapshot:
                try:
                    _, parsed = fetch_subscription(s["url"], group=s.get("name"))
                    fetched.append((s["url"], parsed))
                except Exception as exc:
                    errors.append(f"{s.get('name')}: {exc}")
            with SUP.lock:
                subs = STORE.get_subs()
                nodes = STORE.get_nodes()
                added = 0
                succeeded = 0
                for surl, parsed in fetched:
                    target = next((s for s in subs if s.get("url") == surl), None)
                    if not target:
                        continue
                    try:
                        added += sync_nodes(nodes, target, parsed)
                        succeeded += 1
                    except Exception as exc:
                        errors.append(f"{target.get('name')}: {exc}")
                STORE.save_subs(subs)
                STORE.save_nodes(nodes)
                if succeeded:
                    SUP.sb_tag_map = {}
                all_failed = succeeded == 0 and bool(errors)
                payload = {
                    "ok": not all_failed,
                    "added": added,
                    "errors": errors,
                    "nodes": _sanitized_nodes(),
                    "subs": subs,
                    "status": SUP.get_status(),
                }
                if all_failed:
                    payload["error"] = "; ".join(errors)
                return send_json(self, 400 if all_failed else 200, payload)

        if path == "/api/split-tun":
            with SUP.lock:
                prev_split = STORE.get_split_tun()
                try:
                    saved = STORE.save_split_tun(body)
                except ValueError as exc:
                    return send_json(self, 400, {"ok": False, "error": str(exc)})
                reloaded = False
                if SUP.is_running():
                    res = SUP.reload_active()
                    reloaded = bool(res.get("ok"))
                    if not reloaded:
                        STORE.save_split_tun(prev_split)
                        return send_json(self, 400, {"ok": False, "error": res.get("error") or "Не удалось применить Split-TUN"})
            return send_json(self, 200, {"ok": True, "split_tun": saved, "reloaded": reloaded})

        if path == "/api/settings":
            try:
                SUP.save_settings(body)
            except ValueError as exc:
                return send_json(self, 400, {"ok": False, "error": str(exc)})
            return send_json(self, 200, {"ok": True, "settings": _public_settings()})

        if path == "/api/shutdown":
            SUP.shutdown()
            api_request(PROBE_URL, "POST", "/shutdown", {}, timeout=1)
            threading.Thread(target=lambda: (time.sleep(0.2), self.server.shutdown()), daemon=True).start()
            return send_json(self, 200, {"ok": True})

        send_json(self, 404, {"ok": False, "error": "not found"})


def main() -> None:
    from core.store import verify_binaries
    verify_binaries()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not harden_data_dir(DATA_DIR):
        raise RuntimeError(f"Не удалось ограничить права доступа (ACL) для {DATA_DIR}.")
    if (STORE.get_settings().get("auto_switch") or {}).get("enabled"):
        SUP.start_background_balancer()
    server = ExclusiveThreadingHTTPServer((DAEMON_HOST, DAEMON_PORT), DaemonHandler)
    if sys.stdout:
        print(f"[ga4ivpn-daemon] listening on http://{DAEMON_HOST}:{DAEMON_PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SUP.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
