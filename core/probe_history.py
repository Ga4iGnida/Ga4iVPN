from __future__ import annotations

import statistics
import time
from typing import Any

from core.netprobe import compute_perf_score


def _update_hourly_stats(buckets: list[dict[str, int]], *, ok: bool, ms: int | None, ts: int) -> tuple[list[dict[str, int]], dict[str, Any]]:
    hour = ts // 3600
    out = [dict(b) for b in buckets if isinstance(b, dict) and type(b.get("h")) is int
           and 0 <= hour - b["h"] < 168
           and all(type(b.get(k, 0)) is int and b.get(k, 0) >= 0 for k in ("ok", "fail", "ms_sum"))]
    if out and out[-1]["h"] == hour:
        cur = out[-1]
    else:
        cur = {"h": hour, "ok": 0, "fail": 0, "ms_sum": 0}
        out.append(cur)
    if ok:
        cur["ok"] = int(cur.get("ok", 0)) + 1
        if isinstance(ms, int) and ms >= 0:
            cur["ms_sum"] = int(cur.get("ms_sum", 0)) + ms
    else:
        cur["fail"] = int(cur.get("fail", 0)) + 1
    out = out[-168:]

    def _window(hours: int) -> tuple[float | None, int | None, int]:
        sel = [b for b in out if hour - b["h"] < hours]
        ok_n = sum(int(b.get("ok", 0)) for b in sel)
        fail_n = sum(int(b.get("fail", 0)) for b in sel)
        total = ok_n + fail_n
        if not total:
            return None, None, 0
        avg_ms = int(round(sum(int(b.get("ms_sum", 0)) for b in sel) / ok_n)) if ok_n else None
        return round((ok_n / total) * 100.0, 1), avg_ms, total

    u24, m24, n24 = _window(24)
    u7, m7, n7 = _window(168)
    return out, {
        "success_rate_24h": u24,
        "avg_ms_24h": m24,
        "samples_24h": n24,
        "success_rate_7d": u7,
        "avg_ms_7d": m7,
        "samples_7d": n7,
    }


def merge_probes(supervisor, results: dict[str, dict[str, Any]], *, keep_services_on_quick: bool = True) -> dict[str, dict[str, Any]]:
    merged_out: dict[str, dict[str, Any]] = {}
    with supervisor.lock:
        updated = dict(supervisor.last_probe_map)
        hist = dict(supervisor.probe_history)
        stats = dict(supervisor.probe_stats)
        now = int(time.time())
        for nid, res in results.items():
            prev = updated.get(nid, {})
            if prev.get("via_relay_id") != res.get("via_relay_id"):
                prev = {}
                hist.pop(nid, None)
                stats.pop(nid, None)
            merged = dict(res)
            if keep_services_on_quick and not res.get("services") and prev.get("services"):
                merged["services"] = prev["services"]
                merged["service_avg_ms"] = prev.get("service_avg_ms")
            if res.get("perf_ok") is None:
                for key in ("speed_mbps", "ttfb_ms", "perf_ok", "perf_reason"):
                    if key in prev:
                        merged[key] = prev[key]
            # Don't penalize node 24h/7d stats when the local PC is offline or probe process failed to start.
            local_fault = bool(res.get("phys_missing")) or res.get("http204_reason") == "probe error"
            if local_fault:
                if "stability" in prev:
                    merged["stability"] = prev["stability"]
            else:
                # Sliding stability history (last 10 samples) + 24h/7d hourly rollup
                ts = int(res.get("checked_at") or now)
                samples = list(hist.get(nid) or [])
                ok = bool(res.get("http204_ok"))
                ms = res.get("http204_ms") if isinstance(res.get("http204_ms"), int) else None
                samples.append({"ok": ok, "ms": ms, "ts": ts})
                samples = samples[-10:]
                hist[nid] = samples
                ok_ms = [s["ms"] for s in samples if s.get("ok") and isinstance(s.get("ms"), int)]
                rate = sum(1 for s in samples if s.get("ok")) / len(samples)
                new_buckets, rollup = _update_hourly_stats(stats.get(nid) or [], ok=ok, ms=ms, ts=ts)
                stats[nid] = new_buckets
                merged["stability"] = {
                    "success_rate": round(rate, 2),
                    "median_ms": int(statistics.median(ok_ms)) if ok_ms else None,
                    "samples": len(samples),
                    **rollup,
                }
            stab = merged.get("stability") or {}
            stab_rate = (
                float(stab["success_rate"])
                if stab.get("samples", 0) >= 3 and isinstance(stab.get("success_rate"), (int, float))
                else None
            )
            if not local_fault or merged.get("http204_ok"):
                merged["perf_score"] = compute_perf_score(
                    http204_ok=bool(merged.get("http204_ok")),
                    http204_ms=merged.get("http204_ms"),
                    jitter_ms=merged.get("jitter_ms"),
                    speed_mbps=merged.get("speed_mbps"),
                    services=merged.get("services") or [],
                    ttfb_ms=merged.get("ttfb_ms"),
                    stability_rate=stab_rate,
                )
            updated[nid] = merged
            merged_out[nid] = merged
        supervisor.last_probe_map = updated
        supervisor.probe_history = hist
        supervisor.probe_stats = stats
        supervisor._save_state(connected=supervisor.is_running(), node_id=supervisor.active_node_id, engine=supervisor.active_engine)
    return merged_out
