"""Compare dragging one fader on /#desk and on ?page=faders.

Two modes:
  --mock           serves static/ itself and fakes the backend WebSocket (client logic only).
  --base URL       drives a REAL running app (for example http://127.0.0.1:8000). This sends real
                   manual DMX values to the chosen channel. Pick a channel you do not mind moving.

Needs: pip install playwright (already used by this project's smoke tests). No other dependency.
Examples:
  python desk_fader_repro.py --mock --static-dir static --channel 2
  python desk_fader_repro.py --mock --static-dir static --channel 2 --engine-wins
  python desk_fader_repro.py --base http://127.0.0.1:8000 --channel 2
"""
import argparse, functools, http.server, json, math, threading, time
from playwright.sync_api import sync_playwright

SNAP = {"type": "snapshot", "qlc_connected": True, "config_version": 1, "config_source": "mock",
        "config_error": None, "audio_enabled": True, "audio_paused_by_blackout": False, "audio_mode": "auto",
        "beat_sensitivity": 1.0, "attack_rate": 0.5, "decay": 0.5, "beat_decay": 0.5, "peak_hold_ms": 200,
        "decay_curve": 1.0, "min_brightness": 0.0, "max_brightness": 1.0, "kick_boost": 0.5, "beam_spread": 0.5,
        "noise_gate": 0.0, "audio_device": "mock", "audio_error": None, "trusses": [], "fixtures": [],
        "presets": [], "active_preset": None, "functions": [], "functions_version": 1,
        "nodes": {"enabled": False, "fault": None, "guard_active": False, "graph": None, "graph_rev": 0}}


def run_one(pw, url, label, ch, mock, engine_wins, vw, vh):
    sent, got, errs = [], [], []   # sent: (t, value); got: (t, value of channel in telemetry)
    t0 = time.time()
    manual, holder = {}, {}

    def note_in(raw):
        try:
            d = json.loads(raw)
        except Exception:
            return
        if d.get("type") == "telemetry":
            got.append((time.time() - t0, int((d.get("channels") or {}).get(str(ch), 0))))

    def note_out(raw):
        try:
            d = json.loads(raw)
        except Exception:
            return
        if d.get("type") == "set_channels":
            for u in d.get("updates", []):
                if int(u["channel"]) == ch:
                    sent.append((time.time() - t0, int(u["value"])))
                manual[int(u["channel"])] = int(u["value"])

    def fake_engine(c):
        return int(max(1, 128 + 100 * math.sin((time.time() - t0) * 2 + c)))

    def tele():
        ws = holder.get("ws")
        if not ws:
            return
        chans = {str(c): fake_engine(c) for c in range(1, 12)}
        if not engine_wins:
            chans.update({str(c): v for c, v in manual.items()})
        chans = {k: v for k, v in chans.items() if v > 0}
        msg = {"type": "telemetry", "qlc_connected": True, "audio_enabled": True, "audio_paused_by_blackout": False,
               "audio_device": "mock", "audio_error": None, "config_version": 1, "config_source": "mock",
               "config_error": None, "bass": .5, "mid": .4, "high": .3, "beat": 0, "nodes_enabled": False,
               "nodes_fault": None, "nodes_guard": False, "channels": chans, "functions_version": 1}
        note_in(json.dumps(msg))
        holder["ws"].send(json.dumps(msg))

    browser = pw.chromium.launch()
    pg = browser.new_context(viewport={"width": vw, "height": vh}).new_page()
    pg.on("pageerror", lambda e: errs.append(str(e)))
    if mock:
        def handler(ws):
            holder["ws"] = ws
            ws.on_message(note_out)
            ws.send(json.dumps(SNAP))
        pg.route_web_socket("**/ws", handler)
    else:
        def on_ws(ws):
            ws.on("framesent", lambda p: note_out(p if isinstance(p, str) else p.decode("utf8", "ignore")))
            ws.on("framereceived", lambda p: note_in(p if isinstance(p, str) else p.decode("utf8", "ignore")))
        pg.on("websocket", on_ws)

    def pump(ms):
        end = time.time() + ms / 1000
        while time.time() < end:
            if mock:
                tele()
            pg.wait_for_timeout(33)

    pg.goto(url)
    pump(2000)
    sel = f'#fadersGrid input[data-global-ch="{ch}"]'
    box = pg.locator(sel).bounding_box()
    cx, y0, y1 = box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.35, box["y"] + box["height"] * 0.85
    before = pg.evaluate(f"document.querySelector('{sel}').value")
    pg.mouse.move(cx, y0)
    pg.mouse.down()
    pump(60)
    for i in range(1, 13):
        pg.mouse.move(cx, y0 + (y1 - y0) * i / 12)
        pump(33)
    pump(200)
    during = pg.evaluate(f"document.querySelector('{sel}').value")
    t_up = time.time() - t0
    pg.mouse.up()
    pump(2000)
    after = pg.evaluate(f"document.querySelector('{sel}').value")
    series = {ms: next((v for t, v in got if t - t_up >= ms / 1000), None) for ms in (0, 200, 500, 1000, 1500, 1900)}
    last_sent = sent[-1][1] if sent else None
    print(f"{label:6s} ch{ch}: before={before} during_drag_input={during} last_sent={last_sent} "
          f"input_after_2s={after} sent_msgs={len(sent)}")
    print(f"       telemetry value of ch{ch} N ms after release: {series}   errors={errs[:1]}")
    browser.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--static-dir", default="static")
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--channel", type=int, default=2)
    ap.add_argument("--engine-wins", action="store_true", help="mock only: fake server ignores manual values")
    ap.add_argument("--width", type=int, default=768)
    ap.add_argument("--height", type=int, default=860)
    a = ap.parse_args()
    base = a.base
    if a.mock:
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args, **kwargs):
                pass
        handler = functools.partial(Quiet, directory=a.static_dir)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}/index.html"
        urls = {"desk": base + "#desk", "page": base + "?page=faders"}
    else:
        print("REAL MODE: this moves a real DMX channel through the app. To release it afterwards,\n"
              "switch Audio Reactive OFF then ON in the app.\n")
        urls = {"desk": base.rstrip("/") + "/#desk", "page": base.rstrip("/") + "/?page=faders"}
    with sync_playwright() as pw:
        for label in ("desk", "page"):
            run_one(pw, urls[label], label, a.channel, a.mock, a.engine_wins, a.width, a.height)


if __name__ == "__main__":
    main()
