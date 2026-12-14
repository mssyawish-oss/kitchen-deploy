# HOW TO bubble (15 Dec 2026, Marcel): one small floating bubble app on every KDS that shows the pack/build charts.
# Marcel switches each chart group ON / LOCKED / OFF per screen on the /howto page. Charts live OUTSIDE the repo
# in BrunosServer/how-to/charts/<group>/ (jpg + names.json), so new charts need no app update and no dash deploy.
#   GET  /api/howto?app=1&id=..  the bubble polls this; a screen is known by the id its app sends (its IP if none)
#   GET  /howto/img/<group>/<f>  one chart picture
#   GET  /howto/apk              the newest app build (BrunosServer/how-to/serve/howto.apk + ver.json)
#   GET  /howto                  the switches page
#   POST /api/howto_set          {id, group, state} | {id, name} | {id, scale} | {id, forget:true} | {close_s}
import os, json, time, threading
from flask import Blueprint, request, jsonify, send_from_directory, abort, Response

howto_bp = Blueprint("howto", __name__)
HOWTO_DIR = os.environ.get("HOWTO_DIR") or r"C:\Users\User\BrunosServer\how-to"
GROUPS = [("burgers", "BURGERS"), ("fryer", "FRYER"), ("chicken", "CHICKEN"), ("salads", "SALADS")]
STATES = ("on", "locked", "off")
_lock = threading.Lock()
_seen = {}          # id -> {"t": last poll time, "v": app version code}  (memory only, so the config file is not rewritten every few seconds)


def _cfg_path(): return os.path.join(HOWTO_DIR, "config.json")


def _load():
    try:
        with open(_cfg_path(), encoding="utf-8") as f: c = json.load(f)
    except Exception: c = {}
    if not isinstance(c, dict): c = {}
    c.setdefault("devices", {}); c.setdefault("close_s", 60); c.setdefault("scale", 1.0)
    return c


def _save(c):
    tmp = _cfg_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(c, f, indent=1)
    os.replace(tmp, _cfg_path())


def _charts(group):
    d = os.path.join(HOWTO_DIR, "charts", group); out = []
    try:
        with open(os.path.join(d, "names.json"), encoding="utf-8") as f: names = json.load(f)
    except Exception:
        names = [{"file": x, "name": os.path.splitext(x)[0].upper()} for x in sorted(os.listdir(d)) if x.lower().endswith(".jpg")] if os.path.isdir(d) else []
    for n in names:
        fn = str(n.get("file", "")); p = os.path.join(d, fn)
        if fn and os.path.isfile(p): out.append({"name": str(n.get("name", "?")), "img": "/howto/img/%s/%s" % (group, fn), "v": int(os.path.getmtime(p))})
    return out


def _apk_ver():
    try:
        with open(os.path.join(HOWTO_DIR, "serve", "ver.json"), encoding="utf-8") as f: return json.load(f)
    except Exception: return {"code": 0, "name": ""}


@howto_bp.route("/api/howto")
def api_howto():
    ip = request.remote_addr or "?"
    did = (request.args.get("id") or "").strip()[:40] or ip
    with _lock:
        c = _load(); dev = c["devices"].get(did)
        if request.args.get("app"):
            if dev is None:
                model = (request.args.get("m") or "").strip()[:24]
                dev = c["devices"][did] = {"name": ("%s %s" % (model, ip)).strip(), "ip": ip, "groups": {}}; _save(c)
            elif dev.get("ip") != ip:
                dev["ip"] = ip; _save(c)
            try: ver = int(request.args.get("v") or 0)
            except Exception: ver = 0
            _seen[did] = {"t": time.time(), "v": ver}
    groups = []
    for key, label in GROUPS:
        st = ((dev or {}).get("groups") or {}).get(key, "off")
        if st not in ("on", "locked"): continue
        groups.append({"key": key, "label": label, "state": st, "charts": _charts(key) if st == "on" else []})
    return jsonify({"dev": (dev or {}).get("name", ip), "groups": groups, "close_s": c["close_s"],
                    "scale": (dev or {}).get("scale") or c["scale"], "apk": _apk_ver().get("code", 0)})


@howto_bp.route("/howto/img/<group>/<path:fn>")
def howto_img(group, fn):
    if group not in dict(GROUPS): abort(404)
    return send_from_directory(os.path.join(HOWTO_DIR, "charts", group), fn, max_age=0)


@howto_bp.route("/howto/apk")
def howto_apk():
    return send_from_directory(os.path.join(HOWTO_DIR, "serve"), "howto.apk", mimetype="application/vnd.android.package-archive",
                               as_attachment=True, download_name="HowTo.apk", max_age=0)


@howto_bp.route("/api/howto_cfg")
def api_howto_cfg():
    c = _load(); now = time.time(); devs = []
    for did, d in c["devices"].items():
        s = _seen.get(did)
        devs.append({"id": did, "ip": d.get("ip", ""), "name": d.get("name", did), "scale": d.get("scale") or c["scale"],
                     "groups": {k: (d.get("groups") or {}).get(k, "off") for k, _ in GROUPS},
                     "age": (int(now - s["t"]) if s else None), "ver": (s["v"] if s else None)})
    devs.sort(key=lambda d: d["name"].lower())
    return jsonify({"devices": devs, "groups": [{"key": k, "label": l, "n": len(_charts(k))} for k, l in GROUPS],
                    "close_s": c["close_s"], "apk": _apk_ver()})


@howto_bp.route("/api/howto_set", methods=["POST"])
def api_howto_set():
    j = request.get_json(silent=True) or {}
    with _lock:
        c = _load(); did = j.get("id")
        if did is not None:
            d = c["devices"].get(did)
            if d is None: return jsonify({"ok": False, "err": "unknown screen"}), 404
            if j.get("forget"): c["devices"].pop(did, None); _seen.pop(did, None)
            if "name" in j and str(j["name"]).strip(): d["name"] = str(j["name"]).strip()[:30]
            if j.get("group") in dict(GROUPS) and j.get("state") in STATES: d.setdefault("groups", {})[j["group"]] = j["state"]
            if "scale" in j:
                try: d["scale"] = round(max(0.5, min(3.0, float(j["scale"]))), 2)
                except Exception: pass
        if "close_s" in j:
            try: c["close_s"] = max(10, min(600, int(j["close_s"])))
            except Exception: pass
        _save(c)
    return jsonify({"ok": True})


PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HOW TO bubble</title><style>
body{font-family:Arial,Helvetica,sans-serif;background:#f4f4f4;margin:0;padding:18px;color:#141414}
h1{font-size:26px;margin:0 0 4px}p{margin:4px 0 14px;color:#444;font-size:16px;line-height:1.7}
table{border-collapse:collapse;background:#fff;border-radius:14px;overflow:hidden;box-shadow:0 1px 4px #0002;width:100%;max-width:1150px}
th,td{padding:10px 8px;text-align:center;border-bottom:1px solid #eee}th{font-size:17px}td.n{text-align:left;font-weight:bold;font-size:19px;padding-left:16px;white-space:nowrap}
td.n small{display:block;font-weight:normal;color:#888;font-size:12px;margin:2px 0}
button.s{width:100%;min-width:110px;padding:14px 4px;border:0;border-radius:10px;color:#fff;font-weight:bold;font-size:18px;cursor:pointer}
.on{background:#229650}.locked{background:#e6961a}.off{background:#aaa}
.lnk{background:none;border:0;color:#06c;font-size:13px;cursor:pointer;padding:0;margin-right:12px}
.key span{display:inline-block;padding:2px 10px;border-radius:8px;color:#fff;font-weight:bold;margin:0 4px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}
</style></head><body><h1>HOW TO bubble - which charts each screen shows</h1>
<p class="key">Tap a box to change it. <span class="on">ON</span> staff can open the charts. <span class="locked">LOCKED</span> the button shows, but will not open. <span class="off">OFF</span> not shown at all.<br>A screen with everything OFF has no bubble. Changes reach the screen in a few seconds.</p>
<table id="t"></table><p id="foot" style="margin-top:14px;font-size:14px"></p>
<script>
const NEXT={on:'locked',locked:'off',off:'on'};
async function set(b){await fetch('/api/howto_set',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});load()}
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function load(){let c;try{c=await (await fetch('/api/howto_cfg',{cache:'no-store'})).json()}catch(e){return}
 let h='<tr><th></th>'+c.groups.map(g=>'<th>'+g.label+'<br><small style="font-weight:normal;color:#888">'+g.n+' charts</small></th>').join('')+'</tr>';
 if(!c.devices.length)h+='<tr><td colspan="'+(c.groups.length+1)+'" style="padding:30px;color:#888">No screens yet. A screen appears here the first time its HOW TO bubble starts.</td></tr>';
 c.devices.forEach((d,i)=>{const live=d.age!==null&&d.age<30;h+='<tr><td class="n">'+esc(d.name)+'<small><span class="dot" style="background:'+(live?'#229650':'#c33')+'"></span>'+(live?'bubble running':'bubble not answering')+' - '+esc(d.ip)+'</small>'+
  '<button class="lnk" onclick="ren('+i+')">rename</button><button class="lnk" onclick="sz('+i+',-0.1)">smaller</button><button class="lnk" onclick="sz('+i+',0.1)">bigger</button><button class="lnk" onclick="fg('+i+')">remove</button></td>'+
  c.groups.map(g=>'<td><button class="s '+d.groups[g.key]+'" onclick="tg('+i+',\\''+g.key+'\\')">'+d.groups[g.key].toUpperCase()+'</button></td>').join('')+'</tr>'});
 window.D=c.devices;document.getElementById('t').innerHTML=h;
 document.getElementById('foot').textContent='An open chart closes by itself after '+c.close_s+' seconds. Newest app on the Lenovo: '+(c.apk.name||'none')+'.';}
function tg(i,g){const d=D[i];set({id:d.id,group:g,state:NEXT[d.groups[g]]})}
function ren(i){const n=prompt('Name for this screen',D[i].name);if(n)set({id:D[i].id,name:n})}
function sz(i,by){set({id:D[i].id,scale:Math.round((D[i].scale+by)*10)/10})}
function fg(i){if(confirm('Remove '+D[i].name+' from this list? If its bubble is still running it comes back with everything OFF.'))set({id:D[i].id,forget:true})}
load();setInterval(load,10000);
</script></body></html>"""


@howto_bp.route("/howto")
def howto_page():
    return Response(PAGE, mimetype="text/html")
