from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from . import geo_rules
from .platform import is_admin
from .store import DEV_MODE


class SessionStatus:
    """Read-only session snapshots and live connections."""

    def _balancer_schedule(self, auto, running):
        """Remaining seconds on the watchdog's monotonic clock, independent of wall time."""
        schedule = {"check_in_sec": None, "compare_in_sec": None}
        if not running or not auto.get("enabled") or auto.get("mode") == "manual":
            return schedule
        if self._balancer_state in ("checking", "switching"):
            return schedule
        now = time.monotonic()
        interval = self._check_interval(auto)
        check = 0 if self._deep_check_due or self._balancer_force else self._last_balance_mono + interval - now
        comparison = self._comparison_wake(auto, now)
        if comparison is not None:
            # During a game the same deadline still triggers a light connection check.
            check = min(check, comparison)
            if not self._game_hold:
                schedule["compare_in_sec"] = max(0, comparison)
        schedule["check_in_sec"] = max(0, check)
        return schedule

    def poll_status(self):
        # A cold start holds self.lock while waiting for the core. UI polls can
        # still show the chosen node until the start succeeds or fails.
        commit = self._committing
        if commit:
            return commit[1]
        manual = self._manual_connecting
        return manual if manual else self.get_status()

    def get_status(self) -> dict[str, Any]:
        with self.lock:
            running = self.is_running()
            nodes = self.store.get_nodes()
            settings = self.store.get_settings()
            issue = ""
            if running:
                node = next((n for n in nodes if n["id"] == self.active_node_id), None)
            else:
                node, issue = self._offline_choice(nodes, settings)
            node_id = node.get("id") if node else (self.active_node_id if running else None)
            node_name = self._node_label(node, nodes) if node else ("Удалённый сервер" if running else "Нет нод")
            if issue:
                node_name = "Выберите Exit"
            auto = settings.get("auto_switch") or {}
            profile = self._active_profile if running else (settings.get("routing_profile") or "ru_direct")
            rr = settings.get("ru_relay") or {}
            relay_id = self._active_relay_id if running else rr.get("relay_node_id")
            active_probe = dict(self.probe_for_route(node_id, profile, relay_id)) if node_id else {}
            relay_node = next((n for n in nodes if n["id"] == relay_id), None) if relay_id else None
            split_mode = self._active_split_mode if running else (rr.get("split_mode") or "full_tunnel")
            return {
                "connected": running,
                "connection_source": self.connection_source if running else "",
                "dev_mode": DEV_MODE,
                "geo_status": geo_rules.status(
                    (self._geo_sources if running else []) + self._geo_missing,
                    self._geo_route if running else {},
                ),
                "kill_switch": settings.get("kill_switch") is True,
                "kill_switch_active": self.guard.active,
                "connected_since": self._connected_since_wall if running else 0,
                "session_id": self._session_id,
                "engine": self.active_engine if running else (node.get("engine") if node else None),
                "node_id": node_id,
                "node_name": node_name,
                "node_group": (node.get("group") or "Imported") if node else "",
                "node_protocol": (node.get("protocol") or "") if node else "",
                "routing_profile": profile,
                "split_pending": running and self.split_pending,
                "split_mode": split_mode,
                "relay_node_id": relay_id if profile == "ru_relay" else None,
                "relay_node_name": (relay_node.get("name") or relay_id) if (profile == "ru_relay" and relay_node) else "",
                "relay_status": self._relay_status if profile == "ru_relay" else "idle",
                "exit_status": self._exit_status if profile == "ru_relay" else "idle",
                "chain_error": (self._chain_error or issue) if profile == "ru_relay" else "",
                "relay_probe": dict(self.last_relay_probe) if profile == "ru_relay" else {},
                "status_msg": self.last_status_msg,
                "is_admin": is_admin(),
                "active_probe": active_probe,
                "balancer": {
                    "enabled": bool(auto.get("enabled", False)),
                    "mode": auto.get("mode", "fastest"),
                    "perf_check": bool(auto.get("perf_check", True)),
                    "state": self._balancer_state,
                    "search": ({k: self._scan[k] for k in ("id", "stage", "source", "mode", "total", "count")}
                               if self._scan else None),
                    "game_hold": self._game_hold,
                    "game_mode": bool(auto.get("game_mode")),
                    "compare_after_game": bool(self._game_hold and self._comparison_due(auto)),
                    **self._balancer_schedule(auto, running),
                    "last_run": self._balancer_last_run,
                    "last_action": self._balancer_last_action,
                    "history": list(self._balancer_history),
                },
            }

    def get_connections(self) -> dict[str, Any]:
        from .rpc import get_session
        with self.lock:
            running = self.is_running()
            engine = self.active_engine
            settings = self.store.get_settings()
        if not running:
            return {"ok": True, "available": False, "reason": "VPN отключён", "connections": []}
        if engine != "sing-box":
            return {"ok": True, "available": False, "reason": "Живые соединения доступны при активном sing-box", "connections": []}
        listen = settings.get("clash_api_listen", "127.0.0.1:9091")
        secret = settings.get("clash_api_secret", "")
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        try:
            with get_session().get(f"http://{listen}/connections", headers=headers, timeout=2.5) as r:
                if r.status_code != 200:
                    return {"ok": False, "available": False, "reason": f"Clash API HTTP {r.status_code}", "connections": []}
                data = r.json()
        except Exception as exc:
            return {"ok": False, "available": False, "reason": f"Clash API недоступен: {exc}", "connections": []}
        raw_conns = data.get("connections") or []
        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for c in raw_conns:
            if not isinstance(c, dict):
                continue
            meta = c.get("metadata") or {}
            proc_path = str(meta.get("processPath") or "")
            proc_name = Path(proc_path).name if proc_path else str(meta.get("process") or "")
            host = str(meta.get("host") or "").strip().lower()
            ip = str(meta.get("destinationIP") or "").strip()
            target = host or ip
            if not target:
                continue
            chains = [str(x) for x in (c.get("chains") or [])]
            chains_low = {x.lower() for x in chains}
            outbound = "direct" if "direct" in chains_low else ("block" if "block" in chains_low else "proxy")
            raw_rule = str(c.get("rule") or "")
            rule = re.sub(r"=\[[^\]]*\]", "", raw_rule).split("=>", 1)[0].strip()[:40]
            key = (proc_name.lower(), target, outbound)
            ul = int(c.get("upload") or 0)
            dl = int(c.get("download") or 0)
            if key in groups:
                g = groups[key]
                g["upload"] += ul
                g["download"] += dl
                g["count"] += 1
            else:
                groups[key] = {
                    "process": proc_name,
                    "process_path": proc_path,
                    "host": host,
                    "ip": ip,
                    "port": str(meta.get("destinationPort") or ""),
                    "network": str(meta.get("network") or "").lower(),
                    "outbound": outbound,
                    "chain": chains[0] if chains else outbound,
                    "rule": rule,
                    "matched_by": "process" if raw_rule.startswith("process_") else "",
                    "upload": ul,
                    "download": dl,
                    "count": 1,
                }
        items = sorted(groups.values(), key=lambda x: (-(x["upload"] + x["download"]), -x["count"], x["host"] or x["ip"]))[:200]
        return {
            "ok": True,
            "available": True,
            "count": len(raw_conns),
            "upload_total": int(data.get("uploadTotal") or 0),
            "download_total": int(data.get("downloadTotal") or 0),
            "memory": int(data.get("memory") or 0),
            "connections": items,
        }
