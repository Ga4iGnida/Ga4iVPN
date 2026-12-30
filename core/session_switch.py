"""Rollback state for one cold switch. The caller holds the session lock."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .supervisor import Supervisor


class PreviousSession:
    def __init__(self, owner: Supervisor):
        self.was_running = owner.is_running()
        self.endpoint = owner._guard_endpoint
        self.engine = owner.active_engine
        self.node_id = owner.active_node_id
        self.source = owner.connection_source
        self.profile = owner._active_profile
        self.relay_id = owner._active_relay_id
        self.split_mode = owner._active_split_mode
        self.selector = owner._active_selector_tag
        self.tag_map = dict(owner.sb_tag_map)
        self.cmd = list(owner._active_cmd) if owner._active_cmd else None
        self.env = dict(owner._active_env) if owner._active_env is not None else None
        self.tun = owner._active_tun_mode
        self.status = owner.last_status_msg
        self.path: Path | None = None
        self.backup: bytes | None = None
        if self.was_running and self.engine in ("sing-box", "xray"):
            filename = "active_singbox.json" if self.engine == "sing-box" else "active_xray.json"
            self.path = owner.runtime_dir / filename
            if self.path.is_file():
                self.backup = self.path.read_bytes()

    def abort(self, message):
        if self.backup is not None:
            self.path.write_bytes(self.backup)
        return {"ok": False, "error": message}

    def alias(self, base_tun, owner):
        if self.endpoint:
            return self.endpoint[2]
        return owner._tun_alias(base_tun, self.engine) if self.tun and self.engine else ""

    def rollback(self, owner: Supervisor, profile, relay_id, split_mode, tun_mode, base_tun, phys) -> bool:
        if not (self.was_running and self.engine and self.cmd and self.env is not None and self.backup is not None):
            return False
        # A failed relay start must never fall back to another relay or a direct route.
        if profile == "ru_relay" and (self.profile, self.relay_id, self.split_mode, self.tun) != (
            profile, relay_id, split_mode, tun_mode
        ):
            return False
        try:
            backup = self.backup
            # A hot selection exists only in Clash memory. Restore that Exit,
            # not the selector default from the original cold start.
            if self.engine == "sing-box" and self.node_id in self.tag_map:
                cfg = json.loads(backup)
                selector = next((ob for ob in cfg["outbounds"] if ob["tag"] == self.selector), None)
                if not selector or self.tag_map[self.node_id] not in selector["outbounds"]:
                    raise ValueError("Missing previous Exit")
                selector["default"] = self.tag_map[self.node_id]
                backup = json.dumps(cfg).encode()
            self.path.write_bytes(backup)
            owner._log(f"Rolling back to {self.engine} ({self.node_id}) after failed start.")
            alias = self.alias(base_tun, owner)
            if alias:
                owner._wait_tun_released(alias)
            else:
                time.sleep(0.4)
            rb = owner._launch(self.engine, self.cmd, self.env, self.tun, self.endpoint, alias)
            if rb["ok"]:
                owner.active_engine = self.engine
                owner.active_node_id = self.node_id
                owner.connection_source = self.source
                owner._active_profile = self.profile
                owner._active_relay_id = self.relay_id
                owner._active_split_mode = self.split_mode
                owner._active_selector_tag = self.selector
                owner.sb_tag_map = self.tag_map
                owner._active_cmd = self.cmd
                owner._active_env = self.env
                owner._active_tun_mode = self.tun
                owner._begin_session(phys)
                owner.last_status_msg = self.status
                owner._save_state(connected=True, node_id=self.node_id, engine=self.engine)
                owner._ensure_watchdog()
                owner._emit_status()
                return True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            owner._log(f"Rollback restore failed: {exc}")
        return False
