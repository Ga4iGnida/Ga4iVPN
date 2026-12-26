"""Windows x64 Filtering Platform. Session-scoped, no persistent firewall changes."""
from __future__ import annotations

import ctypes as c
import ipaddress
import uuid
from pathlib import Path

U16, U32, U64, P = c.c_uint16, c.c_uint32, c.c_uint64, c.c_void_p
GUID = c.c_ubyte * 16


def guid(key):
    return GUID.from_buffer_copy(uuid.UUID(key).bytes_le)


# Windows SDK fwpmu.h, fwpmtypes.h and fwptypes.h (64-bit ABI).
LAYERS = {
    (4, "ale"): "c38d57d1-05a7-4c33-904f-7fbceee60e82",
    (6, "ale"): "4a72393b-319f-44bc-84c3-ba54dcb3b6b4",
    (4, "transport"): "09e61aea-d214-46e2-9b21-b26b0b2f28c8",
    (6, "transport"): "e1735bde-013f-4655-b351-a49e15762df0",
}
FIELDS = {
    "remote": "b235ae9a-1d64-49b8-a44c-5ff3d9095045",
    "interface": "4cd62a49-59c3-4969-b7f3-bda5d32890a4",
    "protocol": "3971ef2b-623e-4f9a-8cb1-6e79b806b9a7",
    "local_port": "0c1ba1af-5765-453f-af22-a8f791ac775b",
    "port": "c35a604d-d22b-4e1a-91b4-68f674ee674b",
    "flags": "632ce23b-5167-435c-86d7-e903684aa80c",
    "app": "d78e1e87-8644-4ea5-9437-d809ecefc971",
}
UINT8, UINT16, UINT32, UINT64, ARRAY16, BLOB = 1, 2, 3, 4, 11, 12
EQUAL, FLAGS_ALL_SET = 0, 6
BLOCK, PERMIT = 0x1001, 0x1002
DYNAMIC = 1


class Display(c.Structure):
    _fields_ = [("name", c.c_wchar_p), ("description", c.c_wchar_p)]


class Session(c.Structure):
    _fields_ = [("key", GUID), ("display", Display), ("flags", U32), ("timeout", U32),
                ("pid", U32), ("sid", P), ("user", P), ("kernel", U32)]


class Blob(c.Structure):
    _fields_ = [("size", U32), ("data", P)]


class Sublayer(c.Structure):
    _fields_ = [("key", GUID), ("display", Display), ("flags", U32), ("provider", P),
                ("data", Blob), ("weight", U16)]


class Value(c.Structure):
    # Scalar or pointer union. The caller retains all pointees through FilterAdd.
    _fields_ = [("type", U32), ("value", U64)]


class Condition(c.Structure):
    _fields_ = [("key", GUID), ("match", U32), ("value", Value)]


class Action(c.Structure):
    _fields_ = [("type", U32), ("callout", GUID)]


class Filter(c.Structure):
    _fields_ = [("key", GUID), ("display", Display), ("flags", U32), ("provider", P),
                ("data", Blob), ("layer", GUID), ("sublayer", GUID), ("weight", Value),
                ("count", U32), ("conditions", c.POINTER(Condition)), ("action", Action),
                ("context", U64 * 2), ("reserved", P), ("id", U64), ("effective", Value)]


def interface_luid(alias: str) -> int:
    result = U64()
    api = c.WinDLL("iphlpapi.dll").ConvertInterfaceAliasToLuid
    api.argtypes = [c.c_wchar_p, c.POINTER(U64)]
    return result.value if api(alias, c.byref(result)) == 0 else 0


def rules(address, port, luid, app):
    """Transport covers existing sockets too. ALE ties the endpoint to the core."""
    ip = ipaddress.ip_address(address)
    if not 0 < port <= 65535 or not app:
        raise ValueError("Invalid VPN endpoint")
    for (family, stage), layer in LAYERS.items():
        yield layer, PERMIT, {"flags": 1}  # loopback (including local RPC)
        if luid:
            yield layer, PERMIT, {"interface": luid}
        client, server = (68, 67) if family == 4 else (546, 547)
        yield layer, PERMIT, {"protocol": 17, "local_port": client, "port": server}
        if family == ip.version:
            endpoint = {"remote": ip, "port": port}
            if stage == "ale":
                endpoint["app"] = app
            yield layer, PERMIT, endpoint
        yield layer, BLOCK, {}


class Guard:
    def __init__(self):
        self.handle = P()
        self.ids = []
        self.key = guid(str(uuid.uuid4()))
        self.api = None

    @property
    def active(self):
        return bool(self.handle.value and self.ids)

    def _call(self, name, *args):
        fn = getattr(self.api, "Fwpm" + name + "0")
        fn.restype = U32
        code = fn(*args)
        if code:
            raise OSError(f"WFP {name} 0x{code:08X}")

    def _add(self, layer, action, fields):
        keep = []
        conditions = (Condition * len(fields))()
        for i, (name, val) in enumerate(fields.items()):
            match = EQUAL
            if name == "interface":
                keep.append(U64(val))
                value = Value(UINT64, c.addressof(keep[-1]))
            elif name == "remote" and val.version == 6:
                keep.append(GUID.from_buffer_copy(val.packed))
                value = Value(ARRAY16, c.addressof(keep[-1]))
            else:
                kind = {"remote": UINT32, "app": BLOB, "protocol": UINT8, "port": UINT16,
                        "local_port": UINT16, "flags": UINT32}[name]
                if name == "flags":
                    match = FLAGS_ALL_SET
                value = Value(kind, int(val))
            conditions[i] = Condition(guid(FIELDS[name]), match, value)
        f = Filter()
        f.display.name = "Ga4iVPN Kill Switch"
        f.layer, f.sublayer = guid(layer), self.key
        # Soft permits in our own sublayer never override other firewall blocks.
        f.weight = Value(UINT8, 14 if action == PERMIT else 1)
        f.count, f.conditions = len(fields), conditions
        f.action.type = action
        result = U64()
        self._call("FilterAdd", self.handle, c.byref(f), None, c.byref(result))
        return result.value

    def apply(self, exe: Path, address: str, port: int, luid: int = 0):
        fresh = not self.handle.value
        if fresh:
            if c.sizeof(P) != 8:
                raise OSError("Windows x64 required")
            self.api = c.WinDLL("fwpuclnt.dll")
            session = Session()
            session.flags, session.timeout = DYNAMIC, 3000
            session.display.name = "Ga4iVPN"
            self._call("EngineOpen", None, 10, None, c.byref(session), c.byref(self.handle))
        app = P()
        try:
            self._call("GetAppIdFromFileName", c.c_wchar_p(str(exe.resolve())), c.byref(app))
            self._call("TransactionBegin", self.handle, 0)
            try:
                if fresh:
                    sub = Sublayer()
                    sub.key, sub.display.name, sub.weight = self.key, "Ga4iVPN", 0x8000
                    self._call("SubLayerAdd", self.handle, c.byref(sub), None)
                for fid in self.ids:
                    self._call("FilterDeleteById", self.handle, U64(fid))
                new = [self._add(*rule) for rule in rules(address, port, luid, app.value)]
                self._call("TransactionCommit", self.handle)
                self.ids = new
            except BaseException:
                self.api.FwpmTransactionAbort0(self.handle)
                raise
        except BaseException:
            if fresh:
                self.close()
            raise
        finally:
            if app.value:
                self.api.FwpmFreeMemory0(c.byref(app))

    def close(self):
        if self.handle.value:
            self._call("EngineClose", self.handle)
            self.handle = P()
            self.ids = []


def pin_server(cfg, engine, relay, cache):
    """Resolve just the first hop before locking. Keep TLS identity and WS host."""
    import socket

    out = {o["tag"]: o for o in cfg["outbounds"]}
    sb = engine == "sing-box"
    tag = "ru-relay" if relay else (out["Imported"]["default"] if sb else "proxy")
    ob = out[tag]
    data = ob if sb else ob["settings"]
    key = "server" if sb else "address"
    host = data[key].strip("[]")
    port = int(data["server_port" if sb else "port"])
    if port in (53, 853) or not 1 <= port <= 65535:
        raise ValueError("Kill Switch: выберите сервер с другим портом")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if host not in cache:
            answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(a[4][0]) for a in answers]
            cache[host] = min(ips, key=lambda a: a.version)
        ip = cache[host]
        if sb:
            if ob.get("tls", {}).get("enabled") and not ob["tls"].get("server_name"):
                ob["tls"]["server_name"] = host
            tr = ob.get("transport", {})
            if tr.get("type") == "ws":
                tr.setdefault("headers", {}).setdefault("Host", host)
        else:
            stream = ob.get("streamSettings", {})
            if stream.get("security") == "tls":
                stream.setdefault("tlsSettings", {}).setdefault("serverName", host)
            if stream.get("network") == "ws":
                ws = stream.setdefault("wsSettings", {})
                if not ws.get("headers", {}).get("Host"):
                    ws.setdefault("host", host)
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        raise ValueError("Kill Switch: недопустимый адрес первого узла")
    data[key] = str(ip)
    if not sb:
        # A pinned first hop needs no localhost resolver.
        cfg["dns"] = {"tag": "dns-internal", "servers": ["https://1.1.1.1/dns-query"]}
    alias = cfg["inbounds"][0]["interface_name"] if sb else cfg["inbounds"][0]["settings"]["name"]
    return str(ip), port, alias
