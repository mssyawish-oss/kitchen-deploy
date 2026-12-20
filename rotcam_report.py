# Nightly rotisserie camera accuracy report (READ-ONLY: never touches the stock count).
# Matches every probe credit against the oven camera's door visits, explains each mismatch, cuts a short
# recorder clip around it, re-watches that recording every 3 s ("second look"), and writes
#   reports/rotcam/<YYYY-MM-DD>/index.html  (+ clips/, shots/, summary.json)   and reports/rotcam/history.json
# Run:  python rotcam_report.py [YYYY-MM-DD] [--no-clips] [--notify]
# TIMING: a probe credit lands 5 s to several minutes AFTER the row physically leaves (credits up to ~16 min late
# were seen), so everything is anchored on the camera's door-visit times, and searches look BACK from a credit.
import os, sys, json, time, glob, shutil, subprocess, urllib.parse, urllib.request, ssl, html, io, threading
from datetime import datetime, timedelta

BASE = os.environ.get("ROTCAM_BASE") or os.path.dirname(os.path.abspath(__file__))   # override only for testing
LOGS = os.path.join(BASE, "daily_logs")
OUT_ROOT = os.environ.get("ROTCAM_OUT") or os.path.join(BASE, "reports", "rotcam")
KEEP_DAYS = 30
STRONG_AFTER = 300      # credit within 5 min of the door shutting = that visit
LATE_AFTER = 1200       # up to 20 min = a late credit for that visit
EARLY = 30              # a credit can't come before the door opened (30 s clock slack)
BENCH_MIN = 0.04


def _ld(path):
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try: out.append(json.loads(line))
                    except Exception: pass
    except FileNotFoundError: pass
    return out


def _sec(ms): return ms / 1000.0 if ms and ms > 1e11 else float(ms or 0)
def _hm(t): return datetime.fromtimestamp(t).strftime("%-I:%M %p" if os.name != "nt" else "%#I:%M %p").lower()
def _hms(t): return datetime.fromtimestamp(t).strftime("%H:%M:%S")


def _db():
    try:
        with open(os.path.join(BASE, "kitchen_data.json"), encoding="utf-8") as fh: return json.load(fh)
    except Exception: return {}


def _ffmpeg(db):
    c = [(db.get("ffmpeg_path") or "").strip(), shutil.which("ffmpeg") or ""]
    home = os.path.expanduser("~")
    for pat in ("C:/ffmpeg*/bin/ffmpeg.exe", "C:/Program Files/ffmpeg*/bin/ffmpeg.exe", home + "/ffmpeg*/bin/ffmpeg.exe",
                home + "/AppData/Local/Microsoft/WinGet/Packages/*/*/bin/ffmpeg.exe"):
        c += glob.glob(pat)
    return next((x for x in c if x and os.path.exists(x)), None)


def _bench(shot_path):
    """cooked-chicken colour gained on the bench tray (after half minus before half of a saved shot)."""
    try:
        import numpy as np
        from PIL import Image
        im = Image.open(shot_path).convert("RGB")
        def f(h):
            a = np.asarray(h.crop((45, 150, 235, 210)).convert("HSV"), dtype=np.float32)
            H = a[..., 0] * (360 / 255.); S = a[..., 1] / 255.; V = a[..., 2] / 255.
            return float(((H >= 8) & (H <= 38) & (S >= .45) & (V >= .35)).mean())
        return f(im.crop((384, 0, 768, 256))) - f(im.crop((0, 0, 384, 256)))
    except Exception:
        return None


# ───────────────────────────── matching ─────────────────────────────
def build(day, db):
    credits = [e for e in _ld(os.path.join(LOGS, "pulls", day + ".jsonl")) if e.get("kind") in (None, "pull") and e.get("probe")]
    notes = [e for e in _ld(os.path.join(LOGS, "pulls", day + ".jsonl")) if e.get("kind") not in (None, "pull")]
    visits = [e for e in _ld(os.path.join(LOGS, "rotcam", day + ".jsonl")) if (e.get("door") or 0) >= 10]
    cooks = sorted(e.get("time", "") for e in _ld(os.path.join(LOGS, "cooks", day + ".jsonl")))
    first_cook = datetime.fromisoformat(cooks[0]).timestamp() if cooks else None
    for v in visits:
        v["a"] = _sec(v["t0"]); v["b"] = _sec(v["ts"]); v["credits"] = []
        if v.get("bench") is None and v.get("shot"):
            v["bench"] = _bench(os.path.join(BASE, "rotcam_local_shots", v["shot"]))
    pv = {}
    for e in db.get("pull_verify_log") or []:          # only these keys are read: no settings, no secrets
        if isinstance(e, dict) and e.get("pull_ts"): pv[int(e["pull_ts"])] = {k: e.get(k) for k in ("decision", "local_left", "camera", "probe_says")}
    cfg = db.get("rotcam_config") or {}
    hours = (cfg.get("local_start") or "06:00", cfg.get("local_end") or "22:00")
    rows = []
    for c in sorted(credits, key=lambda e: e["ts"]):
        t = _sec(c["ts"]); cr = {"t": t, "probe": c.get("probe"), "counted": c.get("counted", True) is not False,
                                 "verify": pv.get(int(c["ts"])), "late": False}
        strong = [v for v in visits if v["a"] - EARLY <= t <= v["b"] + STRONG_AFTER]
        late = [v for v in visits if v["b"] + STRONG_AFTER < t <= v["b"] + LATE_AFTER and v["door"] >= 20]
        hit = max(strong, key=lambda v: (v["kind"] == "pull", v["a"])) if strong else (max(late, key=lambda v: v["a"]) if late else None)
        if hit is not None:
            cr["late"] = not strong; hit["credits"].append(cr)
        else:
            rows.append({"type": "miss", "t": t, "a": t - 180, "b": t + 30, "credits": [cr], "visit": None})
    for v in visits:
        if v["credits"]:
            real = [c for c in v["credits"] if c["counted"]]
            if v["kind"] == "pull":
                typ = "match" if real else "undo_but_cam"
            else:
                typ = "miss" if real else "agree_none"
            rows.append({"type": typ, "t": v["a"], "a": v["a"], "b": v["b"], "credits": v["credits"], "visit": v})
        elif v["kind"] == "pull":
            rows.append({"type": "cam_only", "t": v["a"], "a": v["a"], "b": v["b"], "credits": [], "visit": v})
    rows.sort(key=lambda r: r["t"])
    for r in rows:
        r["cause"] = _cause(r, visits, first_cook, hours, notes)
        if r["type"] == "cam_only" and r["cause"].startswith("before the first cooked"): r["type"] = "loading"
    return rows, visits


def _in_hours(t, hours):
    hm = datetime.fromtimestamp(t).strftime("%H:%M"); return hours[0] <= hm <= hours[1]


def _cause(r, visits, first_cook, hours, notes):
    v = r["visit"]; why = []
    if r["type"] == "match":
        n = len([c for c in r["credits"] if c["counted"]])
        if n >= 2: why.append("%d probe rows in one visit; the camera counts a visit as 1" % n)
        if any(c["late"] for c in r["credits"]): why.append("probe count came late (%d min after the door shut)" % round((max(c["t"] for c in r["credits"]) - r["b"]) / 60))
        return "; ".join(why)
    if r["type"] == "agree_none":
        return "probe credit was taken back (re-seated) and the camera also saw no row leave: both agree"
    if r["type"] == "undo_but_cam":
        return "the +4 was taken back, but the camera saw a row leave on this visit: check the clip, the take-back may be wrong"
    if r["type"] == "miss":
        c = r["credits"][0]
        if c.get("verify") and c["verify"].get("decision") in ("undo", "ask"):
            why.append("pull check said '%s' (probe %s, photo %s)" % (c["verify"]["decision"], c["verify"].get("probe_says"), c["verify"].get("camera")))
        if v is None:
            if not _in_hours(c["t"], hours): why.insert(0, "camera off at that time (watches %s to %s)" % hours)
            elif not [x for x in visits if abs(x["a"] - c["t"]) < 3600]: why.insert(0, "camera logged nothing for an hour around it: likely blind or offline")
            else: why.insert(0, "camera saw no door visit in the 20 min before: view blocked, row taken very fast, or the probe moved without a row")
            return "; ".join(why)
        if v.get("why") == "nothing cooked yet": why.insert(0, "treated as morning loading (no chicken cooked yet today)")
        elif v["door"] < 30: why.insert(0, "door only seen open %d s: row taken fast or someone blocked the view" % v["door"])
        elif v["p"] >= 0.3: why.insert(0, "camera unsure (score %.2f, needs 0.50)" % v["p"])
        else: why.insert(0, "camera saw the door open %d s but no row leave (score %.2f): rows reshuffled or probe re-seated" % (v["door"], v["p"]))
        return "; ".join(why)
    # camera only
    if first_cook and v["a"] < first_cook: return "before the first cooked chicken today: oven loading"
    asked = [n for n in notes if n.get("kind") in ("row_add", "ask_no") and "camera" in str(n.get("note", "")) and v["b"] <= _sec(n["ts"]) <= v["b"] + 6 * 3600]
    tail = ""
    if asked: tail = "; staff answered: " + ("Add 4" if asked[0].get("kind") == "row_add" else "No")
    b = v.get("bench")
    if b is not None and b > BENCH_MIN: return "chicken put on the bench and no probe counted it: likely a row with no probe" + tail
    if v["door"] >= 300: return "door open %d min: cleaning or loading?" % round(v["door"] / 60) + tail
    return "camera thinks a row left (score %.2f) but nothing on the bench: check the clip" % v["p"] + tail


# ───────────────────────────── recorder clips + second look ─────────────────────────────
def _rec(db):
    cams = db.get("cameras") or []
    rid = str((db.get("settings") or {}).get("rot_cam_id") or "dca23f9f")
    cam = next((c for c in cams if isinstance(c, dict) and c.get("id") == rid), None) or {}
    base = db.get("camera_config") or {}
    return (str(cam.get("ip") or base.get("ip") or "").strip(), cam.get("user") or base.get("user") or "",
            cam.get("pass") or base.get("pass") or "", int(cam.get("channel") or 8))


def fetch_dav(db, a, b, dest):
    ip, user, pw, ch = _rec(db)
    if not (ip and user): return "no recorder login"
    t1 = datetime.fromtimestamp(a); t2 = datetime.fromtimestamp(b)
    url = "https://%s/cgi-bin/loadfile.cgi?action=startLoad&channel=%d&startTime=%s&endTime=%s" % (
        ip, ch, urllib.parse.quote(t1.strftime("%Y-%m-%d %H:%M:%S")), urllib.parse.quote(t2.strftime("%Y-%m-%d %H:%M:%S")))
    r = subprocess.run(["curl", "-sk", "--digest", "-u", "%s:%s" % (user, pw), "-m", "180", "-o", dest, "-w", "%{http_code}", url],
                       capture_output=True, text=True, timeout=200)
    if not r.stdout.startswith("200") or not os.path.exists(dest) or os.path.getsize(dest) < 50000:
        return "recorder said %s" % r.stdout[:3]
    return ""


def to_mp4(ff, dav, mp4):
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", dav, "-vf", "scale=640:-2", "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "30", "-an", "-movflags", "+faststart", mp4], capture_output=True, text=True, timeout=300)
    return "" if os.path.exists(mp4) and os.path.getsize(mp4) > 10000 else ("ffmpeg: " + r.stderr[-120:])


def _engine_ns():
    src = open(os.path.join(BASE, "dashboard_app.py"), encoding="utf-8").read()
    a = src.index("# ── LOCAL ROTISSERIE WATCHER"); b = src.index("def _rl_log")
    g = {"__file__": os.path.join(BASE, "dashboard_app.py"), "time": time, "json": json, "os": os, "datetime": datetime,
         "threading": threading, "_rotcam_cfg": lambda: {}, "db": {}, "probe_lock": threading.Lock(), "probe_temps": {}, "_oven_c": lambda: None}
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()): exec(src[a:b], g)
    return g


def second_look(ff, dav, a, ns, every=3.0):
    """Re-watch the recording one frame every `every` s with the dash's own visit rule. -> (pull?, best score, note)"""
    from PIL import Image
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-i", dav, "-vf", "fps=1/%g,scale=768:512" % every,
                        "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "4", "-"], capture_output=True, timeout=300)
    data = r.stdout; frames = []; i = 0
    while True:
        s = data.find(b"\xff\xd8", i)
        if s < 0: break
        e = data.find(b"\xff\xd9", s)
        if e < 0: break
        frames.append(data[s:e + 2]); i = e + 2
    if len(frames) < 10: return None, None, "recording too short to re-check"
    import contextlib
    model = json.load(open(os.path.join(BASE, "static", "rotcam_local_model.json"), encoding="utf-8"))
    import numpy as np
    from collections import Counter
    eng = ns["_RotLocal"](model)
    T = (np.asarray(model["t1"], np.float32), np.asarray(model["t2"], np.float32)); R = 40; K1, K2 = ns["RL_KNOB1"], ns["RL_KNOB2"]
    offs = Counter()
    for jb in frames[::3]:                                   # where do the door knobs sit in this recording? (most common firm find)
        g = np.pad(np.asarray(Image.open(io.BytesIO(jb)).convert("L"), np.float32), R, mode="edge")
        sc = np.minimum(ns["_rl_nmap"](g, T[0], K1[0] + R, K1[1] + R, R), ns["_rl_nmap"](g, T[1], K2[0] + R, K2[1] + R, R))
        iy, ix = np.unravel_index(int(sc.argmax()), sc.shape)
        if sc[iy, ix] >= 0.5: offs[(int(ix) - R, int(iy) - R)] += 1
    if not offs: return None, None, "door knobs not found on the recording (view blocked?)"
    dx, dy = offs.most_common(1)[0][0]
    evs = []
    for k, jb in enumerate(frames):
        im = Image.open(io.BytesIO(jb)).convert("RGB")
        if dx or dy: im = im.crop((dx, dy, dx + 768, dy + 512))
        evs += eng.step(im, a + k * every)
    evs += eng._finish() if eng.v and eng.clear else []
    evs = [e for e in evs if e["door"] >= 10]
    if not evs: return False, 0.0, "no door visit seen on the recording"
    best = max(evs, key=lambda e: e["p"])
    return best["kind"] == "pull", best["p"], "%s, score %.2f, door %d s" % ("row out" if best["kind"] == "pull" else "no row out", best["p"], best["door"])


# ───────────────────────────── report ─────────────────────────────
LABEL = {"match": ("Both saw it", "#1f7a3a"), "miss": ("Probe counted, camera missed", "#b8860b"),
         "cam_only": ("Camera only", "#2a62b8"), "loading": ("Oven loading", "#555"), "agree_none": ("Both: no row", "#555"), "undo_but_cam": ("Taken back, camera saw a row", "#b3261e")}


def run(day, clips=True, notify=False):
    db = _db(); rows, visits = build(day, db)
    out = os.path.join(OUT_ROOT, day); os.makedirs(os.path.join(out, "clips"), exist_ok=True); os.makedirs(os.path.join(out, "shots"), exist_ok=True)
    probe_visits = [r for r in rows if r["type"] in ("match", "miss")]
    seen = [r for r in probe_visits if r["type"] == "match"]
    probe_rows = sum(len([c for c in r["credits"] if c["counted"]]) for r in probe_visits)
    cam_only = [r for r in rows if r["type"] == "cam_only"]
    likely = [r for r in cam_only if "likely a row with no probe" in r["cause"]]
    bad = [r for r in rows if r["type"] in ("miss", "cam_only", "undo_but_cam")]
    ff = _ffmpeg(db) if clips else None; ns = None
    for k, r in enumerate(bad):
        v = r["visit"]
        if v and v.get("shot") and os.path.exists(os.path.join(BASE, "rotcam_local_shots", v["shot"])):
            shutil.copy(os.path.join(BASE, "rotcam_local_shots", v["shot"]), os.path.join(out, "shots", v["shot"])); r["shot"] = "shots/" + v["shot"]
        if not ff: continue
        a = r["a"] - 90; b = min(r["b"] + 90, r["a"] + 300)                 # 1.5 min before the door opened .. 1.5 min after it shut
        name = "%s_%s" % (datetime.fromtimestamp(r["t"]).strftime("%H%M%S"), r["type"])
        dav = os.path.join(out, "clips", name + ".dav")
        try:
            err = fetch_dav(db, a, b, dav)
            if not err: err = to_mp4(ff, dav, os.path.join(out, "clips", name + ".mp4"))
            if not err:
                r["clip"] = "clips/%s.mp4" % name; r["clip_from"] = a
                try:
                    ns = ns or _engine_ns(); pull, p, note = second_look(ff, dav, a, ns); r["second"] = note; r["second_pull"] = pull
                except Exception as e: r["second"] = "re-check failed: %s" % str(e)[:60]
            else: r["clip_err"] = err
        except Exception as e: r["clip_err"] = str(e)[:80]
        finally:
            try: os.remove(dav)
            except OSError: pass
    summ = {"day": day, "probe_visits": len(probe_visits), "probe_rows": probe_rows, "seen": len(seen),
            "pct": round(100 * len(seen) / len(probe_visits)) if probe_visits else None, "cam_only": len(cam_only), "cam_only_likely": len(likely),
            "to_check": len(bad), "made": int(time.time())}
    summ["seen_after"] = len(seen) + len([r for r in probe_visits if r["type"] == "miss" and r.get("second_pull")])   # after re-watching the recording
    hist_p = os.path.join(OUT_ROOT, "history.json")
    try: hist = json.load(open(hist_p, encoding="utf-8"))
    except Exception: hist = {}
    hist[day] = {k: summ[k] for k in ("probe_visits", "probe_rows", "seen", "cam_only", "cam_only_likely", "to_check")}
    json.dump(hist, open(hist_p, "w", encoding="utf-8"), indent=1)
    tv = sum(h["probe_visits"] for h in hist.values()); ts = sum(h["seen"] for h in hist.values())
    summ["running_pct"] = round(100 * ts / tv) if tv else None; summ["running_days"] = len(hist)
    json.dump({"summary": summ, "rows": [{k: x for k, x in r.items() if k != "visit"} for r in rows]}, open(os.path.join(out, "summary.json"), "w", encoding="utf-8"), indent=1, default=str)
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh: fh.write(_html(day, summ, rows, hist))
    _prune()
    if notify: _notify(db, day, summ)
    return summ


def _html(day, s, rows, hist):
    e = html.escape; d = datetime.strptime(day, "%Y-%m-%d").strftime("%a %d %b")
    def card(r):
        lab, col = LABEL[r["type"]]
        cr = ", ".join("P%s %s%s" % (c["probe"], _hm(c["t"]), "" if c["counted"] else " (taken back)") for c in r["credits"]) or "no probe count"
        v = r["visit"]; cam = ("door %d s, score %.2f, %s" % (v["door"], v["p"], "row out" if v["kind"] == "pull" else "no row out")) if v else "no door visit"
        x = '<div class="c"><div class="h"><b style="background:%s">%s</b> %s</div>' % (col, lab, e(_hm(r["t"])))
        x += '<div>Probe: %s<br>Camera: %s</div>' % (e(cr), e(cam))
        if r.get("cause"): x += '<div class="why">%s</div>' % e(r["cause"])
        if r.get("second"): x += '<div class="sl">Second look at the recording (every 3 s): %s</div>' % e(r["second"])
        if r.get("clip"): x += '<video controls preload="none" playsinline src="%s"></video><div class="sm">Clip starts %s (1.5 min before the door opened)</div>' % (e(r["clip"]), _hms(r["clip_from"]))
        elif r.get("clip_err"): x += '<div class="sm">No clip: %s</div>' % e(r["clip_err"])
        if r.get("shot"): x += '<img src="%s" loading="lazy">' % e(r["shot"])
        return x + "</div>"
    bad = [r for r in rows if r["type"] in ("miss", "cam_only", "undo_but_cam")]
    good = [r for r in rows if r["type"] in ("match", "agree_none", "loading")]
    days = sorted(hist)[-14:]
    trend = "".join("<tr><td>%s</td><td>%d</td><td>%d</td><td>%s</td><td>%d</td></tr>" % (
        datetime.strptime(k, "%Y-%m-%d").strftime("%a %d %b"), hist[k]["probe_visits"], hist[k]["seen"],
        ("%d%%" % round(100 * hist[k]["seen"] / hist[k]["probe_visits"])) if hist[k]["probe_visits"] else "-", hist[k]["cam_only"]) for k in reversed(days))
    pct = lambda x: "-" if x is None else "%d%%" % x
    return """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Oven camera %s</title><style>
body{font:15px/1.4 -apple-system,Segoe UI,Arial;margin:0;background:#111;color:#eee}main{max-width:820px;margin:auto;padding:12px}
h1{font-size:20px;margin:6px 0}.k{display:flex;gap:8px;flex-wrap:wrap}.k div{background:#222;border-radius:10px;padding:10px 12px;flex:1;min-width:120px}
.k b{font-size:24px;display:block}.c{background:#1c1c1c;border-radius:10px;padding:10px;margin:10px 0}.h b{color:#fff;padding:2px 8px;border-radius:6px;font-weight:600}
.why{color:#ffd479;margin-top:4px}.sl{color:#9fd1ff;margin-top:4px}.sm{color:#999;font-size:12px}video,img{width:100%%;border-radius:8px;margin-top:6px}
table{width:100%%;border-collapse:collapse}td,th{padding:4px;border-bottom:1px solid #333;text-align:left}details{margin-top:10px}a{color:#9fd1ff}
</style></head><body><main><h1>Oven camera report: %s</h1>
<div class="k"><div><b>%d</b>probe rows (%d visits)</div><div><b>%d</b>camera saw (%s)</div><div><b>%d</b>after re-watching the recording</div><div><b>%d</b>camera only (%d likely real)</div><div><b>%s</b>last %d days</div></div>
<h2>To check (%d)</h2>%s<details><summary>Matched (%d)</summary>%s</details>
<h2>By day</h2><table><tr><th>Day</th><th>Probe visits</th><th>Camera saw</th><th>%%</th><th>Camera only</th></tr>%s</table>
<p class="sm">Read-only: this report never changes the chicken count. Probe counts land seconds to minutes after a row comes out, so matching starts from the camera's door times and looks back from each probe count. Made %s.</p>
</main></body></html>""" % (d, d, s["probe_rows"], s["probe_visits"], s["seen"], pct(s["pct"]), s["seen_after"], s["cam_only"], s["cam_only_likely"],
                            pct(s["running_pct"]), s["running_days"], len(bad), "".join(card(r) for r in bad) or "<p>Nothing to check.</p>",
                            len(good), "".join(card(r) for r in good), trend, datetime.fromtimestamp(s["made"]).strftime("%d %b %H:%M"))


def _prune():
    cut = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    for p in glob.glob(os.path.join(OUT_ROOT, "20*-*-*")):
        if os.path.basename(p) < cut: shutil.rmtree(os.path.join(p, "clips"), ignore_errors=True)   # keep the page + numbers, drop old video


def _notify(db, day, s):
    cfg = db.get("rotcam_config") or {}
    topic = (cfg.get("report_ntfy") or (db.get("tables_watch") or {}).get("ntfy_topic") or "").strip()
    if not topic: print("report: no ntfy topic set"); return
    link = (cfg.get("report_url") or "http://100.78.13.5:8080/rotcam_report") + "/" + day + "/"
    msg = "Probes %d rows, camera saw %d of %d visits (%s). Camera only: %d. To check: %d." % (
        s["probe_rows"], s["seen"], s["probe_visits"], "-" if s["pct"] is None else "%d%%" % s["pct"], s["cam_only"], s["to_check"])
    hdr = {"Title": "Oven camera report " + datetime.strptime(day, "%Y-%m-%d").strftime("%a %d %b"), "Tags": "chicken", "Click": link, "Actions": "view, Open report, " + link}
    hdr = {k: v.encode("ascii", "ignore").decode() for k, v in hdr.items()}
    res = "failed"
    for i in range(4):                                   # ntfy.sh sometimes answers 500: try again (0, 1, 3, 6 min)
        if i: time.sleep(60 * i)
        try:
            ctx = ssl.create_default_context()
            req = urllib.request.Request("https://ntfy.sh/" + urllib.parse.quote(topic), data=msg.encode(), headers=hdr, method="PUT")
            with urllib.request.urlopen(req, timeout=15, context=ctx) as r: r.read()
            res = "sent"; break
        except Exception as e: res = "failed: " + str(e)[:100]
    print("report: phone notice", res)
    try:
        os.makedirs(OUT_ROOT, exist_ok=True)
        with open(os.path.join(OUT_ROOT, "notify.log"), "a", encoding="utf-8") as f:
            f.write("%s %s try %d: %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), day, i + 1, res))
    except Exception: pass


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    day = args[0] if args else datetime.now().strftime("%Y-%m-%d")
    s = run(day, clips="--no-clips" not in sys.argv, notify="--notify" in sys.argv)
    print(json.dumps(s))
