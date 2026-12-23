"""Per-universe Input/Output patching, modelled on QLC+'s Input/Output tab.

Each of the app's universes (1..4) gets:

* an output plugin: none, QLC+ 5 bridge, Art-Net, sACN or DMX USB
  (ENTTEC Pro "Pro TX" or Open DMX / FTDI "Open TX"), each with its own
  address, so universe 1 can go to a USB dongle and universe 2 to an
  Art-Net node, or two dongles can drive two universes;
* an input plugin: none, Art-Net or sACN, received from a desk or another
  controller on the network;
* passthrough: input DMX is merged into the universe's output, highest
  value wins (HTP), on top of what the app itself sends.

The config lives in ``output.universes`` (a list). Old configs that only
have ``output.backend`` are read as "every universe uses that backend" (USB:
only ``output.usb.universe``), so nothing changes until the user edits the
patch. Each direct output line is a ``dmx_output.DirectDmxOutput`` that
only receives its own universe.
"""

from __future__ import annotations

import asyncio
import copy
import socket
import time
import uuid
from typing import Any, Callable

import dmx_output
from dmx_output import ARTNET_PORT, DMX_CHANNELS, MAX_UNIVERSES, SACN_PORT

OUTPUT_PLUGINS = ("none", "qlc", "artnet", "sacn", "dmx_usb")
INPUT_PLUGINS = ("none", "artnet", "sacn")
USB_MODES = ("pro", "open")  # QLC+ calls these "Pro TX" and "Open TX".

PLUGIN_LABELS = {
    "none": "None",
    "qlc": "QLC+ 5 bridge",
    "artnet": "Art-Net",
    "sacn": "E1.31 (sACN)",
    "dmx_usb": "DMX USB",
}

# An input counts as live while packets keep arriving this often.
INPUT_LIVE_SEC = 2.5


def default_universe(universe: int) -> dict[str, Any]:
    return {
        "universe": universe,
        "name": f"Universe {universe}",
        "output": {"plugin": "none", "enabled": True},
        "input": {"plugin": "none"},
        "passthrough": False,
    }


def _output_from_legacy(cfg: dict[str, Any], universe: int) -> dict[str, Any]:
    backend = dmx_output.normalize_backend(cfg.get("backend"))
    if backend == "qlc":
        return {"plugin": "qlc", "enabled": True}
    if backend == "artnet":
        art = cfg.get("artnet") or {}
        return {
            "plugin": "artnet",
            "enabled": True,
            "ip": str(art.get("target_ip") or "255.255.255.255"),
            "universe": universe - 1 + int(art.get("universe_offset", 0) or 0),
        }
    if backend == "sacn":
        sc = cfg.get("sacn") or {}
        return {
            "plugin": "sacn",
            "enabled": True,
            "ip": str(sc.get("unicast_ip") or ""),
            "universe": universe + int(sc.get("universe_offset", 0) or 0),
            "priority": int(sc.get("priority", 100) or 100),
        }
    usb = cfg.get("usb") or {}
    if dmx_output.clamp_usb_universe(usb.get("universe", 1)) != universe:
        return {"plugin": "none", "enabled": True}
    return {
        "plugin": "dmx_usb",
        "enabled": True,
        "port": str(usb.get("port") or ""),
        "mode": "pro" if backend == "enttec_pro" else "open",
    }


def _int_in(value: Any, low: int, high: int, name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number") from None
    if not low <= number <= high:
        raise ValueError(f"{name} must be {low} to {high}")
    return number


def _clean_output(raw: Any, universe: int) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    plugin = str(raw.get("plugin") or "none").strip().lower()
    if plugin not in OUTPUT_PLUGINS:
        raise ValueError(f"universe {universe}: unknown output {plugin!r}")
    out: dict[str, Any] = {"plugin": plugin, "enabled": bool(raw.get("enabled", True))}
    label = f"universe {universe}"
    if plugin == "artnet":
        out["ip"] = dmx_output._check_ip(raw.get("ip") or "255.255.255.255", allow_empty=False)
        out["universe"] = _int_in(raw.get("universe", universe - 1), 0, 32767, f"{label}: Art-Net universe")
    elif plugin == "sacn":
        out["ip"] = dmx_output._check_ip(raw.get("ip"), allow_empty=True)
        out["universe"] = _int_in(raw.get("universe", universe), 1, 63999, f"{label}: sACN universe")
        out["priority"] = _int_in(raw.get("priority", 100), 0, 200, f"{label}: sACN priority")
    elif plugin == "dmx_usb":
        out["port"] = str(raw.get("port") or "").strip()[:64]
        mode = str(raw.get("mode") or "open").strip().lower()  # Open TX is the default
        if mode not in USB_MODES:
            raise ValueError(f"{label}: USB mode must be Pro TX or Open TX")
        out["mode"] = mode
    return out


def _clean_input(raw: Any, universe: int) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    plugin = str(raw.get("plugin") or "none").strip().lower()
    if plugin not in INPUT_PLUGINS:
        raise ValueError(f"universe {universe}: unknown input {plugin!r}")
    out: dict[str, Any] = {"plugin": plugin}
    label = f"universe {universe}"
    if plugin == "artnet":
        out["universe"] = _int_in(raw.get("universe", universe - 1), 0, 32767, f"{label}: Art-Net input universe")
    elif plugin == "sacn":
        out["universe"] = _int_in(raw.get("universe", universe), 1, 63999, f"{label}: sACN input universe")
    return out


def clean_universes(raw_list: Any) -> list[dict[str, Any]]:
    """Validate a full patch from the UI. Raises ValueError with a message."""
    if not isinstance(raw_list, list):
        raise ValueError("universes must be a list")
    by_id: dict[int, dict[str, Any]] = {}
    for raw in raw_list:
        if not isinstance(raw, dict):
            raise ValueError("each universe must be an object")
        u = _int_in(raw.get("universe"), 1, MAX_UNIVERSES, "universe")
        name = str(raw.get("name") or "").strip()[:40] or f"Universe {u}"
        by_id[u] = {
            "universe": u,
            "name": name,
            "output": _clean_output(raw.get("output"), u),
            "input": _clean_input(raw.get("input"), u),
            "passthrough": bool(raw.get("passthrough", False)),
        }
    result = [by_id.get(u) or default_universe(u) for u in range(1, MAX_UNIVERSES + 1)]
    check_patch(result)
    return result


def check_patch(universes: list[dict[str, Any]]) -> None:
    """Rules that span universes."""
    plugins = {u["output"]["plugin"] for u in universes if u["output"]["enabled"]}
    if "qlc" in plugins and plugins - {"qlc", "none"}:
        raise ValueError(
            "The QLC+ 5 bridge can't be mixed with Art-Net, sACN or USB outputs; "
            "QLC+ patches its own outputs."
        )
    ports: dict[str, int] = {}
    for u in universes:
        out = u["output"]
        if out["plugin"] != "dmx_usb" or not out["enabled"]:
            continue
        key = out.get("port", "").lower() or "(auto)"
        if key in ports:
            if key == "(auto)":
                raise ValueError(
                    "Two universes use DMX USB with an automatic port; "
                    "pick the device for each one (one dongle drives one universe)."
                )
            raise ValueError(
                f"{out['port']} is already the output of universe {ports[key]} "
                "(one dongle drives one universe)."
            )
        ports[key] = u["universe"]
    for u in universes:
        inp = u["input"]
        if inp["plugin"] == "none":
            continue
        out = u["output"]
        if out["plugin"] == inp["plugin"] and out.get("universe") == inp.get("universe"):
            raise ValueError(
                f"Universe {u['universe']}: input and output are the same "
                f"{PLUGIN_LABELS[inp['plugin']]} universe, which would loop."
            )


def universes_from_config(output_cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The patch from a stored output config, reading legacy configs too."""
    cfg = output_cfg if isinstance(output_cfg, dict) else {}
    stored = cfg.get("universes")
    if isinstance(stored, list):
        try:
            return clean_universes(stored)
        except ValueError as exc:
            print(f"[IO] Ignoring invalid output.universes ({exc}); using output.backend")
    return [
        {**default_universe(u), "output": _output_from_legacy(cfg, u)}
        for u in range(1, MAX_UNIVERSES + 1)
    ]


def summary_backend(universes: list[dict[str, Any]]) -> str:
    """A legacy ``output.backend`` value that describes the patch."""
    plugins = [u["output"] for u in universes if u["output"]["enabled"]]
    kinds = [o["plugin"] for o in plugins if o["plugin"] != "none"]
    if not kinds:
        return "none"
    if "qlc" in kinds:
        return "qlc"
    first = next(o for o in plugins if o["plugin"] != "none")
    if first["plugin"] == "dmx_usb":
        return "enttec_pro" if first.get("mode") == "pro" else "open_dmx"
    return first["plugin"]


def apply_io_settings(current: dict[str, Any] | None, edit: dict[str, Any]) -> dict[str, Any]:
    """Merge an Input/Output tab edit into the stored output config."""
    out = copy.deepcopy(current) if isinstance(current, dict) else copy.deepcopy(dmx_output.DEFAULT_OUTPUT_CONFIG)
    if not isinstance(edit, dict):
        raise ValueError("input/output settings must be an object")
    if "refresh_hz" in edit:
        out = dmx_output.apply_output_settings(out, {"refresh_hz": edit["refresh_hz"]})
    if "universes" in edit:
        universes = clean_universes(edit["universes"])
        out["universes"] = universes
        out["backend"] = summary_backend(universes)
    return out


def route_settings(entry: dict[str, Any], refresh_hz: float, source_name: str) -> dict[str, Any] | None:
    """A DirectDmxOutput config for one universe's direct output, or None."""
    u = entry["universe"]
    out = entry["output"]
    plugin = out["plugin"]
    base: dict[str, Any] = {"refresh_hz": refresh_hz}
    if not out.get("enabled", True):
        return None
    if plugin == "artnet":
        base["backend"] = "artnet"
        base["artnet"] = {"target_ip": out["ip"], "universe_offset": int(out["universe"]) - (u - 1)}
    elif plugin == "sacn":
        base["backend"] = "sacn"
        base["sacn"] = {
            "unicast_ip": out.get("ip", ""),
            "universe_offset": int(out["universe"]) - u,
            "priority": int(out.get("priority", 100)),
            "source_name": source_name,
            "bind_ip": "",
        }
    elif plugin == "dmx_usb":
        base["backend"] = "enttec_pro" if out.get("mode") == "pro" else "open_dmx"
        base["usb"] = {"port": out.get("port", ""), "universe": u}
    else:
        return None
    return base


def parse_artnet_dmx(packet: bytes) -> tuple[int, bytes] | None:
    """(port-address, slots) from an ArtDmx packet, else None."""
    if len(packet) < 18 or packet[:8] != b"Art-Net\x00":
        return None
    if int.from_bytes(packet[8:10], "little") != 0x5000:
        return None
    port_address = packet[14] | ((packet[15] & 0x7F) << 8)
    length = int.from_bytes(packet[16:18], "big")
    data = packet[18 : 18 + min(length, DMX_CHANNELS)]
    return port_address, bytes(data)


def parse_sacn_data(packet: bytes) -> tuple[int, bytes, bytes] | None:
    """(universe, slots, cid) from an E1.31 data packet with start code 0."""
    if len(packet) < 126 or packet[4:16] != b"ASC-E1.17\x00\x00\x00":
        return None
    if int.from_bytes(packet[18:22], "big") != 0x00000004:
        return None
    if int.from_bytes(packet[40:44], "big") != 0x00000002:
        return None
    if packet[117] != 0x02 or packet[125] != 0x00:  # SET_PROPERTY, DMX start code
        return None
    options = packet[112]
    if options & 0x40:  # Stream_Terminated
        return None
    universe = int.from_bytes(packet[113:115], "big")
    count = int.from_bytes(packet[123:125], "big") - 1
    data = packet[126 : 126 + max(0, min(count, DMX_CHANNELS))]
    return universe, bytes(data), bytes(packet[22:38])


class _InputProtocol(asyncio.DatagramProtocol):
    def __init__(self, handler: Callable[[bytes, tuple[str, int]], None]) -> None:
        self.handler = handler

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:  # type: ignore[override]
        try:
            self.handler(data, addr)
        except Exception as exc:  # A bad packet must never stop the listener.
            print(f"[IO] input packet from {addr[0]} dropped: {exc}")


class UniverseRouter:
    """Sends each universe to its own output and merges network input.

    Keeps the API the engine used on ``DirectDmxOutput`` (``set_channel``,
    ``flush``, ``active``, ``run_forever``) so the DMX loop is unchanged.
    """

    def __init__(self) -> None:
        self.universes: list[dict[str, Any]] = [default_universe(u) for u in range(1, MAX_UNIVERSES + 1)]
        self.routes: dict[int, dmx_output.DirectDmxOutput] = {}
        self.qlc_universes: set[int] = set()
        self.app_buffers: dict[int, bytearray] = {}
        self.input_buffers: dict[int, bytearray] = {}
        self.input_stats: dict[int, dict[str, Any]] = {}
        self.input_errors: dict[str, str] = {}
        self.cid: bytes = uuid.uuid4().bytes
        self.settings: dict[str, Any] = {}
        self._transports: list[Any] = []

    # -- configuration -------------------------------------------------
    def configure(self, output_config: dict[str, Any] | None) -> None:
        cfg = output_config if isinstance(output_config, dict) else {}
        self.settings = cfg
        self.universes = universes_from_config(cfg)
        hz = float(cfg.get("refresh_hz", 40.0) or 40.0)
        source = str((cfg.get("sacn") or {}).get("source_name") or "Light Controller")
        self.routes = {}
        self.qlc_universes = set()
        for entry in self.universes:
            u = entry["universe"]
            if entry["output"]["plugin"] == "qlc" and entry["output"].get("enabled", True):
                self.qlc_universes.add(u)
                continue
            settings = route_settings(entry, hz, source)
            if settings is None:
                continue
            route = dmx_output.DirectDmxOutput()
            route.configure(settings)
            route.cid = self.cid
            # A patched universe streams from the start (zeros until the
            # engine writes), so nodes see it before the first change.
            route.buffers[u] = bytearray(self.frame(u)) if u in self.app_buffers else bytearray(DMX_CHANNELS)
            self.routes[u] = route
        self.input_stats = {
            e["universe"]: {"packets": 0, "last_at": 0.0, "source": ""}
            for e in self.universes
            if e["input"]["plugin"] != "none"
        }

    def entry(self, universe: int) -> dict[str, Any]:
        return self.universes[universe - 1]

    @property
    def uses_qlc(self) -> bool:
        return bool(self.qlc_universes)

    @property
    def active(self) -> bool:
        """True when any universe goes out directly (QLC+ bridge not needed)."""
        return bool(self.routes)

    @property
    def has_inputs(self) -> bool:
        return bool(self.input_stats)

    @property
    def backend(self) -> str:
        return summary_backend(self.universes)

    @property
    def is_usb(self) -> bool:
        return any(r.is_usb for r in self.routes.values())

    def usb_universes(self) -> list[int]:
        return sorted(u for u, r in self.routes.items() if r.is_usb)

    def qlc_carries(self, global_channel: int) -> bool:
        return (int(global_channel) - 1) // DMX_CHANNELS + 1 in self.qlc_universes

    @property
    def packets_sent(self) -> int:
        return sum(r.packets_sent for r in self.routes.values())

    # -- data path -----------------------------------------------------
    def _route_slot(self, universe: int, index: int) -> None:
        route = self.routes.get(universe)
        if route is None:
            return
        buf = route.buffers.get(universe)
        if buf is None:
            buf = bytearray(DMX_CHANNELS)
            route.buffers[universe] = buf
        app = self.app_buffers.get(universe)
        value = app[index] if app is not None else 0
        if self.entry(universe)["passthrough"]:
            inp = self.input_buffers.get(universe)
            if inp is not None and inp[index] > value:
                value = inp[index]
        buf[index] = value

    def set_channel(self, global_channel: int, value: int) -> None:
        index = int(global_channel) - 1
        universe = index // DMX_CHANNELS + 1
        if index < 0 or universe > MAX_UNIVERSES:
            return
        buf = self.app_buffers.get(universe)
        if buf is None:
            buf = bytearray(DMX_CHANNELS)
            self.app_buffers[universe] = buf
        buf[index % DMX_CHANNELS] = max(0, min(255, int(value)))
        self._route_slot(universe, index % DMX_CHANNELS)

    def flush(self) -> None:
        for route in self.routes.values():
            route.flush()

    def frame(self, universe: int) -> bytes:
        """What the universe outputs now (app values + passthrough input)."""
        app = self.app_buffers.get(universe) or bytearray(DMX_CHANNELS)
        out = bytearray(app)
        if self.entry(universe)["passthrough"]:
            inp = self.input_buffers.get(universe)
            if inp is not None:
                out = bytearray(max(a, b) for a, b in zip(out, inp))
        return bytes(out)

    def input_frame(self, universe: int) -> bytes:
        return bytes(self.input_buffers.get(universe) or bytes(DMX_CHANNELS))

    def feed_input(self, universe: int, data: bytes, source: str = "") -> None:
        """Store received DMX for one app universe and pass it through."""
        buf = self.input_buffers.get(universe)
        if buf is None:
            buf = bytearray(DMX_CHANNELS)
            self.input_buffers[universe] = buf
        slots = bytes(data[:DMX_CHANNELS]).ljust(DMX_CHANNELS, b"\x00")
        changed = slots != bytes(buf)
        buf[:] = slots
        stats = self.input_stats.setdefault(universe, {"packets": 0, "last_at": 0.0, "source": ""})
        stats["packets"] += 1
        stats["last_at"] = time.monotonic()
        stats["source"] = source
        if changed and self.entry(universe)["passthrough"] and universe in self.routes:
            for index in range(DMX_CHANNELS):
                self._route_slot(universe, index)
            self.routes[universe].flush()

    def _own_ports(self) -> set[int]:
        ports = set()
        for route in self.routes.values():
            if route.sock is not None:
                try:
                    ports.add(route.sock.getsockname()[1])
                except OSError:
                    pass
        return ports

    def handle_artnet(self, packet: bytes, addr: tuple[str, int]) -> None:
        parsed = parse_artnet_dmx(packet)
        if parsed is None or addr[1] in self._own_ports():
            return
        port_address, data = parsed
        for entry in self.universes:
            inp = entry["input"]
            if inp["plugin"] == "artnet" and int(inp["universe"]) == port_address:
                self.feed_input(entry["universe"], data, addr[0])

    def handle_sacn(self, packet: bytes, addr: tuple[str, int]) -> None:
        parsed = parse_sacn_data(packet)
        if parsed is None:
            return
        universe, data, cid = parsed
        if cid == self.cid:
            return
        for entry in self.universes:
            inp = entry["input"]
            if inp["plugin"] == "sacn" and int(inp["universe"]) == universe:
                self.feed_input(entry["universe"], data, addr[0])

    # -- running -------------------------------------------------------
    def _input_socket(self, port: int) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("0.0.0.0", port))
        sock.setblocking(False)
        return sock

    async def start_inputs(self) -> None:
        loop = asyncio.get_running_loop()
        kinds = {e["input"]["plugin"] for e in self.universes} - {"none"}
        self.input_errors = {}
        if "artnet" in kinds:
            try:
                sock = self._input_socket(ARTNET_PORT)
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _InputProtocol(self.handle_artnet), sock=sock
                )
                self._transports.append(transport)
                print(f"[IO] Listening for Art-Net input on UDP {ARTNET_PORT}")
            except OSError as exc:
                self.input_errors["artnet"] = f"can't listen on UDP {ARTNET_PORT}: {exc}"
                print(f"[IO] Art-Net input: {self.input_errors['artnet']}")
        if "sacn" in kinds:
            try:
                sock = self._input_socket(SACN_PORT)
                for entry in self.universes:
                    if entry["input"]["plugin"] == "sacn":
                        group = dmx_output.sacn_multicast_ip(int(entry["input"]["universe"]))
                        mreq = socket.inet_aton(group) + socket.inet_aton("0.0.0.0")
                        try:
                            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
                        except OSError as exc:
                            print(f"[IO] sACN input: can't join {group}: {exc}")
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _InputProtocol(self.handle_sacn), sock=sock
                )
                self._transports.append(transport)
                print(f"[IO] Listening for sACN input on UDP {SACN_PORT}")
            except OSError as exc:
                self.input_errors["sacn"] = f"can't listen on UDP {SACN_PORT}: {exc}"
                print(f"[IO] sACN input: {self.input_errors['sacn']}")

    def stop_inputs(self) -> None:
        for transport in self._transports:
            try:
                transport.close()
            except Exception:
                pass
        self._transports = []

    async def run_forever(self) -> None:
        for u, route in sorted(self.routes.items()):
            print(f"[IO] Universe {u} -> {describe_output(self.entry(u)['output'])}")
        await self.start_inputs()
        tasks = [asyncio.create_task(r.run_forever()) for r in self.routes.values()]
        try:
            if tasks:
                await asyncio.gather(*tasks)
            else:
                await asyncio.Event().wait()
        finally:
            for task in tasks:
                task.cancel()
            self.stop_inputs()

    # -- status for the UI ---------------------------------------------
    def status(self, qlc_connected: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        rows = []
        for entry in self.universes:
            u = entry["universe"]
            out = entry["output"]
            route = self.routes.get(u)
            out_status: dict[str, Any] = {"plugin": out["plugin"], "running": False, "error": None}
            if route is not None:
                out_status.update(
                    running=True,
                    packets=route.packets_sent,
                    error=route.last_error,
                )
                if route.is_usb:
                    out_status["connected"] = route.usb_connected
                    out_status["port"] = route.usb_port or out.get("port", "")
            elif u in self.qlc_universes:
                out_status.update(running=True, connected=qlc_connected)
            inp = entry["input"]
            in_status: dict[str, Any] = {"plugin": inp["plugin"]}
            stats = self.input_stats.get(u)
            if stats is not None:
                age = now - stats["last_at"] if stats["last_at"] else None
                in_status.update(
                    packets=stats["packets"],
                    live=age is not None and age < INPUT_LIVE_SEC,
                    source=stats["source"],
                    error=self.input_errors.get(inp["plugin"]),
                )
            rows.append({"universe": u, "output": out_status, "input": in_status})
        return rows


def describe_output(out: dict[str, Any]) -> str:
    plugin = out.get("plugin", "none")
    if plugin == "artnet":
        return f"Art-Net {out.get('ip')} universe {out.get('universe')}"
    if plugin == "sacn":
        return f"sACN universe {out.get('universe')} {out.get('ip') or '(multicast)'}"
    if plugin == "dmx_usb":
        mode = "Pro TX" if out.get("mode") == "pro" else "Open TX"
        return f"DMX USB {out.get('port') or '(auto)'} {mode}"
    return PLUGIN_LABELS.get(plugin, plugin)


def local_ipv4_addresses() -> list[str]:
    """This computer's IPv4 addresses (for the Art-Net/sACN line list)."""
    found: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    # The interface with the default route, without sending anything.
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("10.255.255.255", 1))
            ip = probe.getsockname()[0]
            if ip not in found:
                found.insert(0, ip)
        finally:
            probe.close()
    except OSError:
        pass
    if "127.0.0.1" not in found:
        found.append("127.0.0.1")
    return found


def scan_usb_devices() -> dict[str, Any]:
    """Serial ports that look like DMX dongles (FTDI first), like QLC+'s list."""
    serial_mod = dmx_output._import_serial()
    if serial_mod is None:
        return {"available": False, "devices": [], "error": "pyserial is not installed"}
    try:
        ports = list(serial_mod.tools.list_ports.comports())
    except Exception as exc:
        return {"available": True, "devices": [], "error": str(exc)}
    devices = []
    for p in ports:
        vid = getattr(p, "vid", None)
        text = " ".join(
            str(getattr(p, a, "") or "") for a in ("description", "manufacturer", "product")
        )
        dmxish = "dmx" in text.lower() or "enttec" in text.lower()
        devices.append(
            {
                "port": str(p.device),
                "name": str(getattr(p, "description", "") or p.device),
                "serial": str(getattr(p, "serial_number", "") or ""),
                "manufacturer": str(getattr(p, "manufacturer", "") or ""),
                "ftdi": vid == dmx_output.FTDI_VENDOR_ID,
                "dmx": dmxish,
            }
        )
    devices.sort(key=lambda d: (not d["dmx"], not d["ftdi"], d["port"]))
    return {"available": True, "devices": devices, "error": None}
