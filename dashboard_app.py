"""Kitchen Operations Dashboard v2"""
import asyncio, threading, json, os, sys, socket, smtplib, time, urllib.request, urllib.parse, ssl, base64, re, copy, shutil, subprocess, math
from datetime import date, datetime, timedelta, timezone

# macOS/python.org ships without root certs — use certifi's CA bundle so HTTPS (Square) + SMTP TLS (email) verify.
try:
    import certifi; SSL_CTX=ssl.create_default_context(cafile=certifi.where())
except Exception: SSL_CTX=ssl.create_default_context()
from email.mime.text import MIMEText
from flask import Flask, Response, request, jsonify, send_file, session, redirect

PRINTER_PORT = 9100
BASE_DIR     = os.path.dirname(os.path.abspath(__file__))   # all data lives next to this script (portable to any machine)
HISTORY_FILE = os.path.join(BASE_DIR, "bbq_history.json")
DATA_FILE    = os.path.join(BASE_DIR, "kitchen_data.json")

LOAD_STATE={"warning":""}   # set when the data file was damaged and a backup was used; shown on every screen

def _data_ok(d):
    """Real kitchen data has a menu, recipes or staff in it. A blank start has none of them."""
    return isinstance(d,dict) and bool(d.get("products") or d.get("recipes") or d.get("staff"))

def _read_data(path):
    try:
        with open(path,encoding="utf-8") as f: return json.load(f)
    except Exception as e:
        print(f"Load error ({os.path.basename(path)}): {e}"); return None

def _durable_copy(src,dst):
    """Copy that is really on the disk before it takes the new name, so a power cut can't leave a file of zeros."""
    tmp=dst+".tmp"
    shutil.copyfile(src,tmp)
    with open(tmp,"rb+") as f: os.fsync(f.fileno())
    os.replace(tmp,dst)

def _recovery_sources():
    bdir=os.path.join(BASE_DIR,"backups")
    try: names=sorted((f for f in os.listdir(bdir) if f.startswith("kitchen_data_") and f.endswith(".json")),reverse=True)
    except Exception: names=[]
    return [DATA_FILE+".bak"]+[os.path.join(bdir,f) for f in names]

def load_data():
    """A damaged or blanked file must never bring the dash up empty (9 Nov 2026: a hard restart left zeros in the file
    and in .bak, the dash started blank and went on saving blank). Falls back to the newest backup that is really usable."""
    d=_read_data(DATA_FILE) if os.path.exists(DATA_FILE) else None
    if _data_ok(d): return d
    for src in _recovery_sources():
        if not os.path.exists(src): continue
        b=_read_data(src)
        if not _data_ok(b): continue
        try:
            if os.path.exists(DATA_FILE):
                shutil.copyfile(DATA_FILE,DATA_FILE+".bad-"+datetime.now().strftime("%Y%m%d-%H%M%S"))
            _durable_copy(src,DATA_FILE)
        except Exception as e: print(f"Recovery copy failed: {e}")
        when=datetime.fromtimestamp(os.path.getmtime(src)).strftime("%a %d %b %I:%M%p")
        LOAD_STATE["warning"]=f"The dash data was damaged and has been restored from the backup of {when}. Changes after that time are gone."
        print("RECOVERED:",src,LOAD_STATE["warning"])
        return b
    if isinstance(d,dict): return d
    return {"suppliers":[],"products":[],"recipes":[],"packdown_tasks":[],"packdown_log":[],"service_alerts":[],"quiet_jobs":[],"email_config":{},"staff":[]}

_save_lock=threading.RLock()
# A failed save used to print to a console nobody reads and carry on — settings/stock would silently
# revert with no warning. Now every failure is recorded here, shipped on /temps, and shown on screen.
SAVE_STATE={"error":"","since":0.0,"fails":0,"last_ok":0.0}
_BAK_EVERY=600   # keep a rolling .bak of the last good file, at most this often
def save_data(data):
    # compact (no indent → much smaller/faster write) + atomic replace so a crash mid-write can't corrupt the file.
    # Serialized: parallel auto-trace reads can call this concurrently, so one dump/replace at a time.
    with _save_lock:
        def _fail(msg):
            SAVE_STATE["fails"]+=1; SAVE_STATE["error"]=str(msg)[:200]
            if not SAVE_STATE["since"]: SAVE_STATE["since"]=time.time()
            print(f"Save error:{msg}")
        s=None
        for _try in range(5):
            try: s=json.dumps(data,separators=(",",":")); break
            except RuntimeError: time.sleep(0.02)   # another thread mutated a dict mid-dump → retry
            except Exception as e: _fail(e); return
        if s is None:                                 # couldn't get a clean snapshot this round
            _fail("could not serialise (5 retries)"); return
        try:
            tmp=DATA_FILE+".tmp"
            with open(tmp,"w",encoding="utf-8") as f:
                f.write(s); f.flush(); os.fsync(f.fileno())   # on the disk BEFORE the rename, or a power cut leaves zeros
            now=time.time()
            try:    # roll a backup of the CURRENT good file before replacing it
                if os.path.exists(DATA_FILE) and now-getattr(save_data,"_bak_at",0)>_BAK_EVERY:
                    save_data._bak_at=now
                    if _data_ok(_read_data(DATA_FILE)): _durable_copy(DATA_FILE,DATA_FILE+".bak")   # never replace a good .bak with a bad file
            except Exception: pass
            for _r in range(8):     # Windows refuses the swap while another program is reading the file
                try: os.replace(tmp,DATA_FILE); break   # (seen 13 + 14 Nov: 27 'Access is denied') -> retry briefly
                except PermissionError:
                    if _r==7: raise
                    time.sleep(0.25)
            SAVE_STATE.update({"error":"","since":0.0,"fails":0,"last_ok":now})
        except Exception as e: _fail(e)

db = load_data()
# food-watcher history is capped at 150 entries (Marcel 15 Nov) - trim an old big log straight away, photos too
if len(db.get("foodwatch_log") or [])>150:
    for _o in db["foodwatch_log"][:-150]:
        try:
            if _o.get("img"): os.remove(os.path.join(BASE_DIR,"foodwatch_log",_o["img"]))
        except Exception: pass
    db["foodwatch_log"]=db["foodwatch_log"][-150:]
probe_temps={1:None,2:None,3:None,4:None}
probe_names={1:"Probe 1",2:"Probe 2",3:"Probe 3",4:"Probe 4"}
probe_lock=threading.Lock()
settings={"cooked_temp":80.0,"almost_temp":70.0,"overdone_temp":90.0,"use_by_minutes":90,"quality_minutes":90,"printer_ip":"192.168.0.151","bbq_drop_minutes":70,"fried_drop_minutes":15,"bbq_pieces":4,"fried_pieces":18,"probe_pull_temp":60.0,"probe_count_temp":75.0,"probe_confirm_secs":15,"probe_pull_drop":12.0,"probe_pull_rate":3.0,"probe_offline_mins":10,"standby_steady":True,"standby_after_secs":60,"shadow_band":74.0,"shadow_drop":8.0,"shadow_climb":6.0,"shadow_floor":45.0,"probe_silent_secs":90,"probe_out_on":True,"probe_out_spread":1.0,"probe_out_mins":10,"probe_out_steady":0.5,"probe_out_min":12.0,"probe_out_max":38.0,"probe_hot_c":45.0,"probe_flat_pct":10}
probe_state={i:{"status":"idle","alerted":False,"printed":False,"peak_temp":None,"removed":False,"removal_timer":None,"cook_start":None,"cycle_min":None,"low_since_pull":None,"pull_pending_at":None,"pull_min":None,"last_val":None,"last_change_at":0.0} for i in range(1,5)}
SERVER_BOOT_ID=int(time.time())   # changes on every (re)start → clients watching this auto-reload when the server comes back, so a restart on ONE device clears the "update ready" bar + loads new code on ALL devices
state_lock=threading.Lock()
data_lock=threading.Lock()
# restore probe settings + probe names from the last run (they used to reset to defaults on restart)
settings.update({k:v for k,v in (db.get("probe_settings") or {}).items() if k in settings})
for _k,_v in (db.get("probe_names") or {}).items():
    try:
        _i=int(_k)
        if 1<=_i<=4: probe_names[_i]=str(_v)[:30]
    except (TypeError,ValueError): pass
timer_triggers={1:False,2:False,3:False,4:False}

# ── shared batch timers (state lives in db so every device sees the same countdown) ──
_MIN_TIMERS=4     # the four fixed slots (one per probe — trigger_timer_start indexes these directly)
_MAX_TIMERS=24    # sanity cap so a runaway loop can't grow the board forever (was 12; 18 Dec 2026 a busy day filled all 12)
def _default_timers():
    s=settings["use_by_minutes"]*60
    return [{"id":i,"label":"Batch %d"%(i+1),"total":s,"remaining":s,"running":False,"end_at":None,"expired":False} for i in range(_MIN_TIMERS)]
# len < MIN (not !=) so grown slots survive a restart instead of being wiped back to four
if not isinstance(db.get("timers"),list) or len(db.get("timers") or [])<_MIN_TIMERS:
    db["timers"]=_default_timers(); save_data(db)

def _batch_next_seq():
    """Today's batch number: 1, 2 … 13, 14. Separate from the slot, because slots get reused."""
    day=time.strftime("%Y-%m-%d"); sq=db.get("batch_seq") or {}
    n=(sq.get("n",0) if sq.get("day")==day else 0)+1; db["batch_seq"]={"day":day,"n":n}
    return n
def _batch_auto_start(temp=None):
    """A batch landed on the bench (probed pull OR manual + Cooked row) → start the next free
    batch timer so the dash grows its batch row automatically."""
    if db.get("batch_auto_start") is False: return
    now=time.time()
    with data_lock:
        tl=db.get("timers") or []
        slot=next((i for i,t in enumerate(tl) if not t.get("running") and not t.get("expired")),None)
        if slot is None:
            # Every slot busy. Five rows inside one 2h use-by window is a normal big night, and the
            # old code silently dropped the batch — grow the board instead. Extras collapse again
            # from the tail as they're ended (see api_timer).
            if len(tl)>=_MAX_TIMERS:
                # Board full. This used to DROP the new batch (18 Dec 2026: 12 batches ran out, nobody tapped
                # Stop alarm, every newer batch went missing). The newest batch always wins: the oldest
                # finished one goes to today's done list and its slot is reused.
                old=[i for i,t in enumerate(tl) if t.get("expired")]
                if not old: return
                slot=min(old,key=lambda i:(tl[i].get("started_at") or 0))
                _batch_log_add(tl[slot],tl[slot].get("expired_at") or now,True)
            else:
                s=settings["use_by_minutes"]*60
                tl.append({"id":len(tl),"label":"Batch %d"%(len(tl)+1),"total":s,"remaining":s,
                           "running":False,"end_at":None,"expired":False})
                db["timers"]=tl; slot=len(tl)-1
        t=tl[slot]; rem=int(t.get("total") or 7200)
        n=_batch_next_seq()
        t.update({"running":True,"expired":False,"remaining":rem,"end_at":now+rem,
                  "started_at":now,"start_temp":temp,"id":slot,"seq":n})
        save_data(db)

def _recent_pull_temp():
    """Best guess at 'the temp when they got pulled' for a batch started right after a pull:
    the last pull_log entry if it's fresh (<10 min), else the hottest live probe, else nothing."""
    try:
        pl=db.get("pull_log") or []
        if pl and (time.time()*1000-pl[-1].get("ts",0))<600000 and pl[-1].get("pull_temp") is not None:
            return pl[-1]["pull_temp"]
    except Exception: pass
    try:
        with probe_lock:
            vals=[v for v in probe_temps.values() if isinstance(v,(int,float)) and v>60]
        return round(max(vals),1) if vals else None
    except Exception: return None

def _batch_log_add(t,now,expired):
    """One finished batch → today's history strip. Pruned to the current day."""
    try:
        lt=time.localtime(now); day=time.strftime("%Y-%m-%d",lt)
        log=[e for e in (db.get("batch_day_log") or []) if e.get("day")==day]
        log.append({"day":day,"n":t.get("seq") or ((t.get("id",0) or 0)+1),"label":t.get("label") or "",
                    "started_at":t.get("started_at"),"ended_at":now,
                    "temp":t.get("start_temp"),"expired":bool(expired)})
        db["batch_day_log"]=log[-60:]
    except Exception as e: print("batch_log_add:",e)

def batch_day_log():
    day=time.strftime("%Y-%m-%d")
    return [e for e in (db.get("batch_day_log") or []) if e.get("day")==day]

def timers_snapshot():
    # compute live 'remaining' for running timers; lazily flip expired ones
    now=time.time(); changed=False; out=[]
    with data_lock:
        for t in db["timers"]:
            if t.get("running") and t.get("end_at"):
                rem=t["end_at"]-now
                if rem<=0:
                    t["running"]=False;t["expired"]=True;t["remaining"]=0;t["end_at"]=None;t["expired_at"]=now;changed=True
                    out.append(dict(t))
                else:
                    snap=dict(t);snap["remaining"]=int(round(rem));out.append(snap)
            else:
                if t.get("expired"):
                    # An unacknowledged expired timer used to flash FOREVER — even into the next day.
                    # Owner's rule: after 9pm close it can stop shouting; and anything left over from a
                    # previous day clears on sight. (expired_at is stamped at expiry; legacy expired
                    # timers without one get stamped now, so they pick up the 9pm rule from here.)
                    lt=time.localtime(now)
                    today0=now-(lt.tm_hour*3600+lt.tm_min*60+lt.tm_sec)
                    ea=t.get("expired_at")
                    if not ea:
                        t["expired_at"]=ea=now; changed=True
                    if lt.tm_hour>=21 or ea<today0:
                        if t.get("started_at"): _batch_log_add(t,ea or now,True)
                        t.update({"expired":False,"remaining":t.get("total",5400),"end_at":None,"expired_at":None,
                                  "started_at":None,"start_temp":None,"seq":None})
                        changed=True
                out.append(dict(t))
        if changed: save_data(db)
    return out

_hist_cache={"mtime":None,"data":{"batches":[]}}
def load_history():
    try:
        if os.path.exists(HISTORY_FILE):
            m=os.path.getmtime(HISTORY_FILE)
            if _hist_cache["mtime"]!=m:
                with open(HISTORY_FILE,encoding="utf-8") as f: _hist_cache["data"]=json.load(f)
                _hist_cache["mtime"]=m
            return _hist_cache["data"]
    except Exception as e: print(f"History error:{e}")
    return {"batches":[]}

def avg_cook_time(bt,default):
    h=load_history(); r=[b["cook_mins"] for b in h["batches"] if b.get("type")==bt][-10:]
    return round(sum(r)/len(r)) if len(r)>=3 else default

def record_batch(bt,mins):
    # learn real drop cadence per type (bbq/fried) — written by the frontend on each drop
    try:
        with data_lock:
            h=load_history();h.setdefault("batches",[]).append({"type":bt,"cook_mins":round(mins),"time":datetime.now().isoformat()})
            h["batches"]=h["batches"][-200:]
            with open(HISTORY_FILE,"w",encoding="utf-8") as f: json.dump(h,f)
            _hist_cache["mtime"]=None
    except Exception as e: print(f"record_batch:{e}")

def _fall_rate(ps,window=120):
    """How fast the reading is FALLING right now, in C per minute, over the last `window` seconds.
    0 if it is flat or rising. A probe pulled out of a bird plunges (10C/min+); a bird cooling on a
    turned-down rotisserie drifts (under 1C/min) — that difference is what separates a real pull from
    the owner's 5 Aug false credit (peak 79.0 -> 74.8 counted because it merely crossed the line)."""
    hist=ps.get("hist") or []
    if len(hist)<2: return 0.0
    now_t,now_c=hist[-1]
    old=next(((t,c) for t,c in hist if (now_t-t)<=window),hist[0])
    dt=(now_t-old[0])/60.0
    if dt<=0: return 0.0
    return max(0.0,(old[1]-now_c)/dt)

def _probe_eta_oven(now_c):
    # Fresh probe (under 3 min of trail): use this oven's learned k from past cooks + the oven temp now.
    O=_oven_c(); k=_oven_k(); target=float(settings.get("cooked_temp",88))
    if not (O and k) or now_c<20 or now_c>=target or O<=target+5: return None
    mins=math.log((O-now_c)/(O-target))/k
    if not 0<mins<=240: return None
    return {"mins":int(round(mins)),"rate":None,"at":int((time.time()+mins*60)*1000),"src":"oven-history","oven":O}

def _probe_eta(pid):
    # Minutes until this probe reaches the Cooked temp, from its own recent rate of climb.
    # Returns None unless the trail is long enough and the temp is genuinely rising.
    ps=probe_state.get(pid) or {}
    hist=ps.get("hist") or []
    if not hist: return None
    now_t,now_c=hist[-1]
    old=next(((t,c) for t,c in hist if (now_t-t)>=180),None)   # need ≥3 min of trail
    if not old: return _probe_eta_oven(now_c) if (probe_temps.get(pid) is not None and time.time()-now_t<120) else None
    dt=(now_t-old[0])/60.0
    if dt<=0: return None
    rate=(now_c-old[1])/dt                                     # °C per minute
    target=float(settings.get("cooked_temp",88))
    if now_c>=target: return {"mins":0,"rate":round(rate,2)}
    if rate<0.15: return None                                  # flat or falling → no honest estimate
    O=_oven_c()
    if O and O>target+5 and O>now_c+1:
        # oven known: this row's own k from its climb, projected with the CURRENT oven temp, so a hotter or
        # cooler oven moves the estimate straight away (a straight line ignores both)
        Ow=_oven_avg(old[0]) or O                              # oven over the same 3 min the rate was measured on
        k=rate/max(1.0,Ow-(now_c+old[1])/2)
        mins=math.log((O-now_c)/(O-target))/k
        if 0<mins<=240: return {"mins":int(round(mins)),"rate":round(rate,2),"at":int((time.time()+mins*60)*1000),"src":"oven","oven":O}
    mins=(target-now_c)/rate
    if mins<0 or mins>240: return None                         # nonsense → say nothing
    return {"mins":int(round(mins)),"rate":round(rate,2),"at":int((time.time()+mins*60)*1000)}

# ── PERMANENT DAILY LOGS (Marcel 7 Nov 2026): every checklist tick (with who), every row pull and every
# cooked temp is ALSO appended to daily_logs/<kind>/<YYYY-MM-DD>.jsonl. The lists inside kitchen_data.json stay
# capped (300/500/1000) for speed; these files are never trimmed, so any past day can be looked up.
LOGS_DIR=os.path.join(BASE_DIR,"daily_logs")
_arch_lock=threading.Lock()
def _arch_day(e):
    ts=e.get("ts") if isinstance(e,dict) else None
    if isinstance(ts,(int,float)) and ts>0: return datetime.fromtimestamp(ts/1000.0 if ts>1e11 else ts).strftime("%Y-%m-%d")
    t=_parse_dt((e or {}).get("time")) if isinstance(e,dict) else None
    return (t.astimezone() if t and t.tzinfo else (t or datetime.now())).strftime("%Y-%m-%d")
def _archive(kind,entries):
    try:
        d=os.path.join(LOGS_DIR,kind); os.makedirs(d,exist_ok=True)
        with _arch_lock:
            for e in entries:
                with open(os.path.join(d,_arch_day(e)+".jsonl"),"a",encoding="utf-8") as f: f.write(json.dumps(e,ensure_ascii=False)+"\n")
    except Exception as ex: print("archive %s: %s"%(kind,ex))
def _archive_checklist(old,new):
    """Called (data_lock held) when a screen saves packdown_log: archive ticks we haven't seen, and photos that
    attached to an already-archived tick a moment later."""
    if not isinstance(new,list): return
    have={e.get("ts"):e for e in (old or []) if isinstance(e,dict)}
    out=[]
    for e in new:
        if not isinstance(e,dict) or not e.get("ts"): continue
        o=have.get(e["ts"])
        if o is None: out.append(dict(e))
        elif e.get("photo") and not o.get("photo"): out.append({"ts":e["ts"],"photo":e["photo"],"photo_update":True})
    if out: _archive("checklist",out)
def _archive_backfill():
    """One-off: copy what the capped lists still hold (checklist back to 2 Sep, pulls to 13 Oct) into the files."""
    mark=os.path.join(LOGS_DIR,".backfilled")
    if os.path.exists(mark): return
    _archive("checklist",[e for e in (db.get("packdown_log") or []) if isinstance(e,dict)])
    _archive("pulls",[e for e in (db.get("pull_log") or []) if isinstance(e,dict)])
    _archive("cooks",[e for e in (db.get("cook_log") or []) if isinstance(e,dict)])
    os.makedirs(LOGS_DIR,exist_ok=True); open(mark,"w").write(datetime.now().isoformat())
def _read_day(kind,day):
    fp=os.path.join(LOGS_DIR,kind,day+".jsonl"); out=[]
    if not os.path.exists(fp): return out
    with open(fp,encoding="utf-8") as f:
        for ln in f:
            try: out.append(json.loads(ln))
            except Exception: pass
    return out

def _record_pull(pid,name,pull_temp,peak_temp,cook_start,cycle_start,counted=True):
    # One row per confirmed probe pull, so the owner can see when the last row came off, how hot it got,
    # what it read when pulled, and how long it was on. Kept newest-last, capped.
    now=time.time()
    total_mins=round((now-cycle_start)/60) if cycle_start else None   # from "row went on" to pulled
    hot_mins=round((now-cook_start)/60) if cook_start else None       # from reaching Almost-ready to pulled
    bpr=_rot_cfg().get("bpr",4) or 4
    entry={"ts":int(now*1000),"probe":pid,"name":name,
           "pull_temp":round(pull_temp,1) if pull_temp is not None else None,
           "peak_temp":round(peak_temp,1) if peak_temp is not None else None,
           "total_mins":total_mins,"hot_mins":hot_mins,"birds":bpr if counted else 0,"counted":bool(counted),"oven_avg":_oven_avg(cycle_start)}
    try:
        with data_lock:
            log=db.setdefault("pull_log",[]); log.append(entry); db["pull_log"]=log[-300:]; save_data(db)
        _archive("pulls",[entry])
        _batch_auto_start(entry.get("pull_temp"))   # a pull IS a batch landing on the bench
    except Exception as e: print(f"record_pull:{e}")

def record_cook(pid,name,temp,cook_mins):
    # food-safety cook log: one entry per cooked batch
    try:
        with data_lock:
            log=db.setdefault("cook_log",[])
            ent={"time":datetime.now().isoformat(),"probe":pid,"name":name,"temp":round(temp,1),"cook_mins":cook_mins,"oven":_oven_c()}
            log.append(ent); _archive("cooks",[ent])
            db["cook_log"]=log[-1000:]
            save_data(db)
    except Exception as e: print(f"record_cook:{e}")

def _add_min(hhmm,m):
    try:
        h,mn=map(int,hhmm.split(":"));tot=(h*60+mn+m)%1440;return f"{tot//60:02d}:{tot%60:02d}"
    except Exception: return "23:59"

def build_rotisserie_profile(text,mapping):
    import csv as _csv, io as _io, datetime as _dt
    from collections import defaultdict
    birds=defaultdict(float);dd=defaultdict(set)
    for row in _csv.DictReader(_io.StringIO(text)):
        k=(row.get('Item') or '').strip()+'|'+(row.get('Price Point Name') or '').strip()
        if k not in mapping: continue
        if (row.get('Event Type') or '').strip().lower() not in ('payment','sale',''): continue
        try: d=_dt.date.fromisoformat((row.get('Date') or '').strip());hh=int((row.get('Time') or '0').strip()[:2]);q=float(row.get('Qty') or 0)
        except Exception: continue
        b=q*mapping[k]
        if b>0: birds[(d.weekday(),hh)]+=b;dd[d.weekday()].add(d)
    profile={str(w):{str(h):round(birds[(w,h)]/(len(dd[w]) or 1),2) for h in range(8,23)} for w in range(7)}
    return profile,{str(w):len(dd[w]) for w in range(7)},round(sum(birds.values()))

DEFAULT_ROT_MAP={'BBQ CHICKEN|WHOLE':1.0,'BBQ CHICKEN|1/2':0.5,'BBQ CHICKEN|1/4':0.25,'1/2 BBQ CHICKEN PACK|Regular':0.5,'1/4 BBQ CHICKEN PACK|Regular':0.25}

def backup_loop():
    """Once-a-day local backup of kitchen_data.json (all settings, stock, logs, credentials).
    Keeps the last 14 days in BASE_DIR/backups. Protects against a bad save / accidental wipe.
    (The self-updater never touches this folder — it isn't in the repo.)"""
    bdir=os.path.join(BASE_DIR,"backups")
    while True:
        try:
            os.makedirs(bdir,exist_ok=True)
            dest=os.path.join(bdir,"kitchen_data_"+datetime.now().strftime("%Y%m%d")+".json")
            if os.path.exists(DATA_FILE) and not os.path.exists(dest):
                if not _data_ok(_read_data(DATA_FILE)): print("backup: skipped, data file is not usable"); time.sleep(3600); continue
                _durable_copy(DATA_FILE,dest); print("backup: saved",dest)
                keep=sorted(f for f in os.listdir(bdir) if f.startswith("kitchen_data_") and f.endswith(".json"))
                for old in keep[:-14]:
                    try: os.remove(os.path.join(bdir,old))
                    except Exception: pass
        except Exception as e: print("backup_loop:",e)
        time.sleep(3600)   # check hourly; writes at most once per day

def print_ticket(probe_id,batch_name,temp,use_by_time):
    try:
        ESC=b'\x1b';GS=b'\x1d';now=datetime.now()
        lines=(ESC+b'\x61\x01'+GS+b'\x21\x11'+ESC+b'\x45\x01'+b"COOKED\n"+GS+b'\x21\x00'+ESC+b'\x45\x00'+b"\n"+
               ESC+b'\x45\x01'+f"Batch: {batch_name}\n".encode()+ESC+b'\x45\x00'+
               f"Probe:     {probe_id}\n".encode()+b"--------------------------------\n"+
               f"Temp:      {temp:.1f} C\n".encode()+f"Time off:  {now.strftime('%H:%M  %d/%m/%Y')}\n".encode()+
               f"Use by:    {use_by_time.strftime('%H:%M  %d/%m/%Y')}\n".encode()+b"--------------------------------\n\n"+
               ESC+b'\x64\x04'+GS+b'\x56\x41\x05')
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
            s.settimeout(5);s.connect((settings["printer_ip"],PRINTER_PORT));s.sendall(lines)
    except Exception as e: print(f"Printer:{e}")

def trigger_timer_start(pid):
    # Batch timers are owned SOLELY by _batch_auto_start now (a pull takes the next FREE slot and is
    # stamped with the displayed pull temp). This used to ALSO start "Batch N" for probe N, so one
    # pull produced two timers whenever slot N-1 happened to be idle — 6 Aug 2026: the 12:09:04
    # probe-4 pull started Batch 1 (stamped 45.4°) AND Batch 4 (no stamp, no temp). Which probe
    # collided with which slot was pure luck, which is why the extras looked random.
    timer_triggers[pid]=True

def check_probe_status(pid,temp):
    cooked=settings["cooked_temp"];almost=settings["almost_temp"];overdone=settings["overdone_temp"]
    with state_lock:
        ps=probe_state[pid]
        # STALE / NOT-IN-USE tracking: note when the reading last actually CHANGED. A probe sitting on the dock
        # (off/charging) freezes at its last value; an in-use probe always wobbles by ≥0.05°C. If a fresh reading
        # arrives after the value was frozen >60s, the probe was parked → start a clean cycle so old cooking
        # state (peak/removed/…) doesn't carry over. temps() blanks the display while it's frozen.
        _now=time.time(); _lv=ps.get("last_val"); _lca=ps.get("last_change_at") or 0
        if _lv is None or abs(temp-_lv)>=0.05:
            # "Unchanged for 60s = the probe was parked" — but readings are rounded to 1dp, so a bird
            # holding a steady plateau reports identical values too. Only treat it as parked when it is
            # ALSO cold (below the pull temp); otherwise a plateau mid-cook wiped peak/printed/removed,
            # double-logging the cook and re-arming the stock credit.
            if _lca and (_now-_lca)>(900 if _rfx_saver() else 60) and temp<float(settings.get("probe_pull_temp",60)):
                ps.update({"peak_temp":None,"printed":False,"cook_start":None,"cycle_start":None,"cycle_min":None,"removed":False,"low_since_pull":None,"pull_pending_at":None,"pull_min":None,"alerted":False,"status":"idle"})
                ps["hist"]=[]                       # drop the old trail too, or the ETA projects off a dead cook
                if ps.get("removal_timer"):
                    try: ps["removal_timer"].cancel()
                    except Exception: pass
                    ps["removal_timer"]=None
            ps["last_val"]=temp; ps["last_change_at"]=_now
        if ps.get("cycle_start") is None: ps["cycle_start"]=_now   # first reading of a fresh cook = "row went on"
        if ps["peak_temp"] is None or temp>ps["peak_temp"]: ps["peak_temp"]=temp
        _shr=None; _pk_before=ps.get("peak_temp")
        try:                                  # TRIAL pull-detector runs on every reading, shadow-only
            _shr=_shadow_step(ps.setdefault("sh",{}),temp,_now,_shadow_cfg())
            if _shr: threading.Thread(target=_shadow_credit,args=(pid,probe_names.get(pid,"Probe %d"%pid),_shr),daemon=True).start()
        except Exception: pass
        # ETA: keep a short rolling trail of (time,temp) per probe and measure how fast THIS row is
        # actually climbing, then project to the Cooked temp. Beats a historical average because every
        # row heats differently (position, load, how cold the birds went on).
        hist=ps.setdefault("hist",[])
        if not hist or (_now-hist[-1][0])>=20:          # a sample every ~20s is plenty
            hist.append((_now,temp))
            while hist and (_now-hist[0][0])>900: hist.pop(0)   # keep 15 minutes
        try: _oven_learn(ps,pid,temp,_now)
        except Exception as e: print("oven_learn:",e)
        prev=ps["status"]
        ns="overdone" if temp>=overdone else "ready" if temp>=cooked else "almost" if temp>=almost else "idle"
        ps["status"]=ns
        if prev=="idle" and ns!="idle" and not ps.get("cook_start"): ps["cook_start"]=time.time()
        if ns in("ready","overdone") and not ps["printed"]:
            ps["printed"]=True
            cook_mins=round((time.time()-ps["cook_start"])/60) if ps.get("cook_start") else None
            threading.Thread(target=record_cook,args=(pid,probe_names.get(pid,f"Probe {pid}"),temp,cook_mins),daemon=True).start()
            # The use-by TICKET no longer prints here — it prints when the probe is PULLED (below), so the
            # use-by clock starts from removal, not from the moment the bird hit cooked.
        if ns=="overdone" and prev=="ready": ps["alerted"]=False
        # PULLED-OFF detection: the bird reached done/overdone (peak hit cooked temp), was held cooked for
        # however long, then the probe reading FALLS BELOW pull temp (default 60C) — i.e. it was taken off
        # and the probe pulled out. Absolute threshold, NOT "dropped X from peak", so a long cooked hold or
        # an overdone bird cooling on the spit doesn't count until it's actually removed.
        pull=settings.get("probe_pull_temp",60.0)
        # AUTO RE-ARM so the NEXT row on this probe counts too. Two ways to know a new cook has begun:
        #  (a) COLD  — the reading falls below pull-15 (a fresh raw bird went on, or the probe is in air).
        #  (b) REBOUND — after the probe clearly came off the pulled bird (its low dropped below 'almost'), the
        #      reading climbs back >=10C while still under cooked temp: it's now in a new row heating up. This
        #      catches the owner's case where the probe is moved straight into a row that's already warm and
        #      never goes fully cold, which the cold rule alone would miss.
        # COUNT threshold: its OWN setting, independent of the almost/cooked/overdone alarm temps
        # (owner 2026-07-22 — those stay for "is it ready", this decides what counts into stock).
        # Falls back to almost_temp only if never configured, which is what it used to follow.
        try:
            _ct=float(settings.get("probe_count_temp") or 0) or float(almost)
            # NO saver compensation: measured live 13 Aug, RFX probes keep transmitting at 0.1-degree
            # resolution on a ~60s cadence regardless of the temperature-interval setting, so peaks are
            # NOT under-reported. The old -1.0 here just made the cooked-count fire a degree early.
        except (TypeError,ValueError): _ct=float(almost)
        count_temp=max(_ct,pull+1.0)      # kept just above pull so it can't misfire while heating
        rearm_below=pull-15
        if ps["removed"]:
            lp=ps.get("low_since_pull"); ps["low_since_pull"]=temp if lp is None else min(lp,temp)
            lo=ps["low_since_pull"]
            # re-arm bounds ride the COUNTING temps too, so the alarm temps can move without
            # changing when a new row starts being tracked
            rebound=(lo is not None and lo<count_temp and temp>=lo+10 and temp<count_temp)
            if temp<rearm_below or rebound:
                ps.update({"removed":False,"peak_temp":temp,"printed":False,"cook_start":None,"cycle_start":None,"cycle_min":None,"status":"idle","low_since_pull":None});ns="idle"
        confirm_secs=settings.get("probe_confirm_secs",15) or 15
        peak=ps["peak_temp"]
        # CYCLE LOW: the lowest reading this cycle BEFORE the bird reached the count temp. Frozen once cooked, so
        # the fall after a pull never drags it down. peak-cycle_min = how far the probe actually saw THIS bird climb.
        if ps.get("cycle_min") is None or ((peak is None or peak<count_temp) and temp<ps["cycle_min"]): ps["cycle_min"]=temp
        # CONFIRMATION WINDOW: when the reading first drops below pull temp after cooking, DON'T count yet —
        # start a ~15s window. If the temp climbs back up within it, the probe was just pulled out and
        # repositioned in the SAME bird (staff re-seat it for a better reading), so it's cancelled. Only when
        # the reading stays down for the whole window do we treat it as a real pull → credit + start use-by.
        if not ps["removed"]:
            if ps.get("pull_pending_at"):
                pm=ps.get("pull_min"); ps["pull_min"]=temp if pm is None else min(pm,temp)
                if temp>=pull or temp>=ps["pull_min"]+4:                     # climbed back up → repositioned, not pulled
                    ps["pull_pending_at"]=None; ps["pull_min"]=None
                elif (time.time()-ps["pull_pending_at"])>=confirm_secs:      # stayed down the whole window → real pull
                    ps["removed"]=True; ps["low_since_pull"]=temp; ps["pull_pending_at"]=None; ps["pull_min"]=None
                    if ps["removal_timer"]: ps["removal_timer"].cancel()
                    t=threading.Timer(0.5,trigger_timer_start,args=(pid,));t.daemon=True;ps["removal_timer"]=t;t.start()
                    # PULL LOG: everything about this pull is known right here — save it before the cycle resets.
                    threading.Thread(target=_record_pull,args=(pid,probe_names.get(pid,f"Probe {pid}"),
                        temp,ps.get("peak_temp"),ps.get("cook_start"),ps.get("cycle_start")),daemon=True).start()
                    # PROBE-COUNTED STOCK: confirmed pull of a cooked rod → credit one row AT ONCE (probe mode only).
                    # The credit is then VERIFIED for a few minutes (_pull_verify): if the same probe comes back up to
                    # the same temperature and the rotisserie camera saw no row leave, the 4 are taken back (6 Dec 2026).
                    threading.Thread(target=_probe_credit_stock,args=(pid,probe_names.get(pid,f"Probe {pid}"),temp,ps.get("peak_temp")),daemon=True).start()
                    # The use-by paper ticket no longer prints on a pull (Marcel, 5 Dec 2026: not needed).
            elif peak and peak>=count_temp and temp<pull:                    # crossed the pull line after cooking…
                # …but crossing alone is not a pull. A bird left on a turned-DOWN rotisserie drifts down
                # past the line and used to be credited as cooked+pulled (owner, 5 Aug: peak 79.0, "at
                # pull" 74.8, never touched — real pulls that day landed at 53.9/54.1/59.4/59.8). Require
                # BOTH a real fall below peak AND a real rate of fall before arming the window.
                try: _dropmin=float(settings.get("probe_pull_drop",12.0) or 0)
                except (TypeError,ValueError): _dropmin=12.0
                try: _ratemin=float(settings.get("probe_pull_rate",3.0) or 0)
                except (TypeError,ValueError): _ratemin=3.0
                _fell=(peak-temp); _rate=_fall_rate(ps)
                if _fell>=_dropmin and _rate>=_ratemin:
                    ps["pull_pending_at"]=time.time(); ps["pull_min"]=temp
        # MOVED STRAIGHT INTO THE NEXT ROW (Marcel 13 Nov 2026): the row is pulled and the probe goes directly
        # into a row that is already warm, so the reading never falls below the pull line and the rule above
        # never fires. The step detector sees it: cooked, a sharp step DOWN, then climbing in the new bird.
        # Count it as the pull of the cooked row, then start tracking the new row. Same-bird re-seat guard:
        # going back into the SAME cooked bird returns to about its old peak, so it must sit 5+ below it.
        if _shr=="new" and not ps["removed"] and _pk_before and _pk_before>=count_temp and temp<=_pk_before-5:
            _pn=probe_names.get(pid,f"Probe {pid}")
            threading.Thread(target=_record_pull,args=(pid,_pn,temp,_pk_before,ps.get("cook_start"),ps.get("cycle_start")),daemon=True).start()
            threading.Thread(target=_probe_credit_stock,args=(pid,_pn,temp,_pk_before),daemon=True).start()
            if ps["removal_timer"]: ps["removal_timer"].cancel()
            t=threading.Timer(0.5,trigger_timer_start,args=(pid,));t.daemon=True;ps["removal_timer"]=t;t.start()
            # use-by paper ticket on pull removed 5 Dec 2026 (Marcel: not needed)
            ps.update({"removed":False,"peak_temp":temp,"printed":False,"cook_start":None,"cycle_start":time.time(),"cycle_min":temp,
                       "status":"idle","low_since_pull":None,"pull_pending_at":None,"pull_min":None})

def _rfx_saver():
    # 'Battery saver' probe mode: owner sets the RFX probes to a 2-3 degree transmission interval in the
    # ThermoWorks app (double+ battery life), and the dash relaxes its freshness expectations to match.
    try: return (db.get("thermoworks") or {}).get("tx_mode")=="saver"
    except Exception: return False

def _probe_source():
    # The FM230 Bluetooth dock is retired (4 Dec 2026): ThermoWorks RFX is the only probe source. An old saved
    # "ble"/"fm230" value in db["thermoworks"]["source"] is ignored on purpose, so the probes can never go dark on it.
    return "rfx"
def _probe_link():
    # what /data reports as the probe link (was the Bluetooth dock's status): now the RFX cloud feed's health
    ok=_rfx_status.get("ok") is True
    return {"connected":ok,"message":"Probes online" if ok else ("Connecting to probes..." if _rfx_status.get("ok") is None else "Probes offline")}

# ── ThermoWorks RFX (cloud) probe source — opt-in alternative to the FM230 BLE dock ──
try:
    import rfx_bridge
except Exception as _e:
    rfx_bridge=None; print("rfx_bridge unavailable:",_e)
_rfx_status={"ok":None,"last":0.0,"error":""}
RFX_SENSORS={}   # {pid:[°C,°C,°C,°C]} — each RFX probe's 4 internal sensors, shown small under the main temp
RFX_BATTERY={}   # {pid:percent} — wireless probes: a flat battery = silent probe, so it's surfaced + alarmed
RFX_SEEN={}      # {pid: unix ts of the last REAL reading} → the card can say "79.1° as of 8 min ago"
RFX_CHARGING={}  # {pid: bool} — probe sitting in its dock (cloud's battery_state), so the card says CHARGING
RFX_LAST={}      # {pid: {"core":°C,"sensors":[..],"seen":unix}} — last thing the probe said, even after it went quiet
RFX_HIST={}      # {pid: [(unix, core°C), ...]} — recent LIVE readings, for the "lying around, not on charge" check

# ── OVEN TEMP: the RFX gateway's own wired probe, hanging in the top of the rotisserie (Marcel 6 Nov 2026) ──
# A hotter oven cooks faster. Chicken heats roughly like dT/dt = k*(oven - T), so each finished cook gives
# one k for this oven; the median of recent k's lets the dash estimate minutes-left from the moment a probe
# goes in (before it has 3 min of its own climb), and keeps the estimate honest when the oven runs hot/cold.
OVEN_T={"c":None,"seen":0.0,"label":""}
OVEN_HIST=[]     # [(unix, °C)] last 4 h, sampled ~1/min, for the average oven temp over a cook
def _oven_c():
    """Oven temp in °C when the oven probe is fresh AND the oven is actually on (hotter than cooked+10), else None."""
    c=OVEN_T.get("c")
    if c is None or (time.time()-(OVEN_T.get("seen") or 0))>300: return None
    return c if c>float(settings.get("cooked_temp",82))+10 else None
def _oven_note(o):
    OVEN_T.update(o or {"c":None})
    if o and (not OVEN_HIST or o["seen"]-OVEN_HIST[-1][0]>=50):
        OVEN_HIST.append((o["seen"],o["c"]))
        while OVEN_HIST and OVEN_HIST[0][0]<time.time()-4*3600: OVEN_HIST.pop(0)
def _oven_avg(since):
    v=[c for t,c in OVEN_HIST if since and t>=since]
    return round(sum(v)/len(v),1) if v else None
def _oven_k():
    """This oven's learned heating constant (median of the last 30 cooks), or None until 3 cooks are logged."""
    ks=sorted(e["k"] for e in (db.get("oven_k_log") or [])[-30:] if isinstance(e,dict) and e.get("k"))
    return ks[len(ks)//2] if len(ks)>=3 else None
def _oven_k_add(entry):
    try:
        with data_lock:
            log=db.setdefault("oven_k_log",[]); log.append(entry); db["oven_k_log"]=log[-300:]; save_data(db)
    except Exception as e: print(f"oven_k_add:{e}")
def _oven_learn(ps,pid,temp,now):
    """Called on every probe reading (state_lock held). Times the climb from the first reading >=20°C to
    Cooked with the oven temp averaged over it, and logs one k per cook. Never touches the cook/stock logic."""
    if ps.get("k_cyc")!=ps.get("cycle_start"):
        ps.update({"k_cyc":ps.get("cycle_start"),"k_t0":None,"k_T0":None,"k_os":0.0,"k_on":0,"k_done":False})
    if ps.get("k_done") or ps.get("removed"): return
    o=_oven_c()
    if ps.get("k_t0") is None:
        if o and 20<=temp<=55: ps.update({"k_t0":now,"k_T0":temp})
        return
    if o: ps["k_os"]+=o; ps["k_on"]+=1
    target=float(settings.get("cooked_temp",82))
    if temp<target: return
    ps["k_done"]=True
    if not ps["k_on"]: return
    O=ps["k_os"]/ps["k_on"]; mins=(now-ps["k_t0"])/60.0
    if mins<10 or O<=target+5 or O<=ps["k_T0"]: return          # too short / oven too cool to be a real cook
    k=math.log((O-ps["k_T0"])/(O-temp))/mins
    if 0.002<k<0.2:
        threading.Thread(target=_oven_k_add,args=({"ts":int(now),"probe":pid,"k":round(k,5),"oven":round(O,1),
                         "mins":round(mins,1),"from":round(ps["k_T0"],1),"to":round(temp,1)},),daemon=True).start()

def _ps_num(k,default):
    try: return float(settings.get(k,default))
    except (TypeError,ValueError): return float(default)

def _rfx_silent_secs():
    # RFX probes check in at least every ~60s (16 Oct: ~300 check-ins, longest gap 69 s), so 90 s of silence
    # means it has gone quiet: on the block, out of range or flat.
    return max(90.0,_ps_num("probe_silent_secs",90))

def _rfx_probe_state(pid,now=None):
    """Where is this probe? One plain answer per card, so staff never see a mix of
    'offline' / 'no probe' / 'last seen'. The cloud has NO charging signal for a docked probe (it just goes
    silent), so a silent probe is judged by what it said last:
      live      sending now, nothing to flag (the card works out cooking/ready itself)
      out       sending, but lying in open air: its 4 sensors agree, it's room temp and not moving
                for N minutes = not in a chicken AND not on charge -> "put it on charge"
      charging  gone quiet while cool (or cooling fast after a pull) -> on the block
      lost      gone quiet while hot and holding/climbing -> still in a bird, radio blocked
      flat      gone quiet with a near-empty battery
      none      never heard from"""
    now=now or time.time()
    last=RFX_LAST.get(pid) or {}
    seen=last.get("seen")
    if RFX_CHARGING.get(pid): return {"s":"charging"}
    if _dock_has(pid,now) or _dock_stuck(pid,now): return {"s":"docked","age":(max(0,int(now-seen)) if seen else None),"t":last.get("core")}
    if not seen: return {"s":"none"}
    age=max(0,int(now-seen)); lt=last.get("core")
    out={"age":age,"t":lt}
    if age>_rfx_silent_secs():
        bat=RFX_BATTERY.get(pid)
        if isinstance(bat,(int,float)) and bat<=_ps_num("probe_flat_pct",10):
            out["s"]="flat"; return out
        h=[x for x in (RFX_HIST.get(pid) or []) if x[0]>=seen-180]
        slope=((h[-1][1]-h[0][1])/((h[-1][0]-h[0][0])/60.0)) if len(h)>=2 and h[-1][0]-h[0][0]>=20 else 0.0
        hot=_ps_num("probe_hot_c",45)
        out["s"]="lost" if (lt is not None and lt>=hot and slope>-1.0) else "charging"
        return out
    out["s"]="live"
    if settings.get("probe_out_on",True):
        sens=[v for v in (last.get("sensors") or []) if isinstance(v,(int,float))]
        mins=_ps_num("probe_out_mins",10)
        h=[x for x in (RFX_HIST.get(pid) or []) if x[0]>=now-mins*60]
        covered=bool(h) and (RFX_HIST.get(pid) or [(now,0)])[0][0]<=now-mins*60+30
        if (len(sens)>=2 and lt is not None and covered
                and max(sens)-min(sens)<=_ps_num("probe_out_spread",1.0)
                and _ps_num("probe_out_min",12)<=lt<=_ps_num("probe_out_max",38)
                and max(x[1] for x in h)-min(x[1] for x in h)<=_ps_num("probe_out_steady",0.5)):
            out["s"]="out"
    return out

# ── Probe docks seen by camera ──────────────────────────────────────────────────────────────────────────────
# A docked RFX probe switches OFF (ThermoWorks), so the cloud can never say "on the block". The 4 magnetic docks
# sit on the side of the rotisserie, at the bottom-left edge of the Pack-bench camera (.220). Each probe's
# silicone ring is a distinct colour, so: while any probe is quiet, look at the dock strip and see which ring
# colours are there. Calibrated 16 Oct on real frames (yellow only / red+yellow, 0 false colours).
# 18 Oct: camera .220 re-aimed so the 4 docks sit near the middle of the frame (rings ~5-10x bigger), and probe 1's
# dark-navy ring was swapped for PINK (Marcel). One small window per dock, on the ring spot (full-frame coords).
# Pink and red read almost the same hue on this camera (pink ~351 deg, sat ~0.45; red ~359 deg, sat ~0.6), so a
# red-ish ring is split by saturation/hue, and when only one of Pink/Red is quiet the red-ish ring is that one.
# 18 Oct pm: rings slide up and down the probe (Marcel) - a fixed spot missed GREEN docked 1.5 cm higher. Now each
# dock is walked along its whole length from its top end; a ring = a short band crossing the probe (several coloured
# px in the same row across), the gold shaft = a long thin line (few px per row), so only "wide" rows count and the
# ring is the best ring_len-row window. Checked on 4 frames (navy era, pink x2, all-4 tonight): all correct.
_DOCK_DEF={"cam":"305d1e22","docks":[[708,707],[737,688],[760,678],[780,655]],"axis":[0.33,1.0],"along":[8,125],
           "half_w":8,"ring_len":14,"row_min":{"redish":2,"green":4,"yellow":5},
           "min_px":{"red":12,"yellow":40,"green":25},"pink_sat":0.5,
           "every":15,"idle_every":60,"confirm":2,"of":3}
_DOCK_PID={"pink":1,"green":2,"red":3,"yellow":4}
DOCK_SEEN={"at":0.0,"pids":[],"counts":{},"err":"","streak":{}}
def _dock_has(pid,now=None):
    """Camera has seen this probe's ring on a dock on the last `confirm` looks, and the look is fresh.
    RULE (owner, 16 Oct): a probe that is SENDING a temperature always shows that temperature - the camera only
    gets a say once the probe has gone quiet. (7pm that day the evening light tinted the grey docks blue and BLUE
    showed "On the dock" while reading 85°C in a chicken.)"""
    now=now or time.time()
    if not (bool(DOCK_SEEN["at"]) and (now-DOCK_SEEN["at"])<90 and pid in (DOCK_SEEN.get("pids") or [])): return False
    seen=(RFX_LAST.get(pid) or {}).get("seen")
    if seen and (now-seen)<=_rfx_silent_secs(): return False      # still sending: its reading wins
    return True
def _dock_stuck(pid,now=None):
    """Seen on its dock earlier and hasn't sent a single reading since -> still on the dock. A docked RFX probe is
    switched off and starts transmitting the moment it's lifted out, so this can't hide a probe that left the dock.
    Stops a dull ring (green/blue at the new spot) flickering between "On the dock" and "Offline"."""
    now=now or time.time()
    t=(DOCK_SEEN.get("sticky") or {}).get(pid)
    seen=(RFX_LAST.get(pid) or {}).get("seen")
    if not t or (seen and seen>t): return False                  # it has sent since -> it left the dock
    return not (seen and (now-seen)<=_rfx_silent_secs())
def _dock_cfg():
    c=dict(_DOCK_DEF); c.update({k:v for k,v in ((db.get("probe_dock") or {}).items()) if k in _DOCK_DEF}); return c
def _dock_colours(jpg,cfg):
    """Per dock -> the ring on it: "yellow" | "green" | "red" | "pink" | None."""
    import colorsys, statistics, math
    from PIL import Image; import io
    im=Image.open(io.BytesIO(jpg)).convert("RGB")
    ax=cfg.get("axis") or [0.33,1.0]; n=math.hypot(*ax); ux,uy=ax[0]/n,ax[1]/n; qx,qy=-uy,ux
    t0,t1=cfg.get("along") or [8,125]; w=int(cfg.get("half_w") or 8); L=int(cfg.get("ring_len") or 14)
    mp=cfg.get("min_px") or {}; rm=cfg.get("row_min") or {}; out=[]
    for x0,y0 in cfg["docks"]:
        rows=[]
        for t in range(int(t0),int(t1)):
            red=[]; yel=grn=0
            for k in range(-w,w+1):
                r,g,b=im.getpixel((int(round(x0+ux*t+qx*k)),int(round(y0+uy*t+qy*k))))
                h,s_,v=colorsys.rgb_to_hsv(r/255.0,g/255.0,b/255.0); d=h*360
                if v<0.15 or s_<0.3: continue
                if (d>=330 or d<12) and s_>=0.35 and v>=0.2: red.append(s_)
                elif 12<=d<65 and s_>=0.4: yel+=1
                elif 70<=d<170: grn+=1
            rows.append((red,yel,grn))
        def best(vals,lim):
            vals=[x if x>=lim else 0 for x in vals]
            return max((sum(vals[i:i+L]),i) for i in range(max(1,len(vals)-L+1)))
        rd,ri=best([len(x[0]) for x in rows],int(rm.get("redish",2)))
        y_,_=best([x[1] for x in rows],int(rm.get("yellow",5)))
        g_,_=best([x[2] for x in rows],int(rm.get("green",4)))
        if g_>=int(mp.get("green",25)) and g_>=y_: out.append("green")
        elif y_>=int(mp.get("yellow",40)) and y_>=rd: out.append("yellow")
        elif rd>=int(mp.get("red",12)):
            ss=[v for x in rows[ri:ri+L] for v in x[0]]
            out.append("pink" if statistics.median(ss)<float(cfg.get("pink_sat",0.5)) else "red")
        else: out.append(None)
    return out
def dock_watch_loop():
    time.sleep(30)
    while True:
        cfg=_dock_cfg()
        # Watch the docks ALL the time (not just once a probe has gone quiet), so a probe put on its block
        # flips to "On the dock" within ~30 s instead of waiting ~2.5 min for the cloud silence (owner, 16 Oct).
        # Fast (15 s) while any probe is sending; slow (60 s) when every probe is already quiet.
        wait=int(cfg.get("every") or 15)
        try:
            cam=_cam_by_id(cfg["cam"])
            if _probe_source()=="rfx" and cam:
                if not any(_rfx_probe_state(p).get("s") in ("live","out") for p in (1,2,3,4)):
                    wait=int(cfg.get("idle_every") or 60)
                data,err=_snap_from(cam,timeout=10)
                if data:
                    cnt=_dock_colours(data,cfg); st=DOCK_SEEN.setdefault("streak",{})
                    win=max(1,int(cfg.get("of") or 3)); need=max(1,int(cfg.get("confirm") or 2))
                    hit={k:(k in cnt) for k in _DOCK_PID}
                    # Pink vs Red: if only one of them is quiet (the other is sending = not on a dock), any red-ish
                    # ring on a dock is that one; if both are quiet and two red-ish rings are seen, it's both.
                    nred=sum(1 for x in cnt if x in ("red","pink"))
                    if nred:
                        quiet=[p for p in (1,2,3,4) if _rfx_probe_state(p).get("s") not in ("live","out","none")]
                        cands=[k for k in ("pink","red") if _DOCK_PID[k] in quiet]
                        if cands and nred>=len(cands):
                            for k in ("pink","red"): hit[k]=k in cands
                    for k,pid in _DOCK_PID.items():
                        st[pid]=((st.get(pid) or [])+[bool(hit[k])])[-win:]
                    # seen on 2 of the last 3 looks: a passing hand can't trigger it, one dull frame can't drop it
                    conf=sorted(p for p,h in st.items() if sum(h)>=need)
                    stk=DOCK_SEEN.setdefault("sticky",{})
                    for p in conf: stk[p]=time.time()
                    DOCK_SEEN.update({"at":time.time(),"counts":cnt,"err":"","pids":conf})
                else: DOCK_SEEN.update({"err":str(err or "no photo")})
        except Exception as e:
            DOCK_SEEN["err"]=str(e)
        time.sleep(max(10,wait))

def rfx_poll_loop():
    """Pull temps from ThermoWorks Cloud (RFX, the only probe source) and feed them through the
    check_probe_status pipeline, which drives alarms/cook/standby/stock."""
    while True:
        cfg=(db.get("thermoworks") or {})
        try:
            if rfx_bridge and _probe_source()=="rfx" and cfg.get("map") and (cfg.get("api_key") or (cfg.get("email") and cfg.get("password"))):
                # Blank a quiet probe after ~2 missed check-ins (was 5 min, 20 in saver mode) so a probe put on
                # the block stops showing its old temperature almost straight away. The probe's heartbeat is
                # ~60s in BOTH modes (measured 14 Oct), so saver mode no longer needs a longer window.
                rfx_bridge._STALE_SECS=_rfx_silent_secs()
                # API key = the only login ThermoWorks accepts since 3 Nov 2026 (App Check broke email+password)
                if cfg.get("api_key"):
                    temps=rfx_bridge.rfx_read_temps_key(cfg["api_key"],cfg["map"],log=print)
                    try: _oven_note(rfx_bridge.rfx_oven_key())
                    except Exception as e: print("oven probe:",e)
                else: temps=rfx_bridge.rfx_read_temps(cfg["email"],cfg["password"],cfg["map"],log=print)
                got=False
                for pid,info in (temps or {}).items():
                    try: pid=int(pid)
                    except (TypeError,ValueError): continue
                    if not 1<=pid<=4: continue
                    t=info.get("core") if isinstance(info,dict) else info   # tolerate the old plain-float shape
                    RFX_SENSORS[pid]=(info.get("sensors") or []) if isinstance(info,dict) else []
                    if isinstance(info,dict) and info.get("battery") is not None: RFX_BATTERY[pid]=info["battery"]
                    charging=bool(info.get("charging")) if isinstance(info,dict) else False
                    RFX_CHARGING[pid]=charging
                    if isinstance(info,dict):
                        _ls=[v for v in (info.get("last_sensors") or []) if isinstance(v,(int,float))]
                        if info.get("seen"):
                            RFX_LAST[pid]={"core":(round(min(_ls),1) if _ls else None),"sensors":_ls,"seen":float(info["seen"])}
                        _h=RFX_HIST.setdefault(pid,[])
                        if t is not None and not charging:
                            _h.append((time.time(),float(t)))
                            _keep=time.time()-max(_ps_num("probe_out_mins",10)*60+120,600)
                            while _h and _h[0][0]<_keep: _h.pop(0)
                        elif t is None and _h and (time.time()-_h[-1][0])>_rfx_silent_secs()+600:
                            _h.clear()      # long silence (docked) → the next "lying around" check starts fresh
                    if charging or _dock_has(pid) or _dock_stuck(pid):
                        # In the dock, not in a chicken. Whatever it reads is the charging cradle, not food —
                        # showing it would look like a cook in progress, so blank it and say CHARGING.
                        with probe_lock: probe_temps[pid]=None
                        RFX_SENSORS[pid]=[]
                    elif t is not None and 0<float(t)<400:
                        with probe_lock: probe_temps[pid]=float(t)
                        RFX_SEEN[pid]=time.time()
                        check_probe_status(pid,float(t)); got=True
                    else:   # probe silent (docked/charging) → blank it, don't freeze the last reading
                        with probe_lock: probe_temps[pid]=None
                _err=(getattr(rfx_bridge,"_KEY",{}) or {}).get("error","") if cfg.get("api_key") else ""
                _rfx_status.update({"ok":got,"last":time.time(),"error":"" if got else (_err or "no readings"),"login_ok":(temps is not None and temps!={})})
        except Exception as e:
            _rfx_status.update({"ok":False,"error":str(e)}); print("rfx_poll_loop:",e)
        # A refused login used to retry every 2 s for days (52,000 tries 3-5 Nov) — back off to a minute.
        if _rfx_status.get("ok") is False and not _rfx_status.get("login_ok"): time.sleep(60); continue
        time.sleep(max(2,int((cfg.get("poll_secs") or 5) or 5)))   # reads are ~1-2s now (cached login + parallel), so poll fast

def send_email(to,subject,body,cc=None):
    cfg=db.get("email_config",{})
    if not cfg.get("smtp_user"): raise Exception("Email not configured")
    sender=cfg.get("from_addr") or cfg["smtp_user"]
    cc=[c for c in (cc or []) if c and c.strip().lower()!=(to or "").strip().lower()]
    msg=MIMEText(body);msg["Subject"]=subject;msg["From"]=sender;msg["To"]=to
    if cc: msg["Cc"]=", ".join(cc)
    with smtplib.SMTP(cfg.get("smtp_host","smtp.gmail.com"),cfg.get("smtp_port",587),timeout=30) as s:
        s.ehlo();s.starttls(context=SSL_CTX);s.login(cfg["smtp_user"],cfg["smtp_pass"]);s.sendmail(sender,[to]+cc,msg.as_string())

# ── SQUARE POS — poll recent payments to gauge how busy we are ──
SQUARE_BASE="https://connect.squareup.com"        # sandbox: https://connect.squareupsandbox.com
SQUARE_VERSION="2026-01-22"
square_status={"sales_last_30min":0,"busy":False,"error":"","configured":False}

def query_square_recent(cfg,minutes=30):
    token=(cfg.get("access_token") or "").strip()
    if not token: raise Exception("No Square access token set")
    loc=(cfg.get("location_id") or "").strip()
    begin=(datetime.now(timezone.utc)-timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params={"begin_time":begin,"sort_order":"DESC"}
    if loc: params["location_id"]=loc
    url=SQUARE_BASE+"/v2/payments?"+urllib.parse.urlencode(params)
    req=urllib.request.Request(url,headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=10,context=SSL_CTX) as r:
        data=json.loads(r.read().decode())
    payments=data.get("payments") or []
    good=[p for p in payments if p.get("status") in ("COMPLETED","APPROVED")]
    return len(good)

# ── LIVE ROTISSERIE STOCK ── available birds = (loaded & finished) − (sold via Square)
ROT_LIVE={"day":None,"available":0.0,"sold_today":0.0,"seen":[],"shadow":0.0}
rot_lock=threading.Lock()
_gem_lock=threading.Lock()                                # guards the Gemini usage counter + auto-trace id allocation (parallel reads)
_rl0=db.get("rot_live")                                   # restore across restarts so the count is NOT lost
if isinstance(_rl0,dict):
    for _k in ("day","available","sold_today","seen","shadow"):
        if _k in _rl0: ROT_LIVE[_k]=_rl0[_k]
_first_sweep=False   # on startup, sweep all of TODAY's sales once to catch up; then poll a short window
def _rot_cfg():
    r=db.get("rotisserie") or {}
    return {"open_rows":r.get("open_rows",2),"bpr":r.get("birds_per_row",4)}
def _rot_mode():   # how cooked-chicken stock is counted onto 'available': "camera" (default) or "probe" (experimental)
    return "probe" if str(db.get("rot_stock_mode") or "camera").lower()=="probe" else "camera"
def _rot_cook_secs():   # average full cook time → ONLY drives the rough "how cooked %" progress gauge (NOT doneness — colour does that; probes are the accurate check). Varies with oven heat / burners; 65 min is the average.
    try: return max(60,int((db.get("rotisserie") or {}).get("cook_min",65)))*60
    except Exception: return 65*60
def _rot_save():       # persist live counts so a server restart doesn't reset them
    with rot_lock: snap={k:ROT_LIVE.get(k) for k in ("day","available","sold_today","seen","shadow")}
    try:    # also persist the camera's per-shelf cook timers so a restart doesn't reset crediting progress
        snap["shelf_loaded_at"]=list(ROTCAM.get("shelf_loaded_at") or [])
        snap["shelf_off_at"]=list(ROTCAM.get("shelf_off_at") or [])
        snap["shelf_cooked"]=list(ROTCAM.get("shelf_cooked") or [])
        snap["shelf_max_rank"]=list(ROTCAM.get("shelf_max_rank") or [])
        snap["shelf_saved_at"]=time.time()
    except Exception: pass
    try:
        with data_lock: db["rot_live"]=snap; save_data(db)
    except Exception: pass
def _rot_reset_if_needed():
    c=_rot_cfg();today=datetime.now().strftime("%Y-%m-%d")
    if ROT_LIVE["day"]!=today:
        # NEW DAY only → zero the counters (the camera/bench-watcher rebuilds 'available'). A restart mid-day keeps the saved count.
        # IMPORTANT: keep 'seen' (capped) across the rollover — clearing it let yesterday's still-in-window Square
        # orders get RE-counted after midnight (phantom 'sold_today'). Dedup memory must survive the daily reset.
        ROT_LIVE.update({"day":today,"available":0.0,"sold_today":0.0,"shadow":0.0})
        ROT_LIVE["seen"]=ROT_LIVE["seen"][-3000:]
def rot_reset_counts():   # manual "start fresh" — zero today's tallies but KEEP 'seen' so the same orders can't recount
    with rot_lock:
        ROT_LIVE["day"]=datetime.now().strftime("%Y-%m-%d");ROT_LIVE["available"]=0.0;ROT_LIVE["sold_today"]=0.0
        ROT_LIVE["seen"]=ROT_LIVE["seen"][-3000:]
    _rot_save()
def rot_state():
    with rot_lock:
        _rot_reset_if_needed()
        lv=ROTCAM.get("levels","") or ""; la=ROTCAM.get("shelf_loaded_at") or []; ck=_rot_cook_secs(); nowt=time.time()
        prog=[(min(125,int(round((nowt-la[i])/ck*100))) if (i<len(lv) and lv[i]=="1" and i<len(la) and la[i]>0) else -1) for i in range(6)]
        # rows cook TOP-DOWN (row 1 loaded first) → a lower shelf can NEVER read more cooked than the shelf above it
        for i in range(1,6):
            if prog[i]>=0 and prog[i-1]>=0 and prog[i]>prog[i-1]: prog[i]=prog[i-1]
        return {"available":round(ROT_LIVE["available"],2),"shadow":round(ROT_LIVE.get("shadow",0.0),2),"sold_today":round(ROT_LIVE["sold_today"],2),"prog":prog,
                "square":bool((db.get("square_config",{}) or {}).get("access_token") and (db.get("square_config",{}) or {}).get("location_id")),
                "rows_cooking":ROTCAM.get("cooking",0),"cam":bool((db.get("rotcam_config") or {}).get("enabled")),"cam_err":ROTCAM.get("error",""),"levels":ROTCAM.get("levels",""),"done":ROTCAM.get("done",""),"cpat":ROTCAM.get("cooking_pat",""),
                "mode":_rot_mode(),   # "camera" or "probe" — which method is currently crediting stock
                "credit_log":(db.get("rotcam_credit_log",[]) or [])[-12:],   # credit audit trail (newest last) for the on-screen log + debug shots
                "asks":_rot_asks(),   # open "add 4?" questions (pull that did not look like a full cook / count below zero)
                "pulls":[e for e in (db.get("pull_log",[]) or []) if e.get("kind") in (None,"pull","row_add")][-15:],   # card line + stale-warning: real stock arrivals only, adjustments excluded
                "local":_rl_today()}   # local camera watcher (shadow): rows it saw come out today — shown, never credited
def rot_put_on(rows,batch=True):   # a finished row went into the warmer → add straight to available
    # batch=False when the caller's event ALREADY started a use-by timer (a probe pull calls both
    # _record_pull and _probe_credit_stock, and both used to auto-start → 2 timers per real row).
    c=_rot_cfg()
    with rot_lock: _rot_reset_if_needed();ROT_LIVE["available"]+=rows*c["bpr"];ROT_LIVE["shadow"]=ROT_LIVE.get("shadow",0.0)+rows*c["bpr"]
    _rot_save()
    if rows>0 and batch:
        try: _batch_auto_start(_recent_pull_temp())   # unprobed batches ride on the button staff already press
        except Exception as e: print("cookedrow batch:",e)
def rot_adjust(delta):
    with rot_lock: _rot_reset_if_needed();ROT_LIVE["available"]=ROT_LIVE["available"]+delta;ROT_LIVE["shadow"]=ROT_LIVE.get("shadow",0.0)+delta   # may go negative (oversold)
    _rot_save()
def rot_set(v):
    with rot_lock: _rot_reset_if_needed();ROT_LIVE["available"]=max(0.0,float(v));ROT_LIVE["shadow"]=max(0.0,float(v))
    _rot_save()
def rot_deduct(birds,oids):
    with rot_lock:
        _rot_reset_if_needed();ROT_LIVE["available"]=ROT_LIVE["available"]-birds;ROT_LIVE["shadow"]=ROT_LIVE.get("shadow",0.0)-birds   # sales hit BOTH counts identically
        ROT_LIVE["sold_today"]+=birds;ROT_LIVE["seen"].extend(oids);ROT_LIVE["seen"]=ROT_LIVE["seen"][-3000:]
    _rot_save()
def rot_return(birds,oids,unsee_only=False):
    # A sale that should not have come off today's count after all (cancelled, or marked as catering for later):
    # the birds go back on and the order is forgotten, so a catering order can come off again on its own day.
    with rot_lock:
        _rot_reset_if_needed()
        if not unsee_only:
            ROT_LIVE["available"]=ROT_LIVE["available"]+birds;ROT_LIVE["shadow"]=ROT_LIVE.get("shadow",0.0)+birds
            ROT_LIVE["sold_today"]=max(0.0,ROT_LIVE["sold_today"]-birds)
        _o=set(oids);ROT_LIVE["seen"]=[x for x in ROT_LIVE["seen"] if x not in _o]
    _rot_save()
def _order_bbq_birds(o):
    # whole-bird equivalent of one raw Square order, by the same product map the sales poll uses
    bm=_rot_map();b=0.0
    for li in (o or {}).get("line_items") or []:
        try: q=float(li.get("quantity") or 0)
        except Exception: q=0
        b+=q*bm.get((li.get("name") or "").strip()+"|"+(li.get("variation_name") or "").strip(),0)
    return b
def _shadow_cfg():
    return {"band":float(settings.get("shadow_band",74.0) or 74.0),
            "drop":float(settings.get("shadow_drop",8.0) or 8.0),
            "climb":float(settings.get("shadow_climb",6.0) or 6.0),
            "floor":float(settings.get("shadow_floor",45.0) or 45.0),
            "rejump":float(settings.get("shadow_rejump",20.0) or 20.0),
            "timeout":600}
def _shadow_step(sh,temp,now,cfg):
    """TRIAL pull-detector. 'new'=probe moved into a new cooking bird (peaked, sharp STEP down, then
    climbed); 'aside'=pulled & set down (dropped below floor); None otherwise. Turned-DOWN rotisserie
    drifts so never trips the step. SAME-BIRD RE-SEAT GUARD (5 Sep): pulling the probe out and pushing it
    back into the SAME (still-hot) bird made the reading JUMP from air (~30) straight to ~80 in one
    reading, which re-armed a fresh cook and double-counted that one bird (owner saw trial 12.5 vs real
    8.5). A real cook climbs a couple of degrees per reading; only a re-insert into an already-cooked bird
    leaps >= rejump in one step. So a big up-jump into the cooked band marks the cycle 'reseated' and its
    pull is NOT credited again. Shadow only; never touches real stock."""
    band=cfg["band"];drop=cfg["drop"];climb=cfg["climb"];floor=cfg["floor"];tmo=cfg["timeout"]
    rejump=cfg.get("rejump",20.0)
    if not sh:
        sh.update({"peak":temp,"cooked":False,"phase":"watch","dlow":None,"last":temp,"since":now,"reseated":False}); return None
    prev=sh.get("last"); sh["last"]=temp
    rise=(temp-prev) if prev is not None else 0.0
    # a one-reading leap up into the cooked band = probe pushed back into an already-hot bird, not a cook
    if rise>=rejump and temp>=band: sh["reseated"]=True
    if temp>sh["peak"]: sh["peak"]=temp
    if sh["peak"]>=band: sh["cooked"]=True
    step=(prev-temp) if prev is not None else 0.0
    res=None
    if sh["phase"]=="watch":
        if sh["cooked"] and step>=drop: sh["phase"]="dropped"; sh["dlow"]=temp; sh["since"]=now
    elif sh["phase"]=="dropped":
        sh["dlow"]=min(sh["dlow"],temp)
        _reseated=sh.get("reseated")
        if temp<=floor:
            res=None if _reseated else "aside"; sh.clear(); sh.update({"peak":temp,"cooked":False,"phase":"watch","dlow":None,"last":temp,"since":now,"reseated":False})
        elif temp>=sh["dlow"]+climb:
            res=None if _reseated else "new"; sh.clear(); sh.update({"peak":temp,"cooked":False,"phase":"watch","dlow":None,"last":temp,"since":now,"reseated":False})
        elif (now-sh["since"])>tmo:
            sh["phase"]="watch"; sh["dlow"]=None
    return res
def _shadow_credit(pid,name,kind):
    """TRIAL credit — bumps ONLY the shadow tally + its own log. Never affects 'available'."""
    bpr=_rot_cfg().get("bpr",4) or 4
    with rot_lock: _rot_reset_if_needed(); ROT_LIVE["shadow"]=ROT_LIVE.get("shadow",0.0)+bpr
    _rot_save()
    try:
        with data_lock:
            log=list(db.get("shadow_credit_log",[]) or [])
            log.append({"ts":int(time.time()),"pid":pid,"name":name,"kind":kind,"birds":bpr,
                        "shadow_after":round(ROT_LIVE.get("shadow",0.0),2)})
            db["shadow_credit_log"]=log[-120:]; save_data(db)
    except Exception: pass
def _rot_ask_live(a):
    if a.get("kind") in ("verify","camrow"):                          # count questions stay on the card until answered or the day ends
        return datetime.fromtimestamp(a.get("ts",0)/1000).date()==datetime.fromtimestamp(time.time()).date()
    return (time.time()*1000-a.get("ts",0))<4*3600*1000               # unanswered for 4 h → gone
def _rot_asks(): return [a for a in (db.get("rot_asks") or []) if isinstance(a,dict) and _rot_ask_live(a)]
def _rot_ask_add(kind,reason,pid=None,name="",yes="Add 4",no="No",pull_ts=None):
    # One open question at a time per probe (and one for "below zero"); answered on the stock card.
    # kind "pull"/"negative": yes = add a row.  kind "verify": the row is ALREADY counted; yes = keep, no = take it back.
    bpr=_rot_cfg().get("bpr",4) or 4
    try:
        with data_lock:
            asks=_rot_asks()
            if any(a.get("kind")==kind and a.get("probe")==pid and a.get("pull_ts")==pull_ts for a in asks): db["rot_asks"]=asks; save_data(db); return
            asks.append({"id":"%s_%s_%d"%(kind,pid or 0,int(time.time())),"ts":int(time.time()*1000),"kind":kind,
                         "probe":pid,"name":name,"birds":bpr,"reason":reason,"yes":yes,"no":no,"pull_ts":pull_ts})
            db["rot_asks"]=asks[-6:]; save_data(db)
    except Exception as e: print("rot_ask_add:",e)
def _rot_ask_answer(aid,yes):
    with data_lock:
        asks=_rot_asks(); hit=next((a for a in asks if a.get("id")==aid),None)
        db["rot_asks"]=[a for a in asks if a.get("id")!=aid]; save_data(db)
    if not hit: return
    kind=hit.get("kind"); bpr=hit.get("birds",4)
    if kind=="verify":
        if yes: _pull_note(hit.get("probe"),"kept","%s: kept"%hit.get("name"))
        else: _pull_undo(hit.get("probe"),hit.get("name"),"taken back on the card",hit.get("pull_ts"))
        return
    if kind=="camrow":                       # the camera saw a row come out that no probe counted
        if yes:
            rot_put_on(1,batch=True); st=rot_state(); _log_stock("row_add",bpr,st["available"],note="camera row confirmed")
        else: _pull_note(None,"ask_no","camera: not a row")
        return
    if yes:
        rot_put_on(1,batch=(kind!="pull"))      # a probe pull already started its use-by timer
        st=rot_state()
        _log_stock("row_add",bpr,st["available"],note=("%s row confirmed"%hit.get("name")) if kind=="pull" else "below zero: row confirmed")
    else: _pull_note(hit.get("probe"),"ask_no",("%s: not a row"%hit.get("name")) if kind=="pull" else "below zero: no row")
def _pull_note(pid,kind,note):
    try:
        with data_lock:
            log=db.setdefault("pull_log",[]); log.append({"ts":int(time.time()*1000),"kind":kind,"probe":pid,"delta":0,
                "avail_after":round(ROT_LIVE.get("available",0),2),"note":str(note)[:60]})
            db["pull_log"]=log[-300:]; save_data(db)
    except Exception: pass
def _pull_undo(pid,name,why,pull_ts=None):
    # Take a probe credit back: -birds_per_row, the pull-log row shows 0 birds, the credit trail says why.
    # pull_ts (ms) = the credit being questioned. On 9 Dec 2026 an answer given 40 min late took back the probe's NEWEST
    # pull instead of the one it asked about, so the exact pull is matched by time and can only be taken back once.
    bpr=_rot_cfg().get("bpr",4) or 4
    now=time.time()*1000
    def near(ts): return abs(ts-pull_ts)<=20000 if pull_ts else (now-ts)<15*60*1000
    def pick(rows,ok,ms):
        c=[e for e in rows if isinstance(e,dict) and ok(e) and near(e.get("ts",0)*ms)]
        return (min(c,key=lambda e:abs(e.get("ts",0)*ms-pull_ts)) if pull_ts else c[-1]) if c else None
    with data_lock:
        hit=pick(db.get("pull_log",[]) or [],lambda e:e.get("kind") in (None,"pull") and e.get("probe")==pid,1)
        if hit is not None and hit.get("counted") is False: return          # already taken back
        if hit is not None: hit["counted"]=False; hit["birds"]=0
        cr=pick(db.get("rotcam_credit_log",[]) or [],lambda e:e.get("source")=="probe" and str(e.get("id","")).startswith("probe_%s_"%pid) and e.get("credited"),1000)
        if cr is not None: cr["credited"]=False; cr["reason"]=(cr.get("reason","")+" → taken back: "+why)[:200]
        save_data(db)
    rot_adjust(-bpr); st=rot_state()
    _log_stock("undo",-bpr,st["available"],note="%s: %s"%(name,why))

# ── PULL VERIFY (6 Dec 2026) ─────────────────────────────────────────────────────────────────────────────
# The stock credit stays as fast as it is (Marcel: "I don't want the stock count to take any longer"). What is
# new is a check AFTER the credit, for ~4 minutes:
#   PROBE  — the same probe comes back up to about its old temperature → it was pulled out and re-seated in the
#            same bird ("reseat"). Goes cold / into a much cooler bird → a real pull ("away"). In between (the
#            probe from the top row goes into the 3rd row, which can already be hot) → "unsure".
#   CAMERA — the rotisserie camera (ch 8) is buffered every 10 s on the Lenovo; one Gemini call compares the frame
#            from 2 min BEFORE the pull with one 1 min AFTER: fewer loaded rows, or a different top row → "fewer".
#            Same rows → "same". No camera / blocked → None.
#   DECISION  reseat+same → take the 4 back automatically.   reseat+None, unsure+same → ask Keep / Take back.
#             anything with "fewer", "away", or unsure+None → keep (what the dash does today).
#   15 Dec 2026: a probe can credit up to ~5 min AFTER the row left, so "2 min before the credit" was already too late
#   and 6 of 7 questions were about real pulls. BEFORE is now the last clear look before the oven door opened, and if the
#   local watcher saw a row leave on that visit nothing is asked and nothing is taken back.
# The camera never adds stock on its own; it only confirms or questions what the probes saw.
_ROTBUF=[]; _ROTBUF_LOCK=threading.Lock()
def _pv_cfg():
    return {"on":bool(settings.get("pull_verify",True)),"cam":str(settings.get("rot_cam_id") or "dca23f9f"),
            "window":float(settings.get("pull_verify_mins",4) or 4)*60,"reseat_below":float(settings.get("pull_reseat_deg",3) or 3),
            "away_below":float(settings.get("pull_away_deg",25) or 25),"cam_after":float(settings.get("pull_cam_after_secs",60) or 60)}
def _rotbuf_loop():
    # keep the last ~10 min of rotisserie-camera frames while any probe is reporting (oven in use)
    while True:
        try:
            c=_pv_cfg(); cam=_cam_by_id(c["cam"]) if c["on"] else None
            with probe_lock: busy=any(v is not None for v in probe_temps.values())
            if cam and busy:
                jpeg,err=_snap_from(cam,timeout=8)
                if jpeg:
                    with _ROTBUF_LOCK:
                        _ROTBUF.append((time.time(),jpeg))
                        while _ROTBUF and (time.time()-_ROTBUF[0][0])>660: _ROTBUF.pop(0)
        except Exception as e: print("rotbuf:",e)
        time.sleep(10)
def _rotbuf_at(t):
    with _ROTBUF_LOCK: fr=[f for f in _ROTBUF if f[0]<=t]
    return fr[-1][1] if fr else None
# ── LOCAL ROTISSERIE WATCHER (camera only, no Gemini; SHADOW — logs and shows, never credits stock) ──────────────
# Sees the oven through the recorder's channel-8 still every 10 s. VISIT RULE (15 Dec 2026, replaces row flicker + steel tray,
# which gave up to 3 false pulls for every 3 real ones): a visit = a door leaf open (either knob gone) or a body in the way. The rows
# in the last clear minute BEFORE are compared with the first clear minute AFTER (rows gone, browned rows turned pale, how
# long the door was open) and one small logistic model says "a row left" or not. Taught on 41 pulls checked by eye (7, 8,
# 14 Dec); weights under "visit" in static/rotcam_local_model.json. One visit counts one row. Visits go to
# db['rotcam_visit_log'] + daily_logs/rotcam + a before|after shot; the rotisserie card shows one line.
try:
    import numpy as np; from PIL import Image as _PILImage
except Exception: np=None   # the watcher just stays off without numpy
RL_SLOTS=[(18,72),(75,125),(128,180),(183,228),(231,272),(275,312)]    # y range of each spit (768x512 frame), top first
RL_RX=(150,475); RL_TRAY=(90,310,400,420)                                # rack x range; steel tray under the oven
RL_KNOB1=(268,218,294,244); RL_KNOB2=(306,218,332,244)                   # door knobs: vanish when a door swings open
RL_OVEN=(130,0,490,312)
def _rl_crop_feats(c):
    th=np.asarray(c.resize((32,6),_PILImage.BILINEAR),dtype=np.float32)/255.0
    a=np.asarray(c.resize((64,12),_PILImage.BILINEAR),dtype=np.float32)/255.0
    r,g,b=a[...,0],a[...,1],a[...,2]; v=a.max(-1); mn=a.min(-1); s=(v-mn)/np.maximum(v,1e-3); warm=(r>=g)&(g>=b)
    f=[v.mean(),v.std(),s.mean(),s.std(),(r-b).mean(),(r-g).mean(),(g-b).mean(),float(((v>0.6)&warm).mean()),float(((v>0.6)&warm&(s<0.35)).mean()),float(((s>0.4)&warm&(v<0.8)).mean()),float((b>g).mean())]
    for k in range(8):
        cell=slice(k*8,(k+1)*8); f+=[v[:,cell].mean(),float(((v[:,cell]>0.6)&warm[:,cell]).mean()),s[:,cell].mean()]
    return np.concatenate([th.ravel(),np.array(f,dtype=np.float32)])
def _rl_feats(im):
    """im: PIL RGB 768x512 -> (7,F): six spit slots then the tray."""
    rows=[_rl_crop_feats(im.crop((RL_RX[0],y0,RL_RX[1],y1))) for y0,y1 in RL_SLOTS]
    rows.append(_rl_crop_feats(im.crop(RL_TRAY)))
    return np.stack(rows)
def _rl_gray(im,b,size=None):
    c=im.crop(b).convert("L")
    if size: c=c.resize(size,_PILImage.BILINEAR)
    return np.asarray(c,dtype=np.float32)
def _rl_ncc(a,t):
    a=a-a.mean(); t=t-t.mean(); d=np.sqrt((a*a).sum()*(t*t).sum())+1e-6; return float((a*t).sum()/d)
def _rl_colour(im):
    """Share of browned / pale chicken pixels in each of the 6 rows -> (6,2)."""
    a=np.asarray(im.crop((170,0,430,320)),np.float32)/255; r=[]
    for y0,y1 in RL_SLOTS:
        c=a[y0:y1]; v=c.max(-1); mn=c.min(-1); sat=(v-mn)/np.maximum(v,1e-3); w=(v>.28)&(c[...,0]>=c[...,1])&(c[...,1]>=c[...,2]-.02)
        r.append((float((w&(sat>.45)).mean()),float((w&(sat<=.45)).mean())))
    return np.array(r)
class _RotLocal:
    """Feed 768x512 RGB frames with wall-clock time; returns one event per finished visit to the oven. Never touches stock."""
    T_KNOB=0.35; T_DARK=0.24; T_MOTION=22.0          # knob hidden / view dark / something moving in front
    GAP=40; SAMPLE=9.0; N_PRE=6; N_POST=7; P_PULL=0.5; LOST=180
    def __init__(self,model):
        m=model; self.mu=np.array(m["mu"],np.float32); self.sd=np.array(m["sd"],np.float32)
        self.wL=np.array(m["wL"]); self.bL=float(m["bL"]); self.wT=np.array(m["wT"]); self.bT=float(m["bT"])
        self.wC2=np.array(m["wC2"]); self.bC2=float(m["bC2"])
        self.t1=np.array(m["t1"],np.float32); self.t2=np.array(m["t2"],np.float32)
        v=m["visit"]; self.vm=(np.array(v["mu"]),np.array(v["sd"]),np.array(v["w"]))
        self.prev=None; self.prev_t=0.0; self.last_t=None; self.clear=[]; self.v=None; self.frames=0; self.last_clear=None; self.last={}
    def classify(self,im):
        X=(_rl_feats(im)-self.mu)/self.sd; Xr=X[:6]
        pL=1/(1+np.exp(-(Xr@self.wL+self.bL))); pC=1/(1+np.exp(-(Xr@self.wC2+self.bC2))); pT=1/(1+np.exp(-(X[6]@self.wT+self.bT)))
        return pL,pC,float(pT)
    def _feats(self,v,post):
        med=lambda S,k: np.median([s[k] for s in S],0)
        b,a=med(v["pre"],0),med(post,0); cb,ca=med(v["pre"],1),med(post,1); br=lambda c:c[:,0]/(c.sum(1)+.05); Bb,Ba=br(cb),br(ca)
        both=(b>.5)&(a>.5); both[0]=False; d=v["door"]/10.0
        x=np.array([min(d,12)/12.,np.log1p(d)/3,float(b[1:5].sum()-a[1:5].sum()),(float(np.mean((Bb-Ba)[both])) if both.any() else 0.)*5,
                    float((b*Bb)[1:].sum()-(a*Ba)[1:].sum()),float(b[0]-a[0])])
        return x,b,a
    def _judge(self,v,post):
        med=lambda S,k: np.median([s[k] for s in S],0)
        x,b,a=self._feats(v,post); mu,sd,w=self.vm; p=float(1/(1+np.exp(-(np.r_[(x-mu)/sd,1.0]@w))))
        if v["door"]<10 or not (b>.5).any(): p=0.0                  # the door never really opened, or there was nothing in the oven to take
        pat=lambda S,q:"".join(("C" if c>.5 else "R") if l>.5 else "E" for l,c in zip(q,med(S,2)))
        return {"ts":int(v["t1"]*1000),"t0":int(v["t0"]*1000),"kind":"pull" if p>self.P_PULL else "visit","n":1,"p":round(p,2),"door":int(v["door"]),
                "before":pat(v["pre"],b),"after":pat(post,a),"_im":(v["pre"][-1][3],post[-1][3])}
    def _finish(self):
        v,self.v=self.v,None
        return [self._judge(v,self.clear[:self.N_POST])] if v and v["pre"] and self.clear else []
    def step(self,im,t=None):
        t=t or time.time(); self.frames+=1; ev=[]
        if self.last_t is not None and t-self.last_t>self.LOST: self.clear=[]; self.v=None; self.prev=None; self.last_clear=t   # camera was away: start fresh
        dt=min(10.0,t-self.last_t) if self.last_t is not None else 0.0; self.last_t=t
        if self.last_clear is None: self.last_clear=t
        n1=_rl_ncc(_rl_gray(im,RL_KNOB1),self.t1); n2=_rl_ncc(_rl_gray(im,RL_KNOB2),self.t2)
        ov=_rl_gray(im,RL_OVEN,(45,39)); mo=0.0 if self.prev is None else float(np.abs(ov-self.prev).mean()); self.prev=ov
        dark=float((np.asarray(im.crop(RL_OVEN),dtype=np.float32).max(-1)<40).mean())
        leaf=min(n1,n2)<self.T_KNOB; blocked=mo>=self.T_MOTION or dark>=self.T_DARK
        info={"t":t,"door":leaf,"shut_out":max(n1,n2)<self.T_KNOB,"blocked":blocked,"ncc":round(max(n1,n2),2),"dark":round(dark,3),"motion":round(mo,1)}
        if leaf or blocked:
            if self.v and t-self.v["t1"]<=self.GAP: self.v["t1"]=t
            else: ev+=self._finish(); self.v={"t0":t,"t1":t,"door":0.0,"pre":self.clear[-self.N_PRE:]}
            if leaf: self.v["door"]+=dt
            self.clear=[]
        else:
            self.last_clear=t
            if not self.clear or t-self.clear[-1][4]>=self.SAMPLE:
                pL,pC,pT=self.classify(im); self.clear=(self.clear+[(pL,_rl_colour(im),pC,im.resize((384,256)),t)])[-12:]
                info["pat"]="".join(("C" if pC[k]>.5 else "R") if pL[k]>.5 else "E" for k in range(6))
                if self.v and len(self.clear)>=self.N_POST: ev+=self._finish()
        if "pat" not in info: info["pat"]=self.last.get("pat","")
        self.last=info; return ev
ROTLOCAL={"on":False,"err":"","last_ts":0,"pat":"","door":False,"blocked":False,"blind":False,"frames":0,"ms":0}
_RL_VISITS=[]                                                        # finished visits, newest last (survive an engine reset)
_RL_ENGINE=None; _RL_LOCK=threading.Lock()
_RL_SHOTS=os.path.join(os.path.dirname(os.path.abspath(__file__)),"rotcam_local_shots")
def _rl_model():
    p=os.path.join(os.path.dirname(os.path.abspath(__file__)),"static","rotcam_local_model.json")
    with open(p,encoding="utf-8") as fh: return json.load(fh)
def _rl_active():
    cfg=_rotcam_cfg(); now=datetime.now().strftime("%H:%M")            # its own hours: the first row can be out before 9:30, the last after 8:30
    return (cfg.get("local_start") or "06:00")<=now<=(cfg.get("local_end") or "22:00")
RL_BLIND_SECS=2400                                                   # good view: never more than 30 min between locks on the test days
def _rl_oven_on():
    if _oven_c() is not None: return True
    with probe_lock: return any(v is not None and v>=50 for v in probe_temps.values())
def _rl_blind(now=None):
    """True when the oven is on but the watcher has had no usable look at it for 15 min (camera moved, covered or offline)."""
    now=now or time.time()
    if not ROTLOCAL.get("t_on") or not _rl_oven_on(): return False
    if now-(ROTLOCAL.get("last_ts") or 0)/1000>900 and now-ROTLOCAL["t_on"]>900: return True     # no picture from the camera for 15 min
    return now-ROTLOCAL["t_on"]>=RL_BLIND_SECS and sum(1 for t in _RL_LOCKS if t>now-RL_BLIND_SECS)<2
def _rl_healthy(): return bool(ROTLOCAL.get("on")) and time.time()*1000-(ROTLOCAL.get("last_ts") or 0)<60000 and not _rl_blind()
def _rl_live(): return bool(ROTLOCAL.get("on")) and time.time()*1000-(ROTLOCAL.get("last_ts") or 0)<60000
def _rl_visit_open():
    e=_RL_ENGINE; return bool(e and e.v) and _rl_live()               # a visit is still being judged (it needs ~1 min of clear looks after the door shuts)
def _rl_cooked_before(t):
    """Has any probe reached cooked today before time t? No row can come out before the first chicken of the day is cooked."""
    day=datetime.fromtimestamp(t).strftime("%Y-%m-%d"); upto=datetime.fromtimestamp(t).isoformat()
    return any(isinstance(e,dict) and str(e.get("time","")).startswith(day) and str(e.get("time",""))<=upto for e in list(db.get("cook_log") or [])[-200:])
def _rl_bench(before,after):
    """How much more cooked-chicken colour is on the bench tray after the visit than before (0..1)."""
    def f(im):
        h=np.asarray(im.crop((45,150,235,210)).convert("HSV"),dtype=np.float32); H=h[...,0]*(360/255.); S=h[...,1]/255.; V=h[...,2]/255.
        return float(((H>=8)&(H<=38)&(S>=.45)&(V>=.35)).mean())
    return f(after)-f(before)
_RL_ROWQ=[]                                                          # camera pulls waiting to see if a probe counts them
RL_ROWQ_WAIT=1200; RL_BENCH_MIN=0.04
def _rl_rowq_check(now=None):
    """20 min after a camera pull with chicken put on the bench: if no probe counted a row, ask staff (never adds by itself)."""
    now=now or time.time()
    for ev in [e for e in _RL_ROWQ if now>=e["ts"]/1000+RL_ROWQ_WAIT]:
        _RL_ROWQ.remove(ev); t0=ev["t0"]/1000; t1=ev["ts"]/1000
        pl=list(db.get("pull_log") or [])
        if any(isinstance(e,dict) and e.get("kind") in (None,"pull") and e.get("probe") and t0-120<=(e.get("ts") or 0)/1000<=t1+RL_ROWQ_WAIT for e in pl): continue
        _rot_ask_add("camrow","Row out %s?"%datetime.fromtimestamp(t0).strftime("%I:%M").lstrip("0"),None,"Camera",yes="Add %d"%(_rot_cfg().get("bpr",4) or 4),no="No",pull_ts=ev["t0"])
def _rl_left(t0,back=420):
    """Did a row leave on a visit around the probe credit at t0? True / False / None = cannot say (visit still going, or blind)."""
    with _RL_LOCK: vs=list(_RL_VISITS); e=_RL_ENGINE; cur=dict(e.v) if e and e.v else None
    if any(v["kind"]=="pull" and v["ts"]/1000>=t0-back and v["t0"]/1000<=t0+60 for v in vs): return True
    if cur and cur["t0"]<=t0+60 and _rl_live(): return None           # still judging the visit: wait for it
    if not _rl_healthy(): return None
    return False
def _rl_before(t0,back=420):
    """When to look for the BEFORE picture: just before the door opened for this pull; 2 min before the credit if no visit was seen."""
    with _RL_LOCK:
        e=_RL_ENGINE; vs=[(v["t0"]/1000,v["ts"]/1000,v["door"]) for v in _RL_VISITS]+([(e.v["t0"],e.v["t1"],e.v["door"])] if e and e.v else [])
    st=[a for a,b,d in vs if d>=10 and b>=t0-back and a<=t0]
    return min(st+[t0-108])-12
def _rl_frame(cam):
    # one 768x512 RGB frame from the recorder still (draft-mode JPEG decode keeps the 6 MP still cheap)
    from PIL import Image; import io
    jpeg,err=_snap_from(cam,timeout=8)
    if not jpeg: return None,err or "no frame"
    im=Image.open(io.BytesIO(jpeg)); im.draft("RGB",(768,512)); im=im.convert("RGB")
    if im.size!=(768,512): im=im.resize((768,512),_PILImage.BILINEAR)
    dx,dy=_RL_OFF[0],_RL_OFF[1]
    if dx or dy: im=im.crop((dx,dy,dx+768,dy+512))                   # camera nudged: move the picture back under the fixed crop boxes
    return im,""
_RL_OFF=[0,0,0.0]                                                    # picture shift (dx,dy) found from the door knobs + when last searched
_RL_TPL=None
_RL_LOCKS=[]                                                         # times the door knobs were firmly found (blind check)
def _rl_nmap(g,t,x0,y0,R):
    h,w=t.shape; sub=g[y0-R:y0+R+h,x0-R:x0+R+w]; W=np.lib.stride_tricks.sliding_window_view(sub,(h,w)); W=W-W.mean((2,3),keepdims=True); t=t-t.mean()
    return (W*t).sum((2,3))/(np.sqrt((W*W).sum((2,3))*(t*t).sum())+1e-6)
def _rl_align(im,force=False,now=None):
    """Find the two door knobs within 40 px of where they belong in a raw 768x512 frame. Returns how many px the crops moved.
    A firm find (>=0.62, never reached anywhere else on the test days) or a fair one right where they already were counts
    as a LOCK: with the oven on, under 2 locks in 40 min means the camera is no longer looking at the oven."""
    global _RL_TPL
    if _RL_TPL is None: m=_rl_model(); _RL_TPL=(np.asarray(m["t1"],np.float32),np.asarray(m["t2"],np.float32))
    R=40; g=np.pad(np.asarray(im.convert("L"),np.float32),R,mode="edge")
    sc=np.minimum(_rl_nmap(g,_RL_TPL[0],RL_KNOB1[0]+R,RL_KNOB1[1]+R,R),_rl_nmap(g,_RL_TPL[1],RL_KNOB2[0]+R,RL_KNOB2[1]+R,R))
    iy,ix=np.unravel_index(int(sc.argmax()),sc.shape); best=float(sc[iy,ix]); bx,by=int(ix)-R,int(iy)-R
    cur=float(sc[_RL_OFF[1]+R,_RL_OFF[0]+R]) if abs(_RL_OFF[0])<=R and abs(_RL_OFF[1])<=R else -2.0; _RL_OFF[2]=time.time()
    near=abs(bx-_RL_OFF[0])<=2 and abs(by-_RL_OFF[1])<=2
    if best>=0.62 or (best>=0.42 and near):
        _RL_LOCKS.append(now or time.time()); del _RL_LOCKS[:-20]
    if best>=0.62 and (bx,by)!=(_RL_OFF[0],_RL_OFF[1]) and best-cur>=0.1:
        mv=max(abs(bx-_RL_OFF[0]),abs(by-_RL_OFF[1])); _RL_OFF[0],_RL_OFF[1]=bx,by
        if mv>=5: print("rotcam_local: camera shifted, crops moved by",bx,by,"score",round(best,2))
        return mv
    return 0
def _rl_log(ev):
    ims=ev.pop("_im",None)
    if ev["door"]<10: return                                          # someone walked past; nothing opened
    try:
        os.makedirs(_RL_SHOTS,exist_ok=True); name="%d.jpg"%ev["ts"]
        sh=_PILImage.new("RGB",(768,256)); sh.paste(ims[0],(0,0)); sh.paste(ims[1],(384,0)); sh.save(os.path.join(_RL_SHOTS,name),"JPEG",quality=70); ev["shot"]=name
        for f in sorted(f for f in os.listdir(_RL_SHOTS) if f.endswith(".jpg"))[:-600]:
            try: os.remove(os.path.join(_RL_SHOTS,f))
            except OSError: pass
    except Exception as e: ev["shot"]=""; ev["shot_err"]=str(e)[:60]
    with data_lock:
        log=list(db.get("rotcam_visit_log",[]) or []); log.append(ev); db["rotcam_visit_log"]=log[-400:]; save_data(db)
    _archive("rotcam",[ev])                                           # kept for good, so the camera and the probes can be compared over weeks
    print("rotcam-local:",ev["kind"],ev["p"],"door",ev["door"],ev["before"],"->",ev["after"])
def rotcam_local_loop():
    global _RL_ENGINE
    time.sleep(25)
    while True:
        try:
            if not _rl_active(): ROTLOCAL.update(on=False,blind=False,t_on=0); _RL_ENGINE=None; del _RL_LOCKS[:]; time.sleep(60); continue
            cam=_cam_by_id(str(settings.get("rot_cam_id") or "dca23f9f"))
            if not cam: ROTLOCAL.update(on=False,err="no rotisserie camera"); time.sleep(60); continue
            if _RL_ENGINE is None: _RL_ENGINE=_RotLocal(_rl_model())
            if not ROTLOCAL.get("t_on"): ROTLOCAL["t_on"]=time.time()
            ROTLOCAL["blind"]=_rl_blind()
            if time.time()-_RL_OFF[2]>60:                                 # look for the knobs once a minute (~80 ms)
                dx0,dy0=_RL_OFF[0],_RL_OFF[1]; _RL_OFF[0]=_RL_OFF[1]=0; raw,_e=_rl_frame(cam); _RL_OFF[0],_RL_OFF[1]=dx0,dy0
                if raw is not None and _rl_align(raw)>=5: _RL_ENGINE=_RotLocal(_rl_model())   # a 1-2 px jiggle keeps the visit in progress
                _RL_OFF[2]=time.time()
            t0=time.time(); im,err=_rl_frame(cam)
            if im is None: ROTLOCAL.update(on=True,err=err[:80]); time.sleep(6); continue
            with _RL_LOCK:
                evs=_RL_ENGINE.step(im,time.time()); last=dict(_RL_ENGINE.last)
                for ev in evs:
                    if ev["kind"]=="pull" and not _rl_cooked_before(ev["t0"]/1000): ev["kind"]="visit"; ev["why"]="nothing cooked yet"   # morning loading
                _RL_VISITS.extend({k:v for k,v in ev.items() if k!="_im"} for ev in evs); del _RL_VISITS[:-40]
            ROTLOCAL.update(on=True,err="",shift=[_RL_OFF[0],_RL_OFF[1]],last_ts=int(time.time()*1000),pat=last.get("pat",""),door=bool(last.get("door")),blocked=bool(last.get("blocked")),
                            frames=_RL_ENGINE.frames,ms=int((time.time()-t0)*1000))
            for ev in evs:
                try:
                    if ev.get("_im"): ev["bench"]=round(_rl_bench(*ev["_im"]),3)
                except Exception: pass
                if ev["kind"]=="pull" and ev.get("bench",0)>RL_BENCH_MIN and _rotcam_cfg().get("local_rowq",True): _RL_ROWQ.append({"t0":ev["t0"],"ts":ev["ts"]})
                _rl_log(ev)
            _rl_rowq_check()
            time.sleep(max(0.5,10.0-(time.time()-t0)))                    # one look every 10 s: what the visit rule was taught and tested on
        except Exception as e:
            ROTLOCAL.update(err=str(e)[:80]); print("rotcam_local_loop:",e); time.sleep(15)
def _rl_today():
    # today's camera-seen pulls (rows) and the last one's time — the card's one line
    d0=datetime.now().replace(hour=0,minute=0,second=0,microsecond=0).timestamp()*1000
    ev=[e for e in (db.get("rotcam_visit_log",[]) or []) if e.get("kind")=="pull" and e.get("ts",0)>=d0]
    return {"rows":len(ev),"last":(ev[-1]["ts"] if ev else 0),"on":ROTLOCAL["on"],"blind":bool(ROTLOCAL.get("blind")),"err":ROTLOCAL["err"],"pat":ROTLOCAL["pat"]}
_PV_PROMPT=("Two photos of the same 6-row rotisserie oven, BEFORE and AFTER, about three minutes apart. "
    "Rows are counted from the top. A loaded row holds whole chickens on a spit; an empty row shows only the bare rack. "
    "Answer with JSON only, every value a bare integer or true/false (no lists): {\"before\":<number of loaded rows in BEFORE>,\"after\":<number of loaded rows in AFTER>,"
    "\"top_changed\":<true if the chickens in the top loaded row of AFTER are not the same birds as the top loaded row of BEFORE (paler, less cooked, or a different row moved up), else false>,"
    "\"blocked\":<true if either view is blocked by a person or door>}")
class _PVWhy(threading.local):
    # why the camera said what it said, one per running check (two pulls checked at once used to swap reasons)
    last=""
    def get(self,k,d=None): return getattr(self,k,d)
    def __setitem__(self,k,v): setattr(self,k,v)
    def __getitem__(self,k): return getattr(self,k,"")
_PV_WHY=_PVWhy()
def _nvr_playback_frame(cam,t,span=8,maxw=800):
    # One JPEG from the recorder's PLAYBACK at wall-clock time t (Dahua loadfile.cgi + ffmpeg, keyframe only).
    # Used by pull-verify when the live snapshot buffer has nothing: the 6MP rotisserie still is slow and
    # often missing, the recording never is. Returns (jpeg_bytes_or_None, reason).
    try:
        import tempfile
        cam=cam or {}; base=db.get("camera_config",{}) or {}
        ip=str(cam.get("ip","")).strip() or str(base.get("ip","")).strip()
        user=(cam.get("user","") or "") or (base.get("user","") or ""); pw=(cam.get("pass","") or "") or (base.get("pass","") or "")
        ch=int(cam.get("channel") or 1)
        if not (ip and user): return None,"no recorder login"
        ff=_ffmpeg_bin()
        if not ff: return None,"no ffmpeg"
        t1=datetime.fromtimestamp(t); t2=t1+timedelta(seconds=span)
        url="https://%s/cgi-bin/loadfile.cgi?action=startLoad&channel=%d&startTime=%s&endTime=%s"%(ip,ch,
            urllib.parse.quote(t1.strftime("%Y-%m-%d %H:%M:%S")),urllib.parse.quote(t2.strftime("%Y-%m-%d %H:%M:%S")))
        fd,clip=tempfile.mkstemp(suffix=".dav"); os.close(fd)
        try:
            r=subprocess.run(["curl","-sk","--digest","-u","%s:%s"%(user,pw),"-m","40","-o",clip,"-w","%{http_code}",url],
                             capture_output=True,text=True,timeout=50)
            if not r.stdout.startswith("200") or os.path.getsize(clip)<50000: return None,"playback http %s (%d bytes)"%(r.stdout[:3],os.path.getsize(clip))
            r=subprocess.run([ff,"-hide_banner","-loglevel","error","-skip_frame","nokey","-i",clip,"-frames:v","1",
                              "-vf","scale=%d:-1"%maxw,"-q:v","4","-f","image2pipe","-vcodec","mjpeg","-"],capture_output=True,timeout=60)
            if r.stdout[:2]==bytes([255,216]): return r.stdout,""
            return None,"ffmpeg: "+(r.stderr.decode(errors="replace")[-80:].strip() or "no frame")
        finally:
            try: os.remove(clip)
            except OSError: pass
    except Exception as e:
        return None,"playback: %s"%str(e)[:80]
def _pv_camera(before,after):
    # One Gemini call with both frames. Returns "fewer", "same" or None.
    _PV_WHY["last"]=""
    if not (before and after): _PV_WHY["last"]="no %s frame"%("before" if not before else "after"); return None
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key: _PV_WHY["last"]="no gemini key"; return None
    try:
        import base64 as _b64
        _gem_count_call()
        model=(cfg.get("model") or "gemini-2.5-flash").strip()
        gencfg={"temperature":0,"maxOutputTokens":80}
        if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
        body={"contents":[{"parts":[{"text":_PV_PROMPT},{"text":"BEFORE:"},
              {"inline_data":{"mime_type":"image/jpeg","data":_b64.b64encode(_downscale_jpeg(before,800)).decode()}},{"text":"AFTER:"},
              {"inline_data":{"mime_type":"image/jpeg","data":_b64.b64encode(_downscale_jpeg(after,800)).decode()}}]}],
              "generationConfig":gencfg}
        url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=40,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        txt="".join(p.get("text","") for p in (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []) if isinstance(p,dict))
        m=re.search(r"\{.*\}",txt,re.S)
        if not m: _PV_WHY["last"]="gemini: "+txt[:60]; return None
        j=json.loads(m.group())
        if j.get("blocked"): _PV_WHY["last"]="view blocked"; return None
        def _n(x):   # Gemini sometimes answers with a per-row list ([1,1,0,...]) or "5 rows" instead of a bare integer
            if isinstance(x,bool): return int(x)
            if isinstance(x,(int,float)): return int(x)
            if isinstance(x,(list,tuple)): return sum(1 for v in x if v not in (0,False,None,"",'0',"empty","none"))
            if isinstance(x,dict): return _n(list(x.values()))
            m=re.search(r"\d+",str(x)); return int(m.group()) if m else 0
        b=_n(j.get("before")); a=_n(j.get("after"))
        _PV_WHY["last"]="rows %s->%s%s"%(b,a," top changed" if j.get("top_changed") else "")
        return "fewer" if (a<b or bool(j.get("top_changed"))) else "same"
    except Exception as e:
        _PV_WHY["last"]="gemini: %s"%str(e)[:60]; print("pull_verify cam:",e); return None
def _pv_decide(probe,cam):
    if probe=="reseat" and cam=="same": return "undo"
    if (probe=="reseat" and cam is None) or (probe=="unsure" and cam=="same"): return "ask"
    return "keep"
def _pv_run(pid,name,peak,t0,read,now=time.time,sleep=time.sleep,before=None,grab=None,camera=None):
    # read() → current probe temp or None; grab() → fresh after-frame; camera(before,after) → fewer/same/None.
    # "reseat" is sticky: once the probe is back within reseat_below of its old peak, that is what happened.
    # "away" = it read cold (or went silent/docked) at some point and never came back up. Else "unsure".
    c=_pv_cfg(); reseat=False; low=False; cam=None; cam_done=False; hi=None
    cam_at=t0+c["cam_after"]; cam_tries=0   # a blocked view (someone still at the oven) gets a fresh after-frame 45 s later, up to 3 looks
    first=read()      # the reading that confirmed the pull (probes report ~1/min) — judge only what comes AFTER it
    while now()-t0<c["window"]:
        t=read()
        if t==first and not cam_done and now()-t0<c["cam_after"]: sleep(5); continue   # nothing new yet
        if t!=first and (t is None or (peak is not None and t<=peak-c["away_below"])): low=True
        if t is not None and t!=first:
            hi=t if hi is None else max(hi,t)
            if peak is not None and t>=peak-c["reseat_below"]: reseat=True
        if not cam_done and now()>=cam_at:
            cam_tries+=1
            try: cam=camera(before,grab()) if (camera and grab) else None
            except Exception: cam=None
            if cam is None and cam_tries<3 and _PV_WHY.get("last") in ("view blocked","no after frame") and (t0+c["window"])-now()>50: cam_at=now()+45
            else: cam_done=True
        if reseat and cam_done: break        # the question is settled; nothing is waiting on the rest of the window
        sleep(5)
    probe="reseat" if reseat else ("away" if low else ("unsure" if hi is not None else "nodata"))   # nodata → keep
    return probe,cam,_pv_decide(probe,cam),hi
def _pull_verify(pid,name,peak,t0):
    if not _pv_cfg()["on"] or _rot_mode()!="probe": return
    c=_pv_cfg(); cam=_cam_by_id(c["cam"]); tb=_rl_before(t0); before=_rotbuf_at(tb) if cam else None
    if cam and not before: before,_w=_nvr_playback_frame(cam,tb)         # live buffer empty -> recorder playback
    def read():
        with probe_lock: return probe_temps.get(pid)
    def grab():
        jpeg,err=_snap_from(cam,timeout=8)
        if not jpeg: jpeg,_w=_nvr_playback_frame(cam,time.time()-12)      # playback runs a few seconds behind live
        return jpeg or _rotbuf_at(time.time())
    try: probe,camr,decision,hi=_pv_run(pid,name,peak,t0,read,before=before,grab=grab if cam else None,camera=_pv_camera if cam else None)
    except Exception as e: print("pull_verify:",e); return
    left=None
    if decision!="keep":                                                  # about to question a credit: did the local watcher see a row leave?
        left=_rl_left(t0); t_end=time.time()+240
        while left is None and _rl_visit_open() and time.time()<t_end: time.sleep(5); left=_rl_left(t0)   # someone is still at the oven
        if left: decision="keep"
        elif left is None and decision=="undo": decision="ask"          # the camera cannot say: let staff decide, never take 4 back on our own
    why="probe back to %s° (was %s°), camera: %s"%(hi,peak,camr or "no check")
    if decision=="undo": _pull_undo(pid,name,"re-seated — "+why,int(t0*1000))
    elif decision=="ask": _rot_ask_add("verify","%s %s re-seated?"%(name,datetime.fromtimestamp(t0).strftime("%I:%M").lstrip("0")),pid,name,yes="Keep 4",no="Take back 4",pull_ts=int(t0*1000))
    try:
        with data_lock:
            log=list(db.get("pull_verify_log",[]) or []); log.append({"ts":int(time.time()),"probe":pid,"name":name,"peak":peak,
                "hi":hi,"probe_says":probe,"camera":camr,"cam_why":_PV_WHY.get("last",""),"local_left":left,"before_ago":int(t0-tb),"pull_ts":int(t0*1000),"decision":decision})
            db["pull_verify_log"]=log[-100:]; save_data(db)
    except Exception: pass
def _probe_credit_stock(pid,name,temp,peak=None):
    # Experimental probe-counting: called (in a thread) when a probe was detected pulled after cooking.
    # Adds one row (birds_per_row) of cooked chickens to available and logs it in the same credit trail
    # the camera uses, so the on-screen log shows exactly what happened.
    if _rot_mode()!="probe": return
    bpr=_rot_cfg().get("bpr",4) or 4
    try: rot_put_on(1,batch=False)                       # +bpr birds to 'available' (also persists rot_live)
    # NO batch timer here: _record_pull fires on the same confirmed pull and already started one.
    except Exception: return
    try:
        with data_lock:
            seq=int(db.get("rotcam_credit_seq",0))+1; db["rotcam_credit_seq"]=seq
            entry={"id":"probe_%d_%d"%(pid,int(time.time())),"num":seq,"ts":int(time.time()),"credited":True,
                   "auto":True,"source":"probe","rows":1,"birds":bpr,"shelves":[],
                   "reason":"%s reached done/overdone then dropped below %d°C (probe pulled) → +%d"%(name,int(settings.get("probe_pull_temp",60)),bpr),
                   "avail_after":round(ROT_LIVE.get("available",0),2),"shots":[]}
            log=list(db.get("rotcam_credit_log",[]) or []); log.append(entry); db["rotcam_credit_log"]=log[-60:]
            save_data(db)
    except Exception: pass
    threading.Thread(target=_pull_verify,args=(pid,name,peak,time.time()),daemon=True).start()

# ── LIVE FRIED-CHICKEN STOCK (whole pieces; 18/batch, ~15 min) ──
DEFAULT_FRIED_MAP={"2 PCS FRIED CHICKEN PACK|Regular":2,"3 PCS FRIED CHICKEN PACK|Regular":3,"2 PCS PACK SPECIAL|Regular":2}
# Chicken packs are combos from Nov 2026: Square records only the pieces, so the pack's chicken line is what gets counted.
ONE_LINE_ROT_MAP={"1/4 BBQ CHICKEN|Regular":0.25,"1/2 BBQ CHICKEN|Regular":0.5}
ONE_LINE_FRIED_MAP={"2 PCS FRIED CHICKEN|Regular":2,"3 PCS FRIED CHICKEN|Regular":3,"4 PCS FRIED CHICKEN|Regular":4}
def _rot_map():
    # Butterflied chicken is cooked in the oven, not on the spits: it never comes off this count (Marcel 6 + 10 Dec 2026),
    # even if an old saved map still lists it.
    return {k:v for k,v in {**((db.get("rotisserie") or {}).get("map") or DEFAULT_ROT_MAP),**ONE_LINE_ROT_MAP}.items() if "BUTTERFL" not in k.upper()}
def _fried_map(): return {**((db.get("fried") or {}).get("map") or DEFAULT_FRIED_MAP),**ONE_LINE_FRIED_MAP}
FRY_LIVE={"day":None,"available":0.0,"sold_today":0.0,"seen":[]}
fry_lock=threading.Lock()
_fl0=db.get("fry_live")                                   # restore across restarts
if isinstance(_fl0,dict):
    for _k in ("day","available","sold_today","seen"):
        if _k in _fl0: FRY_LIVE[_k]=_fl0[_k]
def _fry_cfg():
    f=db.get("fried") or {}
    return {"batch":f.get("batch",18),"open":f.get("open",18),"low_at":f.get("low_at",6)}
def _fry_save():
    with fry_lock: snap={k:FRY_LIVE[k] for k in ("day","available","sold_today","seen")}
    try:
        with data_lock: db["fry_live"]=snap; save_data(db)
    except Exception: pass
def _fry_reset_if_needed():
    c=_fry_cfg();today=datetime.now().strftime("%Y-%m-%d")
    if FRY_LIVE["day"]!=today:
        FRY_LIVE.update({"day":today,"available":float(c["open"]),"sold_today":0.0})   # keep 'seen' across rollover (see rot note)
        FRY_LIVE["seen"]=FRY_LIVE["seen"][-3000:]
def fry_reset_counts():
    with fry_lock:
        FRY_LIVE["day"]=datetime.now().strftime("%Y-%m-%d");FRY_LIVE["available"]=float(_fry_cfg()["open"]);FRY_LIVE["sold_today"]=0.0
        FRY_LIVE["seen"]=FRY_LIVE["seen"][-3000:]
    _fry_save()
def fry_state():
    with fry_lock:
        _fry_reset_if_needed();c=_fry_cfg()
        return {"available":round(FRY_LIVE["available"]),"sold_today":round(FRY_LIVE["sold_today"]),
                "low_at":c["low_at"],"batch":c["batch"],"square":bool((db.get("square_config",{}) or {}).get("access_token") and (db.get("square_config",{}) or {}).get("location_id"))}
def fry_put_on(batches):   # a finished batch went into the warmer → add straight to available
    c=_fry_cfg()
    with fry_lock: _fry_reset_if_needed();FRY_LIVE["available"]+=batches*c["batch"]
    _fry_save()
def fry_adjust(delta):
    with fry_lock: _fry_reset_if_needed();FRY_LIVE["available"]=max(0.0,FRY_LIVE["available"]+delta)
    _fry_save()
def fry_set(v):
    with fry_lock: _fry_reset_if_needed();FRY_LIVE["available"]=max(0.0,float(v))
    _fry_save()
def fry_deduct(pcs,oids):
    with fry_lock:
        _fry_reset_if_needed();FRY_LIVE["available"]=max(0.0,FRY_LIVE["available"]-pcs)
        FRY_LIVE["sold_today"]+=pcs;FRY_LIVE["seen"].extend(oids);FRY_LIVE["seen"]=FRY_LIVE["seen"][-3000:]
    _fry_save()

SALES_FEED={"day":None,"items":[]}
def sales_feed_add(oid,bbq,fried,sched,items,src,when=None):
    today=datetime.now().strftime("%Y-%m-%d")
    if SALES_FEED["day"]!=today: SALES_FEED.update({"day":today,"items":[]})
    t=when.astimezone().strftime("%H:%M:%S") if when else datetime.now().strftime("%H:%M:%S")  # actual order time, not when counted
    SALES_FEED["items"].append({"time":t,"order":(oid or "")[-6:],
        "bbq":round(bbq,2),"fried":round(fried),"sched":bool(sched),"items":items or [],"src":src or ""})
    SALES_FEED["items"]=SALES_FEED["items"][-600:]

def _parse_dt(s):
    if not s: return None
    try: return datetime.fromisoformat(s.replace("Z","+00:00"))
    except Exception: return None

# ── Sales board: persistent per-day stats ($ / orders / hourly / top sellers) + live speed-of-service ──
SOS_LIVE={"day":None,"open":{},"times":[],"done":set()}   # order→ready timing (in-memory; resets daily / on restart)
def _sales_stat_roll(today):
    st=db.setdefault("sales_stats",{})
    cur=st.get("today")
    if cur and cur.get("date") and cur["date"]!=today:                       # new day → archive yesterday's final
        hist=st.setdefault("history",{}); hist[cur["date"]]={k:cur.get(k) for k in ("date","sales","orders","bbq","fried","hourly","items")}   # save the FULL day (incl top sellers)
        for k in sorted(hist.keys())[:-70]: hist.pop(k,None)                 # keep ~10 weeks of history
        cur=None
    if not cur or cur.get("date")!=today:
        cur={"date":today,"sales":0.0,"orders":0,"bbq":0.0,"fried":0.0,"hourly":{},"items":{},"seen":[]}
        st["today"]=cur
    return cur
def _sales_stat_add(oid,eff,total,allitems,bbq,fried):
    # accumulate ONE order into today's board, self-deduping (the same order is re-seen every poll while OPEN)
    today=datetime.now().astimezone().date().isoformat()
    cur=_sales_stat_roll(today)
    seen=cur.setdefault("seen",[])
    if oid in seen: return False
    seen.append(oid)
    if len(seen)>3000: del seen[:len(seen)-3000]
    cur["sales"]=round(cur.get("sales",0)+(total or 0),2); cur["orders"]=cur.get("orders",0)+1
    cur["bbq"]=round(cur.get("bbq",0)+(bbq or 0),2); cur["fried"]=round(cur.get("fried",0)+(fried or 0),2)
    h=str((eff or datetime.now().astimezone()).astimezone().hour)
    hb=cur["hourly"].setdefault(h,{"sales":0.0,"orders":0,"bbq":0.0,"fried":0.0})
    hb["sales"]=round(hb["sales"]+(total or 0),2); hb["orders"]+=1
    hb["bbq"]=round(hb["bbq"]+(bbq or 0),2); hb["fried"]=round(hb["fried"]+(fried or 0),2)
    it=cur["items"]
    for nm,qty in (allitems or []):
        if nm: it[nm]=round(it.get(nm,0)+(qty or 0),2)
    if len(it)>400:
        for k in sorted(it,key=it.get)[:len(it)-400]: it.pop(k,None)
    return True
def _sos_track(oid,created,fulfilled,src):
    # speed of service: time from when an order first appears in OUR queue to when it's marked ready/done
    if _is_delivery_src(src): return                                        # courier pickups aren't a counter waiter
    today=datetime.now().astimezone().date().isoformat()
    if SOS_LIVE["day"]!=today: SOS_LIVE.update({"day":today,"open":{},"times":[],"done":set()})
    if oid in SOS_LIVE["done"]: return
    if not fulfilled:
        if oid not in SOS_LIVE["open"]: SOS_LIVE["open"][oid]=time.time()    # first time we see it waiting
    else:
        start=SOS_LIVE["open"].pop(oid,None)
        if start is not None:
            dur=(time.time()-start)/60.0
            if 0<=dur<=120: SOS_LIVE["times"].append(round(dur,1)); SOS_LIVE["times"]=SOS_LIVE["times"][-200:]
        SOS_LIVE["done"].add(oid)
def _sos_summary():
    t=SOS_LIVE.get("times") or []
    return {"avg_min":(round(sum(t)/len(t),1) if t else None),"served":len(t),"waiting":len(SOS_LIVE.get("open") or {})}
def _cook_plan():
    # "put X chickens on now": forecast NEXT hour's rotisserie demand (same weekday in history) vs current stock
    now=datetime.now().astimezone(); dow=now.weekday(); nexth=(now.hour+1)%24
    st=db.get("sales_stats",{}) or {}; vals=[]
    hist={}
    for _ in range(3):                                      # snapshot history (poll thread may rewrite it at midnight rollover)
        try: hist=dict(st.get("history",{}) or {}); break
        except RuntimeError: continue
    for date,day in hist.items():
        try: dd=datetime.fromisoformat(str(date))
        except Exception: continue
        if dd.weekday()!=dow: continue
        hb=(day.get("hourly") or {}).get(str(nexth)) or {}
        vals.append(float(hb.get("bbq",0) or 0))
    if vals: exp=sum(vals)/len(vals); have=True
    else:                                                   # no matching history yet → fall back to today's current-hour pace
        th=((st.get("today") or {}).get("hourly") or {}).get(str(now.hour)) or {}
        exp=float(th.get("bbq",0) or 0); have=False
    try:
        with rot_lock: cur=float(ROT_LIVE.get("available",0))
    except Exception: cur=0.0
    bpr=_rot_cfg().get("bpr",4) or 4; sb=int(round(max(0.0,exp-cur)))   # whole birds to put on
    return {"next_hour":nexth,"expected":round(exp,1),"current_stock":round(cur,1),
            "suggest_birds":sb,"suggest_rows":int(-(-sb//bpr)),"have_history":have,"samples":len(vals)}   # rows derived from birds so they agree

# ── COOK GUIDE (Marcel 7 Nov 2026): how many rotisserie birds to have cooked, and when to load the next row ──
# Demand  = birds sold per 15-min slot on the same weekday over the last 8 weeks (Square, recent weeks weigh
#           more), scaled by how today is tracking so far (pace).
# Supply  = cooked stock now + rows on the spit (each lands at its probe/oven ETA).
# Plan    = step through the rest of the day; whenever stock would fall under the safety margin, schedule a row
#           to go on one cook-time earlier. Birds older than the hold limit (quality_minutes) count as waste.
# The profile + safety margin are rebuilt nightly (~3am) from Square — read only, never writes to Square.
CG_SLOTS=96                                                    # 15-min slots in a day
def _cg_square_days(days=57):
    """{date: {slot: birds}} from Square orders (read only). Scheduled pre-orders count at their pickup time."""
    cfg=db.get("square_config",{}) or {}
    token=(cfg.get("access_token") or "").strip(); loc=(cfg.get("location_id") or "").strip()
    if not token or not loc: return {}
    bm=_rot_map()
    begin=(datetime.now(timezone.utc)-timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out={}; cursor=None
    for _pg in range(80):
        q={"location_ids":[loc],"query":{"filter":{"date_time_filter":{"created_at":{"start_at":begin}},"state_filter":{"states":["OPEN","COMPLETED"]}},"sort":{"sort_field":"CREATED_AT","sort_order":"ASC"}},"limit":500}
        if cursor: q["cursor"]=cursor
        req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(q).encode(),headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        for o in data.get("orders") or []:
            birds=0.0
            for li in o.get("line_items") or []:
                k=(li.get("name") or "").strip()+"|"+(li.get("variation_name") or "").strip()
                if k in bm:
                    try: birds+=float(li.get("quantity") or 0)*bm[k]
                    except Exception: pass
            if birds<=0: continue
            t=_parse_dt(o.get("created_at"))
            for fu in o.get("fulfillments") or []:
                pd=fu.get("pickup_details") or {}
                if pd.get("schedule_type")=="SCHEDULED" and pd.get("pickup_at"): t=_parse_dt(pd["pickup_at"]) or t
            if not t: continue
            t=t.astimezone(); dd=out.setdefault(t.date().isoformat(),[0.0]*CG_SLOTS)
            dd[(t.hour*60+t.minute)//15]+=birds
        cursor=data.get("cursor")
        if not cursor: break
    return out
def _cg_profile(days,dow,skip=None,decay=0.85):
    """Recency-weighted mean of the same weekday's slots (newest date weighs 1, then 0.85, 0.72…)."""
    ds=sorted((d for d in days if d!=skip and datetime.fromisoformat(d).weekday()==dow),reverse=True)
    if not ds: return None
    ws=[decay**i for i in range(len(ds))]; tw=sum(ws)
    return [sum(w*days[d][s] for d,w in zip(ds,ws))/tw for s in range(CG_SLOTS)]
def cook_guide_build():
    """Nightly: rebuild the per-weekday demand profile + learn the safety margin from how wrong the forecast was."""
    today=datetime.now().date().isoformat()
    days={d:v for d,v in _cg_square_days().items() if d<today and sum(v)>=5}   # skip today (partial) + closed days
    if len(days)<7: return {"ok":False,"error":"only %d days of sales"%len(days)}
    prof={str(w):[round(x,3) for x in (_cg_profile(days,w) or [0.0]*CG_SLOTS)] for w in range(7)}
    # Safety: forecast each of the last 28 days from the OTHER same-weekday days (leave one out), then look at
    # every 60-min window 11am–8pm. The 80th-percentile shortfall = how many spare birds keep us covered 4 times in 5.
    errs=[]
    for d in sorted(days)[-28:]:
        p=_cg_profile(days,datetime.fromisoformat(d).weekday(),skip=d)
        if not p: continue
        a=days[d]; pace=(sum(a[40:84])+8)/(sum(p[40:84])+8)   # same pace correction the live guide gets
        for s in range(44,80): errs.append(sum(a[s:s+4])-pace*sum(p[s:s+4]))
    errs.sort()
    safety=max(2.0,min(8.0,errs[int(len(errs)*0.8)])) if errs else float((db.get("rotisserie") or {}).get("safety",2))
    cg={"built":int(time.time()),"prof":prof,"safety":round(safety,1),"days":len(days),
        "day_avg":{w:round(sum(prof[w]),1) for w in prof}}
    with data_lock: db["cook_guide"]=cg; save_data(db)
    return {"ok":True,"days":len(days),"safety":cg["safety"],"day_avg":cg["day_avg"]}
def cook_guide_loop():
    time.sleep(90)
    while True:
        try:
            cg=db.get("cook_guide") or {}; now=datetime.now()
            if time.time()-(cg.get("built") or 0)>20*3600 and (now.hour>=3 or not cg.get("prof")):
                print("cook_guide:",cook_guide_build())
        except Exception as e: print("cook_guide build:",e)
        time.sleep(600)
def _cg_cook_mins():
    """Minutes for a fresh row to cook: oven physics when the oven probe is live and k is learned, else the
    median of recent probe pulls, else the configured average."""
    O=_oven_c(); k=_oven_k(); target=float(settings.get("cooked_temp",82))
    if O and k and O>target+5:
        m=math.log((O-4.0)/(O-target))/k                       # birds go on fridge-cold (~4°C)
        if 30<=m<=150: return int(round(m)),"oven %d°"%round(O)
    v=sorted(e["total_mins"] for e in (db.get("pull_log") or [])[-40:] if isinstance(e,dict) and isinstance(e.get("total_mins"),(int,float)) and 40<=e["total_mins"]<=120)
    if len(v)>=5: return int(v[len(v)//2]),"last %d pulls"%len(v)
    return int((db.get("rotisserie") or {}).get("cook_min",65)),"average"
def _cg_on_spit(now,cook):
    """Rows on the spit → [(unix ready, birds)]. Probed rows use their ETA (0 if already cooked, not yet pulled);
    extra rows the camera sees without a probe are assumed half-way through."""
    bpr=_rot_cfg().get("bpr",4) or 4; target=float(settings.get("cooked_temp",82)); rows=[]
    for pid in list(probe_state.keys()):
        ps=probe_state.get(pid) or {}; t=probe_temps.get(pid); hist=ps.get("hist") or []
        if t is None or not hist or now-hist[-1][0]>180 or ps.get("removed"): continue
        if t>=target: rows.append((now,bpr)); continue
        if t<20: continue                                      # probe lying about / just inserted into cold birds
        e=_probe_eta(pid)
        rows.append((now+(e["mins"] if e else cook/2)*60,bpr))
    try:
        if (db.get("rotcam_config") or {}).get("enabled") and now-(ROTCAM.get("last_ts") or 0)<900:
            for _ in range(max(0,int(ROTCAM.get("cooking") or 0)-len(rows))): rows.append((now+cook*30,bpr))
    except Exception: pass
    return rows
def _cook_guide(now=None):
    cg=db.get("cook_guide") or {}
    if not cg.get("prof"): return {"ok":False,"msg":"Learning sales history…"}
    rc=db.get("rotisserie") or {}; bpr=_rot_cfg().get("bpr",4) or 4
    now=now or time.time(); dt=datetime.fromtimestamp(now); midnight=datetime(dt.year,dt.month,dt.day).timestamp()
    prof=cg["prof"].get(str(dt.weekday())) or [0.0]*CG_SLOTS
    close=midnight+int(rc.get("close_hour",21))*3600; open_t=midnight+int(rc.get("open_hour",10))*3600
    last_load=midnight+int(rc.get("stop_load_hour",19))*3600; rows_max=int(rc.get("rows_max",6))
    hold=float(settings.get("quality_minutes",90) or 90)*60; safety=float(cg.get("safety") or rc.get("safety",2))
    cook,cook_src=_cg_cook_mins()
    # pace: today's sales vs what this weekday normally sells by now (pulled toward 1 while it's early)
    slot_now=(now-midnight)/900.0
    exp_so_far=sum(prof[:int(slot_now)])+(prof[int(slot_now)]*(slot_now%1) if slot_now<CG_SLOTS else 0)
    try:
        with rot_lock: _rot_reset_if_needed(); sold=float(ROT_LIVE.get("sold_today",0)); avail=max(0.0,float(ROT_LIVE.get("available",0)))
    except Exception: sold=0.0; avail=0.0
    pace=max(0.6,min(1.6,(sold+8)/(exp_so_far+8))) if exp_so_far>=3 else 1.0
    def dem(t0,t1):                                            # expected birds sold between two unix times
        tot=0.0; t=t0
        while t<t1:
            s=int((t-midnight)//900); e=min(t1,midnight+(s+1)*900)
            if 0<=s<CG_SLOTS: tot+=prof[s]*(e-t)/900.0
            t=e
        return tot*pace
    step=300; spit=_cg_on_spit(now,cook)
    def sim(loads):
        """FIFO through the day in 5-min steps → (first time stock < safety, stock series, waste, leftover)."""
        lots=[[now,avail]]+[[r,b] for r,b in spit]+[[t+cook*60,bpr] for t in loads]   # [ready_at, birds]
        t=now; short=None; early=None; series=[]; waste=0.0
        fix_t=now+cook*60                                      # a row loaded now can't help before this
        while t<close:
            need=dem(t,t+step)
            for L in sorted(lots):
                if L[0]>t or need<=0: continue
                take=min(L[1],need); L[1]-=take; need-=take
            for L in lots:
                if L[0]<=t and L[1]>0 and t-L[0]>hold: waste+=L[1]; L[1]=0
            stock=sum(L[1] for L in lots if L[0]<=t+step)
            series.append((t,stock))
            if stock<safety and t>=open_t and t<close-1800:
                if t<fix_t: early=early or t                   # already too late to cook for this dip
                elif short is None: short=t
            t+=step
        return short,series,waste,sum(L[1] for L in lots if L[0]<=close),early
    loads=[]
    for _ in range(40):
        short,series,waste,left,early=sim(loads)
        if short is None: break
        L=max(now,short-cook*60-step)
        if L>last_load: break
        busy=sum(1 for r,b in spit if r>L)+sum(1 for x in loads if x<=L<x+cook*60)
        if busy>=rows_max: break
        loads.append(L); loads.sort()
    short,series,waste,left,early=sim(loads)
    hm=lambda t: datetime.fromtimestamp(t).strftime("%-I:%M%p" if os.name!="nt" else "%#I:%M%p").lower()
    soon=[x for x in loads if x<=now+300]
    if soon: action="Put on %d row%s now"%(len(soon),"" if len(soon)==1 else "s"); act_kind="now"
    elif loads: action="Next row at %s"%hm(loads[0]); act_kind="later"
    elif now>=last_load: action="No more rows today"; act_kind="none"
    else: action="Enough cooked for now"; act_kind="none"
    groups=[]
    for x in loads:
        if groups and x-groups[-1]["t"]<=600: groups[-1]["rows"]+=1
        else: groups.append({"t":int(x),"at":hm(x),"rows":1})
    aim=[]
    for h in range(int(dt.hour)+1,int(rc.get("close_hour",21))):
        ht=midnight+h*3600
        if ht<open_t: continue
        aim.append({"hour":h,"at":hm(ht),"birds":int(round(safety+dem(ht,ht+2700)))})   # cover the next 45 min + margin
    chart=[{"t":int(t),"stock":round(s,1),"demand":round(dem(t,t+900),1)} for t,s in series if (t-now)<=3*3600 and int((t-midnight)//300)%3==0]
    return {"ok":True,"action":action,"kind":act_kind,"loads":groups,"aim":aim,"chart":chart,
            "stock":round(avail,1),"on_spit":len(spit),"cook_mins":cook,"cook_src":cook_src,"pace":round(pace,2),
            "sold":round(sold,1),"day_expected":round(sum(prof)*pace,0),"safety":safety,
            "short_at":(hm(early) if early else None),"waste":round(waste,1),"leftover":round(left,1),
            "built":cg.get("built"),"days":cg.get("days")}
_CG_CACHE={"t":0,"v":None}
def _cook_guide_payload():                                     # /temps is polled every few seconds by every screen
    if time.time()-_CG_CACHE["t"]>30:
        try: _CG_CACHE["v"]=_cook_guide()
        except Exception as e: _CG_CACHE["v"]={"ok":False,"msg":"error"}; print("cook_guide:",e)
        _CG_CACHE["t"]=time.time()
    return _CG_CACHE["v"]

def _is_delivery_src(src):
    # delivery-platform orders are picked up by a courier, not a customer waiting at the counter
    # (used by the speed-of-service timing)
    s=(src or "").lower().replace(" ","")
    return any(k in s for k in ("uber","doordash","menulog","deliveroo"))

def query_square_sales(cfg,minutes=40,states=("OPEN","COMPLETED")):
    # → per order: (id, bbq whole-bird equiv, fried pcs, scheduled_bool, due_datetime)
    token=(cfg.get("access_token") or "").strip();loc=(cfg.get("location_id") or "").strip()
    if not token or not loc: return []
    begin=(datetime.now(timezone.utc)-timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    bm=_rot_map()
    fm=_fried_map();out=[];allo=[];cursor=None
    for _pg in range(8):   # paginate so a full-day catch-up isn't truncated
        q={"location_ids":[loc],"query":{"filter":{"date_time_filter":{"created_at":{"start_at":begin}},"state_filter":{"states":list(states)}},"sort":{"sort_field":"CREATED_AT","sort_order":"ASC"}},"limit":500}
        if cursor: q["cursor"]=cursor
        req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(q).encode(),headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=12,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        allo+=data.get("orders") or [];cursor=data.get("cursor")
        if not cursor: break
    for o in allo:
        _cater_edit_apply(o)
        oid=o.get("id");birds=0.0;pcs=0.0;matched=[];all_li=[]
        for li in o.get("line_items") or []:
            name=(li.get("name") or "").strip();var=(li.get("variation_name") or "").strip();key=name+"|"+var
            try: q=float(li.get("quantity") or 0)
            except Exception: q=0
            if name: all_li.append((name+((" "+var) if var else ""),q))   # every item (for top-sellers)
            hit=False
            if key in bm: birds+=q*bm[key];hit=True
            if key in fm: pcs+=q*fm[key];hit=True
            elif name=="FRIED CHICKEN":
                mm=re.search(r"\d+",var);pcs+=q*(int(mm.group()) if mm else 1);hit=True
            if hit: matched.append(f"{int(q) if q==int(q) else q}x {name}"+(" "+var if var else ""))
        if not oid: continue   # every order is returned: the Sales board + speed-of-service count all of them
        src=(o.get("source") or {}).get("name") or ""
        created=_parse_dt(o.get("created_at"))
        sched=False;due=None;rname="";ff=[]                     # only SCHEDULED pre-orders get the 15-min gate
        for fu in o.get("fulfillments") or []:
            pd=fu.get("pickup_details") or {};dd=fu.get("delivery_details") or {}
            ff.append((fu.get("state") or "").upper())
            if (pd.get("schedule_type") or dd.get("schedule_type"))=="SCHEDULED":
                d=_parse_dt(pd.get("pickup_at") or dd.get("deliver_at"))
                if d: sched=True;due=d if (due is None or d<due) else due
            else:
                # Ordered online after hours for the next opening (Rachael Burgin, 11 Dec 2026): Square calls it ASAP but
                # gives a pickup time hours later. It is a pre-order: it comes off the count 15 min before pickup, on the
                # pickup day, not at order time the night before.
                d=_parse_dt(pd.get("pickup_at") or dd.get("deliver_at"))
                if d and created and (d-created)>timedelta(minutes=90): sched=True;due=d if (due is None or d<due) else due
            rec=(pd.get("recipient") or dd.get("recipient") or {})
            if not rname and rec.get("display_name"): rname=rec.get("display_name")
        # "done on the pass KDS" = every fulfillment is marked ready/done. Square sets PREPARED when an order
        # is bumped/completed on the KDS (COMPLETED only happens at final pickup), so PREPARED clears it too.
        fulfilled=bool(ff) and all(s in ("PREPARED","COMPLETED","CANCELED","CANCELLED","FAILED") for s in ff)
        oname=(o.get("ticket_name") or "").strip() or rname or (o.get("reference_id") or "").strip() or ("#"+(oid or "")[-5:])
        try: total=float((o.get("total_money") or {}).get("amount") or 0)/100.0   # order $ value (Square gives cents)
        except Exception: total=0.0
        out.append((oid,birds,pcs,sched,due,created,matched,src,oname,fulfilled,total,all_li))
    return out

_PRE_PENDING={}   # paid pre-orders waiting for their pickup time (order id -> query_square_sales row)
ORDERS_LIVE={"board":[],"alerts":[],"ts":0}   # KDS-mirror board + catering/large popup alerts (rebuilt each poll)
def _kds_fetch(cfg):
    # ALL currently-OPEN orders with their full item lists + fulfillment + schedule, for the on-dash orders board
    # and the catering/large-order popup. Wide created-at window so catering pre-orders booked days ahead are seen.
    token=(cfg.get("access_token") or "").strip(); loc=(cfg.get("location_id") or "").strip()
    if not token or not loc: return []
    def _search(states,begin,maxpg):
        res=[]; cursor=None
        for _pg in range(maxpg):
            q={"location_ids":[loc],"query":{"filter":{"date_time_filter":{"created_at":{"start_at":begin}},"state_filter":{"states":states}},"sort":{"sort_field":"CREATED_AT","sort_order":"ASC"}},"limit":500}
            if cursor: q["cursor"]=cursor
            req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(q).encode(),headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
            with urllib.request.urlopen(req,timeout=12,context=SSL_CTX) as r: data=json.loads(r.read().decode())
            res+=data.get("orders") or []; cursor=data.get("cursor")
            if not cursor: break
        return res
    # OPEN: wide window catches scheduled catering pre-orders. COMPLETED (recent): in-store POS orders are PAID
    # (state COMPLETED) the moment they're rung up, but still sit on the KDS until bumped — so fetch those too and
    # let the fulfillment-state check below decide what's still waiting. Merge + dedupe.
    begin_open=(datetime.now(timezone.utc)-timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")   # catering is booked up to months ahead
    begin_done=(datetime.now(timezone.utc)-timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    allo=[]; _seen=set()
    for o in _search(["OPEN"],begin_open,8)+_search(["COMPLETED"],begin_done,8):
        oid=o.get("id")
        if oid and oid not in _seen: _seen.add(oid); _cater_edit_apply(o); allo.append(o)
    global _KDS_RAW
    _KDS_RAW={"ts":time.time(),"orders":allo}   # raw orders (with fulfillment uids/versions) for the auto-complete tick
    out=[]
    bm=_rot_map()   # same whole-bird equivalents the stock deduction uses
    for o in allo:
        oid=o.get("id")
        if not oid: continue
        if not (o.get("fulfillments")): continue   # no fulfillment = not a kitchen order (invoice / payment link) — never hits the KDS, can't be bumped; keep it off the board
        items=[]; icount=0; birds=0.0; cater=False; _cv=_cater_var_ids()
        for li in o.get("line_items") or []:
            nm=(li.get("name") or "").strip()
            if not nm: continue
            var=(li.get("variation_name") or "").strip()
            try: q=int(float(li.get("quantity") or 1))
            except (TypeError,ValueError): q=1
            icount+=q
            if (nm+"|"+var) in bm: birds+=q*bm[nm+"|"+var]
            if "CATER" in (nm+" "+var).upper() or li.get("catalog_object_id") in _cv: cater=True
            mods=[m.get("name") for m in (li.get("modifiers") or []) if m.get("name")]
            it=_ord_names({"n":nm+((" "+var) if (var and var.lower()!="regular") else ""),"q":q},li,nm,var)
            if mods: it["mods"]=mods
            note=(li.get("note") or "").strip()
            if note: it["note"]=note
            items.append(it)
        ff=[(fu.get("state") or "").upper() for fu in (o.get("fulfillments") or [])]
        fulfilled=bool(ff) and all(s in ("PREPARED","COMPLETED","CANCELED","CANCELLED","FAILED") for s in ff)
        sched=False; due=None; rname=""; phone=""; ftype=""
        for fu in o.get("fulfillments") or []:
            pd=fu.get("pickup_details") or {}; dd=fu.get("delivery_details") or {}
            if not ftype: ftype="DELIVERY" if (fu.get("type")=="DELIVERY" or dd) else "PICKUP"
            if (pd.get("schedule_type") or dd.get("schedule_type"))=="SCHEDULED":
                dt=_parse_dt(pd.get("pickup_at") or dd.get("deliver_at"))
                if dt: sched=True; due=dt if (due is None or dt<due) else due
            rec=(pd.get("recipient") or dd.get("recipient") or {})
            if not rname and rec.get("display_name"): rname=rec.get("display_name")
            if not phone and rec.get("phone_number"): phone=rec.get("phone_number")
        name=(o.get("ticket_name") or "").strip() or rname or (o.get("reference_id") or "").strip() or ("#"+oid[-5:])
        try: total=float((o.get("total_money") or {}).get("amount") or 0)/100.0
        except (TypeError,ValueError): total=0.0
        paid,due_amt=_ord_paid(o,total)
        out.append({"id":oid,"name":name,"items":items,"icount":icount,"src":(o.get("source") or {}).get("name") or "",
                    "total":round(total,2),"sched":sched,"due":(due.isoformat() if due else None),
                    "created":o.get("created_at"),"fulfilled":fulfilled,
                    "picked":(bool(ff) and all(s=="COMPLETED" for s in ff)),   # courier/customer has collected it
                    "birds":round(birds,2),"cater":cater,"paid":paid,"due_amt":due_amt,"ftype":ftype,
                    "cust":rname,"phone":phone})
        if o.get("_ed"): out[-1].update(o["_ed"])
    return out
# ── EDITED + COMBINED CATERING ORDERS (Marcel 13 Dec 2026) ─────────────────────────────────────────────
# Kept on the dash only; nothing is written to Square. db["cater_edits"] = {order_id: {due,name,phone,ftype,addr,note,at}}
# holds just what staff changed. It is laid over the raw order as it arrives, so the card, ticket, alarms, customer board
# and chicken count all work from the new time. db["cater_links"] = {second_order: {"main":first_order,...}} shows two
# orders as one card; the second one follows the first one's pickup time.
def _cater_edit_apply(o):
    e=(db.get("cater_edits") or {}).get(o.get("id"))
    if not e or not o.get("fulfillments"): return o
    was={"due":None,"name":"","phone":"","ftype":""}
    for fu in o["fulfillments"]:
        k="delivery_details" if (fu.get("delivery_details") or fu.get("type")=="DELIVERY") else "pickup_details"
        pd=dict(fu.get(k) or {}); rec=dict(pd.get("recipient") or {}); at="deliver_at" if k=="delivery_details" else "pickup_at"
        if not was["ftype"]:
            was={"due":pd.get(at) if pd.get("schedule_type")=="SCHEDULED" else None,"name":rec.get("display_name") or "",
                 "phone":rec.get("phone_number") or "","ftype":"DELIVERY" if k=="delivery_details" else "PICKUP"}
        if e.get("name"): rec["display_name"]=e["name"]
        if e.get("phone"): rec["phone_number"]=e["phone"]
        if rec: pd["recipient"]=rec
        when=e.get("due") or pd.get(at)
        if e.get("due"): pd["schedule_type"]="SCHEDULED"
        if e.get("ftype"):
            fu.pop(k,None); k="delivery_details" if e["ftype"]=="DELIVERY" else "pickup_details"; fu["type"]=e["ftype"]
            pd.pop(at,None); at="deliver_at" if e["ftype"]=="DELIVERY" else "pickup_at"
        if when: pd[at]=when
        fu[k]=pd
    ed={"edited":True,"was":was}
    for k in ("note","addr"):
        if e.get(k): ed[k]=e[k]
    if e.get("due"): ed["marked"]=e.get("at")                    # new time = its alarms count from when it was changed
    o["_ed"]=ed
    return o
def _ord_join(items):
    """The same item on several lines becomes one line with the total (Marcel 13 Dec 2026). Different options stay apart."""
    out=[]; at={}
    for it in items or []:
        key=(it.get("n"),it.get("v"),tuple(sorted(str(m) for m in it.get("mods") or [])),it.get("note"))
        if key in at: at[key]["q"]=(at[key].get("q") or 1)+(it.get("q") or 1); continue
        at[key]=dict(it); out.append(at[key])
    return out
def _cater_combine(main,kids):
    """One card for a customer's two (or more) orders: everything on it, money added up, first order's name and time."""
    ps=[main]+kids; m=dict(main)
    m["own"]={k:main.get(k) for k in ("items","total","note","paid","due_amt")}
    m["parts"]=[{k:p.get(k) for k in ("id","name","cust","total","paid","due_amt","src","created","manual")} for p in ps]
    m["items"]=[i for p in ps for i in (p.get("items") or [])]
    for k in ("total","due_amt"): m[k]=round(sum(float(p.get(k) or 0) for p in ps),2)
    for k in ("icount","birds"): m[k]=sum(p.get(k) or 0 for p in ps)
    m["paid"]=all(p.get("paid") is not False for p in ps)
    m["note"]=" / ".join(p["note"] for p in ps if p.get("note"))
    return m
def _ord_paid(o,total=None):
    """(paid?, amount still owing $) for a raw Square order. net_amount_due is what Square says is left to pay."""
    if total is None:
        try: total=float((o.get("total_money") or {}).get("amount") or 0)/100.0
        except (TypeError,ValueError): total=0.0
    nad=(o.get("net_amount_due_money") or {}).get("amount")
    try:
        if nad is not None: owe=float(nad)/100.0
        else: owe=0.0 if (o.get("tenders") or (o.get("state") or "").upper()=="COMPLETED") else float(total)
    except (TypeError,ValueError): owe=0.0
    return (owe<=0.004, round(max(owe,0.0),2))
def _ord_names(it,li,nm,var):
    """Order item lines like Square: b = name alone, v = size on its own line, k = the short kitchen name. n stays as it was."""
    if var and var.lower()!="regular": it["b"]=nm; it["v"]=var
    try:
        _ck_kitchen_name(li); vid=li.get("catalog_object_id") or ""      # keeps the kitchen-name list fresh
        k=_CK_KN["map"].get(vid) or CK_KITCHEN_FALLBACK.get(vid)
        if k and k.strip().upper()!=nm.upper(): it["k"]=k.strip()
    except Exception: pass
    return it
def _ord_items(o):
    """Item list in the board's shape ({n,q,mods?,note?}) + item count, for any raw Square order."""
    items=[]; n=0
    for li in o.get("line_items") or []:
        nm=(li.get("name") or "").strip()
        if not nm: continue
        var=(li.get("variation_name") or "").strip()
        try: q=int(float(li.get("quantity") or 1))
        except (TypeError,ValueError): q=1
        n+=q
        it=_ord_names({"n":nm+((" "+var) if (var and var.lower()!="regular") else ""),"q":q},li,nm,var)
        mods=[m.get("name") for m in (li.get("modifiers") or []) if m.get("name")]
        if mods: it["mods"]=mods
        if (li.get("note") or "").strip(): it["note"]=li["note"].strip()
        items.append(it)
    return items,n

# ── IN-STORE CATERING (Marcel 3 Dec 2026) ────────────────────────────────────────────────────────────
# A catering order rung up on the POS comes through as a normal order (no date/time). Staff pick it from the
# recent orders on the Orders page, enter customer / phone / pickup date + time, and from then on it is a
# catering order: shown under Catering, sorted by pickup, same alarms (8:30pm the night before + the morning
# of) and auto-print as online catering. db["cater_manual"] = {order_id: {name,phone,due,ftype,addr,note,
# items,icount,total,created,src,marked}}; paid status + items are refreshed from Square every minute.
CATER_MANUAL_LIVE={"list":[],"ts":0,"birds":{}}
_SKIP_PICK_SRC={"square online","uber eats","doordash","menulog","deliveroo"}
def _sq_hdr_loc(cfg):
    token=(cfg.get("access_token") or "").strip(); loc=(cfg.get("location_id") or "").strip()
    if not token or not loc: return None,None
    return {"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"},loc
def _cater_manual_refresh(cfg,force=False):
    man=dict(db.get("cater_manual") or {})
    if not man: CATER_MANUAL_LIVE.update({"list":[],"ts":time.time()}); return
    if not force and time.time()-CATER_MANUAL_LIVE.get("ts",0)<60: return
    CATER_MANUAL_LIVE["ts"]=time.time()
    raw={}
    hdr,loc=_sq_hdr_loc(cfg)
    if hdr:
        ids=list(man.keys())
        for i in range(0,len(ids),100):
            try:
                req=urllib.request.Request(SQUARE_BASE+"/v2/orders/batch-retrieve",data=json.dumps({"location_id":loc,"order_ids":ids[i:i+100]}).encode(),headers=hdr)
                with urllib.request.urlopen(req,timeout=12,context=SSL_CTX) as r:
                    for o in (json.loads(r.read().decode()).get("orders") or []): raw[o.get("id")]=o
            except Exception as e: print("cater_manual:",str(e)[:120])
    now=datetime.now(timezone.utc); out=[]; drop=[]; upd={}
    for oid,m in man.items():
        du=_parse_dt(m.get("due"))
        if du and (now-du).total_seconds()>2*86400: drop.append(oid); continue      # long gone - forget it
        e={"id":oid,"manual":True,"cater":True,"sched":True,"name":m.get("name") or "","cust":m.get("name") or "",
           "phone":m.get("phone") or "","due":m.get("due"),"ftype":m.get("ftype") or "PICKUP","addr":m.get("addr") or "",
           "note":m.get("note") or "","items":m.get("items") or [],"icount":m.get("icount") or 0,"total":m.get("total") or 0,
           "created":m.get("created"),"marked":m.get("marked"),"src":m.get("src") or "Point of Sale",
           "paid":bool(m.get("paid")),"due_amt":m.get("due_amt") or 0,"birds":0,"fulfilled":False}
        o=raw.get(oid)
        if o:
            if (o.get("state") or "").upper() in ("CANCELED","CANCELLED"): drop.append(oid); continue
            its,n=_ord_items(o)
            if its: e["items"]=its; e["icount"]=n
            try: e["birds"]=_order_bbq_birds(o); CATER_MANUAL_LIVE.setdefault("birds",{})[oid]=e["birds"]
            except Exception: pass
            try: e["total"]=round(float((o.get("total_money") or {}).get("amount") or 0)/100.0,2)
            except (TypeError,ValueError): pass
            e["paid"],e["due_amt"]=_ord_paid(o,e["total"])
            if (m.get("paid"),m.get("due_amt"),m.get("items"))!=(e["paid"],e["due_amt"],e["items"]):
                upd[oid]={"paid":e["paid"],"due_amt":e["due_amt"],"items":e["items"],"icount":e["icount"],"total":e["total"]}
        out.append(e)
    if drop or upd:
        with data_lock:
            cur=dict(db.get("cater_manual") or {})
            for oid in drop: cur.pop(oid,None)
            for oid,u in upd.items():
                if oid in cur: cur[oid]=dict(cur[oid],**u)
            db["cater_manual"]=cur; save_data(db)
    out.sort(key=lambda x:x.get("due") or "9")
    CATER_MANUAL_LIVE["list"]=out
def _cater_eve_at(b):
    """8:30pm the night before a catering order's day (Marcel 3 Dec 2026), or None if it was booked after that."""
    du=_parse_dt(b.get("due")) if b.get("due") else None
    if not du: return None
    eve=(du.astimezone()-timedelta(days=1)).replace(hour=20,minute=30,second=0,microsecond=0)
    booked=_parse_dt(b.get("marked") or b.get("created"))
    if booked and booked>=eve: return None
    return eve
# ── CATERING PRE-ORDER ALARM (Marcel 20 Nov 2026: "we don't get any surprise catering") ───────────────────
# An order with anything from the catering menu (Square categories in _CATERING_CATS, not KIDS MEALS - those
# are retail kids packs) gets an alarm on the dashes + a phone push + an automatic kitchen printout:
#   ordered for the SAME day -> straight away;  ordered on an EARLIER day -> 10:20am on the day it's due
#   (or 1 hour before it's due, if that's earlier). Fires once per order; db["cater_fired"] remembers.
_CATER_VARS={"ids":set(),"ts":0.0,"busy":False}
def _cater_vars_refresh():
    try:
        cats={o.get("id") for o in _sq_catalog_list("CATEGORY")
              if (o.get("category_data") or {}).get("name") in (_CATERING_CATS-{"KIDS MEALS"})}
        ids=set()
        if cats:
            for o in _sq_catalog_list("ITEM"):
                idt=o.get("item_data") or {}
                if any(c.get("id") in cats for c in (idt.get("categories") or [])):
                    ids.update(v.get("id") for v in (idt.get("variations") or []) if v.get("id"))
        if ids: _CATER_VARS["ids"]=ids
        _CATER_VARS["ts"]=time.time()
    except Exception as e:
        print("cater_vars:",str(e)[:120]); _CATER_VARS["ts"]=time.time()-1500   # retry in 5 min
    finally: _CATER_VARS["busy"]=False
def _cater_var_ids():
    if time.time()-_CATER_VARS["ts"]>1800 and not _CATER_VARS["busy"]:
        _CATER_VARS["busy"]=True; threading.Thread(target=_cater_vars_refresh,daemon=True).start()
    return _CATER_VARS["ids"]
def _cater_fire_at(b):
    """When this catering order should alarm (aware datetime), or None."""
    cr=_parse_dt(b.get("created"))
    if not cr: return None
    due=_parse_dt(b.get("due")) if b.get("due") else None
    if not due: return cr                                   # ASAP order = now
    crl=cr.astimezone(); dl=due.astimezone()
    if dl.date()<=crl.date() and not b.get("marked"): return cr                     # ordered for today -> straight away
    at=min(dl.replace(hour=10,minute=20,second=0,microsecond=0),dl-timedelta(minutes=60))
    mk=_parse_dt(b.get("marked")) if b.get("marked") else None
    if mk and at<mk: at=dl-timedelta(minutes=60); at=at if at>mk else None   # staff just moved it: they know about it
    return max(at,cr) if at else None
def _cater_fire(a):
    when=""
    d=_parse_dt(a.get("due")) if a.get("due") else None
    if d: when=d.astimezone().strftime("%a %d %b %H:%M")
    msg=("Due "+when+" - " if when else "")+"%d items, $%.2f"%(a.get("icount") or 0,a.get("total") or 0)
    topic=((db.get("tables_watch") or {}).get("ntfy_topic") or "").strip()
    if topic:
        try: _ntfy_push(topic,"Catering order: "+(a.get("name") or ""),msg)
        except Exception as e: print("cater ntfy:",str(e)[:100])
    # Automatic kitchen printout removed 5 Dec 2026 (Marcel): the Orders page shows it; Print is manual.
def _orders_refresh(cfg):
    global ORDERS_LIVE
    try:
        board=_kds_fetch(cfg)
    except Exception as e:
        return   # transient Square hiccup → keep the last board
    try: _packev_tick(board)             # delivery pack evidence: snap the packing cam when an Uber/DoorDash order is bumped
    except Exception as e: print("packev:",str(e)[:100])
    now=datetime.now(timezone.utc)
    oc=db.get("order_alert") or {}
    enabled=oc.get("enabled",True)
    # Popup rule (owner, 7 Aug 2026): a big-order heads-up should mean CATERING ITEMS or 4+ CHICKENS —
    # not every scheduled pickup. Online/phone orders arrive as SCHEDULED, so the old sched trigger
    # popped for basically everything. sched/min_total/min_items survive as opt-ins only.
    schedOn=oc.get("sched",False)
    caterOn=oc.get("cater",True)
    try: minB=float(oc.get("min_birds",4) or 0)
    except (TypeError,ValueError): minB=4.0
    try: minT=float(oc.get("min_total",0) or 0)
    except (TypeError,ValueError): minT=0.0
    try: minI=int(oc.get("min_items",0) or 0)
    except (TypeError,ValueError): minI=0
    try: win=int((db.get("orders_board_window") or 15))
    except (TypeError,ValueError): win=15
    # Paid counter sales: Square auto-COMPLETES their fulfillment the moment they're rung up, while
    # they're still sitting unmade on the KDS — the API carries NO still-on-KDS signal for them (the
    # KDS bump never reaches the Orders API). Confirmed live 2026-08-01 against the physical KDS: three
    # numbered paid tickets on the KDS, none on the board; the open-account (unpaid) one showed fine.
    # So paid POS orders are shown for a WINDOW after they're rung up instead — they clear by timer,
    # not by bump, because no bump signal exists to obey. Window: db['orders_pos_show_min'] (default 12).
    try: win_pos=int(db.get("orders_pos_show_min") or 12)
    except (TypeError,ValueError): win_pos=12
    def _pos_recent(b):
        if b.get("fulfilled") and (b.get("src") or "")=="Point of Sale" and not b.get("sched"):
            d=_parse_dt(b.get("created"))
            return bool(d and (now-d).total_seconds()<win_pos*60)
        return False
    # Payment Links NEVER reach the KDS, so they can't be bumped and sit on the board for ever
    # (owner, 7 Aug: a paid catering order stuck there with no way to clear it). Hide by default.
    hide_src={s.strip().lower() for s in (db.get("orders_hide_sources") or ["Payment Links"]) if str(s).strip()}
    # A ticket nobody ever bumped shouldn't haunt the board either — one was still showing from 19 Jul.
    try: stale_h=float(db.get("orders_stale_hours") or 24)
    except (TypeError,ValueError): stale_h=24.0
    def _stale(b):
        if not stale_h: return False
        eff=_parse_dt(b["due"]) if (b.get("sched") and b.get("due")) else _parse_dt(b.get("created"))
        return bool(eff and (now-eff).total_seconds()>stale_h*3600)
    open_tk=[b for b in board
             if (not b["fulfilled"] or _pos_recent(b))
             and (b.get("src") or "").strip().lower() not in hide_src
             and not _stale(b)]
    live_ids=set(b["id"] for b in open_tk)
    # Board shows ALL open kitchen orders — INCLUDING scheduled catering/pre-orders (tagged with their due
    # time) so the owner sees + preps them ahead, not only within the KDS fire window. Soonest-relevant first.
    def _eff(b):
        d=_parse_dt(b["due"]) if (b.get("sched") and b.get("due")) else _parse_dt(b.get("created"))
        return d or now
    tickets=sorted(open_tk,key=_eff)
    # catering / large alerts — surfaced IMMEDIATELY (ahead of the KDS window), once each until dismissed
    seen=set(db.get("order_alert_seen") or [])
    if seen-live_ids:                                # prune ids that have left the board
        with data_lock: db["order_alert_seen"]=[x for x in (db.get("order_alert_seen") or []) if x in live_ids]; save_data(db)
        seen=live_ids & seen
    alerts=[]
    cseen=set(db.get("cater_seen") or [])
    cdone=dict(db.get("cater_done") or {})            # catering orders staff tapped Done on: {id: iso when}; no alarms, greyed, gone next day
    try: _cater_manual_refresh(cfg)
    except Exception as e: print("cater_manual refresh:",str(e)[:120])
    _here=live_ids|{m["id"] for m in (CATER_MANUAL_LIVE.get("list") or [])}
    links={c:l["main"] for c,l in (db.get("cater_links") or {}).items() if c in _here and (l.get("main") in _here or l.get("main") in cdone)}
    mains=set(links.values())                        # an order another one was combined into is catering, whatever is in it
    def _is_cater(b): return caterOn and (b["id"] in mains or (b.get("cater") and (b.get("sched") or (b.get("src") or "")!="Point of Sale")))
    if enabled:
        for b in open_tk:
            if b["id"] in links: continue            # part of a combined order: the first order does the alarms
            if _is_cater(b):                         # catering: only at its alarm time, with its own Got it
                if b["id"] in cseen or b["id"] in cdone: continue
                fa=_cater_fire_at(b)
                if not fa or now<fa: continue
                du=_parse_dt(b.get("due")) if b.get("due") else None
                if du and (now-du).total_seconds()>1800: continue   # long past its pickup - not a heads-up any more
                a=dict(b); a["reason"]="Catering order"; a["cater_alert"]=True; alerts.append(a); continue
            if b["id"] in seen: continue
            why=[]
            if minB and b.get("birds",0)>=minB: why.append("%g chickens"%b["birds"])
            if schedOn and b["sched"]: why.append("Pre-order")
            if minT and b["total"]>=minT: why.append("$%d order"%int(b["total"]))
            if minI and b["icount"]>=minI: why.append("%d items"%b["icount"])
            if why:
                a=dict(b); a["reason"]=" · ".join(why); alerts.append(a)
    # ── in-store catering (marked by staff) + the 8:30pm night-before alarm for every catering order ──
    manual=[m for m in (CATER_MANUAL_LIVE.get("list") or [])
            if not (_parse_dt(m.get("due")) and (now-_parse_dt(m["due"])).total_seconds()>3*3600)]   # gone 3 h after pickup
    man_ids={m["id"] for m in (CATER_MANUAL_LIVE.get("list") or [])}
    tickets=[b for b in tickets if b["id"] not in man_ids]
    cater_list=sorted([dict(b) for b in tickets if _is_cater(b)]+manual,key=lambda x:(_parse_dt(x.get("due") or x.get("created")) or now+timedelta(days=999)).timestamp())
    today=datetime.now().date(); keep=[]
    for b in cater_list:                                   # Done (Marcel 6 Dec 2026): greyed COMPLETED card for the rest of that day, then gone
        dt=_parse_dt(cdone.get(b["id"])) if b["id"] in cdone else None
        b["done"]=cdone.get(b["id"]) if dt else None
        if dt and dt.astimezone().date()<today: continue
        keep.append(b)
    cater_list=keep
    if links and caterOn:
        allb={b["id"]:b for b in board}; allb.update({m["id"]:m for m in (CATER_MANUAL_LIVE.get("list") or [])})
        kids={}
        for c,m in links.items(): kids.setdefault(m,[]).append(allb[c])
        cater_list=[_cater_combine(b,sorted(kids[b["id"]],key=lambda x:x.get("created") or "")) if b["id"] in kids else b
                    for b in cater_list if b["id"] not in links]
        full={b["id"]:b for b in cater_list if b.get("parts")}
        alerts=[dict(a,**{k:full[a["id"]][k] for k in ("items","icount","total","paid","due_amt","note","birds")}) if a["id"] in full else a for a in alerts]
        manual=[full.get(m["id"],m) for m in manual if m["id"] not in links]
        tickets=[dict(b,**{"in":links[b["id"]]}) if b["id"] in links else b for b in tickets]   # still on the kitchen board, hidden on the Orders page
    if enabled and caterOn:
        alert_ids={a["id"] for a in alerts}
        for m in manual:                                   # morning-of alarm for in-store catering
            if m["id"] in cseen or m["id"] in alert_ids or m["id"] in cdone: continue
            du=_parse_dt(m.get("due")); mk=_parse_dt(m.get("marked"))
            if not du: continue
            dl=du.astimezone(); fa=min(dl.replace(hour=10,minute=20,second=0,microsecond=0),dl-timedelta(minutes=60))
            if mk and fa<mk: fa=(dl-timedelta(minutes=60)) if (dl-timedelta(minutes=60))>mk else None
            if fa and now>=fa and (now-du).total_seconds()<=1800:
                a=dict(m); a["reason"]="Catering order"; a["cater_alert"]=True; alerts.append(a); alert_ids.add(m["id"])
        for b in cater_list:                               # 8:30pm the night before (Marcel 3 Dec 2026)
            k=b["id"]+"|eve"
            if k in cseen or b["id"] in alert_ids or b["id"] in cdone: continue
            eve=_cater_eve_at(b); du=_parse_dt(b.get("due"))
            if not eve or not du or now<eve: continue
            if now>=du.astimezone().replace(hour=7,minute=0,second=0,microsecond=0): continue   # morning alarm takes over
            a=dict(b); a["reason"]="Catering tomorrow"; a["cater_alert"]=True; a["eve"]=True; a["ack"]=k; alerts.append(a)
    fired=dict(db.get("cater_fired") or {}); newf=[a for a in alerts if a.get("cater_alert") and not a.get("eve") and a["id"] not in fired]
    if newf or any(k not in live_ids and time.time()-v>3*86400 for k,v in fired.items()):
        for a in newf: fired[a["id"]]=time.time()
        fired={k:v for k,v in fired.items() if k in live_ids or time.time()-v<=3*86400}
        with data_lock: db["cater_fired"]=fired; save_data(db)
        for a in newf: threading.Thread(target=_cater_fire,args=(a,),daemon=True).start()
    ORDERS_LIVE={"board":tickets,"cater":cater_list,"alerts":alerts,"ts":int(time.time()*1000),
                 "cfg":{"min_total":minT,"min_items":minI,"sched":schedOn,"enabled":enabled,"window":win,
                        "min_birds":minB,"cater":caterOn}}

# ── AUTO-COMPLETE PICKED-UP ORDERS (16 Sep 2026) ────────────────────────────────────────────────
# Square's KDS "done" only sets a fulfillment to PREPARED ("ready"). The order itself stays OPEN until
# someone marks it PICKED UP on the POS Orders screen — a step that stopped being done around 17 Jul
# 2026, so every Square Online + Kiosk order since sits OPEN forever (1,800+ by mid-Sep; ~$11k/wk that
# any COMPLETED-only report silently drops). Square has no auto-complete setting, so this does it:
# every minute, any paid order from the configured sources whose fulfillments are all PREPARED for
# longer than `minutes` gets its fulfillments set to COMPLETED (= picked up), which closes the order.
# Uses the raw orders the board already fetched (no extra reads). Writes are capped per tick so the
# backlog drains gently. Config db["sq_autocomplete"]; log db["sq_autocomplete_log"] (last 300).
_KDS_RAW={"ts":0,"orders":[]}
_AUTOC={"last":0,"done":0,"err":""}
_AUTOC_DEFAULTS={"enabled":True,"minutes":20,"sources":["Square Online","Kiosk"],"per_tick":25,"every":60}
def _autoc_cfg():
    c=dict(_AUTOC_DEFAULTS); c.update(db.get("sq_autocomplete") or {})
    try: c["minutes"]=max(1,int(c.get("minutes") or 20))
    except (TypeError,ValueError): c["minutes"]=20
    try: c["per_tick"]=max(1,min(100,int(c.get("per_tick") or 25)))
    except (TypeError,ValueError): c["per_tick"]=25
    c["sources"]=[str(x).strip() for x in (c.get("sources") or []) if str(x).strip()]
    return c
def _autoc_candidates(orders,cfg,now=None):
    """Orders that would be marked picked up now: OPEN, from a configured source, fully paid, every
    fulfillment PREPARED (or already terminal) for longer than the delay. Returns (order, [prepared uids])."""
    now=now or datetime.now(timezone.utc); out=[]
    for o in orders or []:
        if (o.get("state") or "").upper()!="OPEN": continue
        if ((o.get("source") or {}).get("name") or "") not in cfg["sources"]: continue
        try:
            if int((o.get("net_amount_due_money") or {}).get("amount") or 0)>0: continue   # unpaid → leave alone
        except (TypeError,ValueError): continue
        fus=o.get("fulfillments") or []
        if not fus: continue
        if any((f.get("state") or "").upper() not in ("PREPARED","COMPLETED","CANCELED","CANCELLED","FAILED") for f in fus): continue
        prepared=[f.get("uid") for f in fus if (f.get("state") or "").upper()=="PREPARED" and f.get("uid")]
        # fulfillments all done but the ORDER still OPEN (first-day bug: marking the fulfillment COMPLETED alone
        # does not close the order) → still a candidate; the write below sets the order state itself.
        if not prepared and not all((f.get("state") or "").upper()=="COMPLETED" for f in fus): continue
        upd=_parse_dt(o.get("updated_at")) or _parse_dt(o.get("created_at"))
        # SCHEDULED pre-orders (catering booked ahead): the kitchen may mark them done well before the
        # customer's pickup time — don't close those until the pickup time itself has passed + delay.
        for f in fus:
            pd=f.get("pickup_details") or {}; dd=f.get("delivery_details") or {}
            if (pd.get("schedule_type") or dd.get("schedule_type"))=="SCHEDULED":
                due=_parse_dt(pd.get("pickup_at") or dd.get("deliver_at"))
                if due and upd and due>upd: upd=due
        if not upd or (now-upd).total_seconds()<cfg["minutes"]*60: continue
        out.append((o,prepared))
    return out
def _autoc_complete(sqcfg,o,uids):
    """One Square write: set the PREPARED fulfillments of this order to COMPLETED (picked up) AND the order
    state to COMPLETED — Square does NOT close the order from the fulfillment alone (verified 16 Sep: 574
    orders ended up fulfillment=COMPLETED / order=OPEN until the state was set explicitly)."""
    token=(sqcfg.get("access_token") or "").strip()
    def _put(order):
        body={"idempotency_key":_secrets.token_hex(16),"order":order}
        req=urllib.request.Request(SQUARE_BASE+"/v2/orders/"+o["id"],data=json.dumps(body).encode(),method="PUT",
            headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=15,context=SSL_CTX) as r: return json.loads(r.read().decode()).get("order") or {}
    ver=o.get("version"); loc=o.get("location_id")
    if uids:   # step 1: fulfillments → COMPLETED (picked up); Square bumps the version
        got=_put({"location_id":loc,"version":ver,"fulfillments":[{"uid":u,"state":"COMPLETED"} for u in uids]})
        ver=got.get("version",ver)
    got=_put({"location_id":loc,"version":ver,"state":"COMPLETED"})   # step 2: close the order itself
    return got.get("state")
def _autoc_tick(sqcfg,force=False,dry=False,orders=None):
    """Called from the poll loop. Throttled to cfg['every'] seconds; returns a small result dict."""
    cfg=_autoc_cfg()
    if not force and (not cfg.get("enabled") or time.time()-_AUTOC["last"]<cfg["every"]): return None
    _AUTOC["last"]=time.time()
    src=orders if orders is not None else _KDS_RAW.get("orders") or []
    cands=_autoc_candidates(src,cfg)
    res={"eligible":len(cands),"completed":0,"failed":0,"dry":dry,"ids":[]}
    if dry: res["ids"]=[o["id"] for o,_ in cands[:cfg["per_tick"]]]; return res
    log=list(db.get("sq_autocomplete_log") or [])
    for o,uids in cands[:cfg["per_tick"]]:
        try:
            st=_autoc_complete(sqcfg,o,uids); res["completed"]+=1; res["ids"].append(o["id"])
            log.append({"t":datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),"id":o["id"],"src":(o.get("source") or {}).get("name"),
                        "total":round(int((o.get("total_money") or {}).get("amount") or 0)/100,2),"state":st})
        except Exception as e:
            res["failed"]+=1; _AUTOC["err"]=str(e)[:200]
            log.append({"t":datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),"id":o.get("id"),"error":str(e)[:160]})
    if res["completed"] or res["failed"]:
        _AUTOC["done"]+=res["completed"]
        with data_lock: db["sq_autocomplete_log"]=log[-300:]; save_data(db)
        print(f"autocomplete: {res['completed']} orders marked picked up, {res['failed']} failed, {len(cands)} eligible")
    return res

_CANCEL_CHK={"t":0}
def square_poll_loop():
    while True:
        cfg=db.get("square_config",{}) or {}
        try:                                                  # MIDNIGHT ROLLOVER: archive yesterday's sales board + reset to 0, even with no sales
            _td=datetime.now().astimezone().date().isoformat()
            _prev=((db.get("sales_stats") or {}).get("today") or {}).get("date")
            if _prev and _prev!=_td:
                _sales_stat_roll(_td); save_data(db)
                SOS_LIVE.update({"day":_td,"open":{},"times":[],"done":set()})   # reset speed-of-service for the new day too
        except Exception: pass
        if cfg.get("access_token"):
            square_status["configured"]=True
            try:
                n=query_square_recent(cfg,30)
                thr=int(cfg.get("busy_threshold",3) or 3)
                square_status.update({"sales_last_30min":n,"busy":n>=thr,"error":""})
            except Exception as e:
                square_status["error"]=str(e)
            try:
                if cfg.get("location_id"):
                    global _first_sweep
                    rot_state();fry_state()  # ensure daily resets
                    now=datetime.now(timezone.utc);today=now.astimezone().date()
                    mid=now.astimezone().replace(hour=0,minute=0,second=0,microsecond=0)
                    comp_min=(int((now.astimezone()-mid).total_seconds()/60)+5) if not _first_sweep else 45  # first run = all of today
                    open_orders=query_square_sales(cfg,minutes=43200,states=("OPEN",))   # 30 days: a pre-order can be placed weeks ahead (Danielle, placed 7 Nov for 22 Nov)
                    # A paid online order placed last evening for pickup today is already COMPLETED in Square, so it is not in
                    # the OPEN list and is long outside the 45-min window by pickup time. Each one is held in _PRE_PENDING
                    # until it is due; the first sweep after a restart reaches 8 h back past midnight to find them again.
                    orders=open_orders+query_square_sales(cfg,minutes=(comp_min if _first_sweep else comp_min+480),states=("COMPLETED",))
                    _have={t[0] for t in orders}
                    for t in orders:
                        if t[3] and t[4] and t[4]>now: _PRE_PENDING[t[0]]=t
                    for _po,_pt in list(_PRE_PENDING.items()):
                        if _pt[4]<now-timedelta(hours=3): _PRE_PENDING.pop(_po,None)
                        elif _po not in _have: orders.append(_pt)
                    _first_sweep=True
                    # count TODAY's sales when due (scheduled → at due-15min; else at order time). skip future + pre-today (stale).
                    # Marcel 10 Dec: a pre-order comes off today's chicken stock when it shows on the KDS, 15 MIN before
                    # pickup (13 Nov had made it 1 hour; that looked wrong on the count). db['sched_stock_lead_min'] changes it.
                    try: _slead=int(db.get("sched_stock_lead_min",15) or 15)
                    except Exception: _slead=15
                    def _due(s,d,c,lead=15):
                        eff=d if (s and d) else c
                        if eff is None: return False   # no determinable time → don't count/alarm (was True: let undated stale orders slip through)
                        return now>=eff-timedelta(minutes=(lead if (s and d) else 15)) and eff.astimezone().date()==today
                    rb=fb=0.0;rids=[];fids=[];_pass=set();_stat_dirty=False
                    _man=dict(db.get("cater_manual") or {})   # POS orders staff marked as catering (pickup date + time)
                    with rot_lock: _rseen=set(ROT_LIVE["seen"])      # snapshot under the lock → no double-count race vs rot_deduct mutating 'seen'
                    with fry_lock: _fseen=set(FRY_LIVE["seen"])
                    for (oid,b,p,s,d,c,items,src,name,fulfilled,total,allitems) in orders:
                        if oid in _pass: continue                    # the SAME order can be in BOTH the OPEN and COMPLETED lists this poll → count it once
                        if not _due(s,d,c,_slead): continue
                        _pass.add(oid)
                        if _sales_stat_add(oid,(d if (s and d) else c),total,allitems,b,p): _stat_dirty=True   # sales $ / items / hourly (self-dedups per day)
                        _sos_track(oid,c,fulfilled,src)              # speed-of-service: order→ready timing
                        db_=b if (b>0 and oid not in _rseen and oid not in _man) else 0   # in-store catering: see below
                        dp_=p if (p>0 and oid not in _fseen) else 0
                        if db_: rb+=db_;rids.append(oid)
                        if dp_: fb+=dp_;fids.append(oid)
                        if db_ or dp_: sales_feed_add(oid,db_,dp_,s,items,src,(d if (s and d) else c))
                    if rids: rot_deduct(rb,rids)
                    if fids: fry_deduct(fb,fids)
                    # IN-STORE CATERING (Marcel 10 Dec): rung up today for a later pickup, its chickens came off at the till.
                    # Once it is marked as catering they go straight back on, and come off again on the pickup day at
                    # the same lead as any pre-order. (9 Dec: two such orders took 10 birds off the day's count.)
                    try:
                        _byid={t[0]:t for t in orders}
                        for _oid,_m in _man.items():
                            _du=_parse_dt(_m.get("due"))
                            if not _du: continue
                            _t=_byid.get(_oid)
                            if not _t and _oid not in (CATER_MANUAL_LIVE.get("birds") or {}): continue   # birds not known yet (next minute)
                            _b=float(_t[1] if _t else CATER_MANUAL_LIVE["birds"][_oid] or 0)
                            _cr=(_t[5] if _t else None) or _parse_dt(_m.get("created"))
                            if now>=_du-timedelta(minutes=_slead):
                                if _du.astimezone().date()==today and _b>0 and _oid not in _rseen:
                                    rot_deduct(_b,[_oid]); sales_feed_add(_oid,_b,0,True,["catering: %s"%(_m.get("name") or "")],_m.get("src") or "Point of Sale",_du)
                            elif _oid in _rseen:
                                _same=bool(_cr and _cr.astimezone().date()==today)   # only today's count can be put right
                                rot_return(_b,[_oid],unsee_only=not (_same and _b>0))
                                if _same and _b>0:
                                    _log_stock("cater_back",_b,rot_state()["available"],note="catering %s: back on"%_du.astimezone().strftime("%a %d %b"))
                        for _oid,_e in dict(db.get("cater_edits") or {}).items():   # moved to a later time after its chickens came off
                            _t=_byid.get(_oid); _at=_parse_dt(_e.get("at"))
                            if not _t or _oid in _man or not _e.get("due") or _oid not in _rseen or not (_t[3] and _t[4]): continue
                            if now<_t[4]-timedelta(minutes=_slead):
                                _same=bool(_at and _at.astimezone().date()==today and _e.get("off")==today.isoformat())
                                rot_return(_t[1],[_oid],unsee_only=not (_same and _t[1]>0))
                                if _same and _t[1]>0: _log_stock("cater_back",_t[1],rot_state()["available"],note="pickup moved to %s: back on"%_t[4].astimezone().strftime("%a %d %b %H:%M"))
                    except Exception as e: print("cater stock:",str(e)[:160])
                    # CANCELLED today after it was counted → its chickens go back on (checked once a minute).
                    try:
                        if time.time()-_CANCEL_CHK["t"]>=60:
                            _CANCEL_CHK["t"]=time.time()
                            with rot_lock: _rs2=set(ROT_LIVE["seen"])
                            for _t in query_square_sales(cfg,minutes=int((now.astimezone()-mid).total_seconds()/60)+5,states=("CANCELED",)):
                                if _t[0] in _rs2 and _t[1]>0 and _t[5] and _t[5].astimezone().date()==today:
                                    rot_return(_t[1],[_t[0]]); _log_stock("cancel_back",_t[1],rot_state()["available"],note="order cancelled: back on")
                    except Exception as e: print("cancel stock:",str(e)[:160])
                    if _stat_dirty: save_data(db)   # persist the sales board (once per poll, after counting)
                    _orders_refresh(cfg)             # rebuild the on-dash orders board + catering/large popup alerts
                    try: _autoc_tick(cfg)            # mark long-PREPARED online/kiosk orders as picked up (closes them)
                    except Exception as e: print(f"autocomplete:{e}")
            except Exception as e: print(f"sales-poll:{e}")
        else:
            square_status["configured"]=False
        # 13 Dec 2026: Square webhook (sq-webhook/relay.py -> /api/sq_poke) wakes this loop at once; with no poke it is the same 3 s poll as before.
        if _SQ_POKE.wait(3):   # how fast a KDS-bump shows on the orders board; 3s is snappy without risking Square rate limits
            time.sleep(0.4); _SQ_POKE.clear()   # short pause: lets a burst of events for one order land as one fetch

app=Flask(__name__)
# ---- speed (3 Dec): gzip page + JSON for the tablets, and keep the constant polling out of the log ----
import gzip as _gzip, logging as _logging
@app.after_request
def _gzip_resp(resp):
    try:
        if (resp.status_code!=200 or resp.direct_passthrough or resp.is_streamed or resp.headers.get("Content-Encoding")
            or "gzip" not in (request.headers.get("Accept-Encoding") or "").lower()): return resp
        mt=resp.mimetype or ""
        if not (mt in ("application/json","text/html","application/javascript","text/css","text/plain") ): return resp
        data=resp.get_data()
        if len(data)<1500: return resp
        resp.set_data(_gzip.compress(data,5))
        resp.headers["Content-Encoding"]="gzip"; resp.headers["Content-Length"]=str(len(resp.get_data()))
        resp.headers.add("Vary","Accept-Encoding")
    except Exception: pass
    return resp
_QUIET_PATHS=("/temps","/api/orders","/api/order_status","/api/product_jobs","/api/data","/api/display_status",
              "/api/products_offline","/api/version","/api/dev_seen","/api/ck_status",
              "/api/gemini_health","/api/selfupdate_status","/api/howto","/api/cam/","/static/","/api/pos_img","/api/order_log","/api/order_cart")
class _QuietPoll(_logging.Filter):
    def filter(self,rec):
        try:
            m=rec.getMessage()
            if '" 200 ' not in m and '" 304 ' not in m: return True   # errors always logged
            q=m.find('"'); line=m[q+1:].split(" ")
            return not (len(line)>1 and line[1].split("?")[0].startswith(_QUIET_PATHS))
        except Exception: return True
_logging.getLogger("werkzeug").addFilter(_QuietPoll())
# ── Weekly Books owner login (separate from staff PINs; gates the money page on every network) ──
import hashlib, secrets as _secrets
if not db.get("_secret_key"):
    with data_lock: db["_secret_key"]=_secrets.token_hex(32); save_data(db)
app.secret_key=db["_secret_key"]
app.permanent_session_lifetime=timedelta(days=30)
def _hash_pw(pw): return hashlib.sha256((db["_secret_key"]+pw).encode()).hexdigest()
def _books_pw_set(): return bool((db.get("books_auth") or {}).get("hash"))
def _books_ok(): return bool(session.get("books_ok"))

@app.route("/manifest.json")
def manifest():
    return Response(json.dumps({"name":"Bruno's Chicken Shop","short_name":"Bruno's","start_url":"/?style=v2","display":"fullscreen","background_color":"#0a0c10","theme_color":"#0a0c10","orientation":"landscape","icons":[{"src":"/icon.png","sizes":"512x512","type":"image/png","purpose":"any maskable"}]}),mimetype="application/manifest+json")

@app.route("/icon.png")
def app_icon():
    p=os.path.join(os.path.dirname(os.path.abspath(__file__)),"icon.png")
    if os.path.exists(p): return send_file(p,mimetype="image/png")
    return Response(status=404)

_SW_JS = r"""
const SHELL='dash-shell-v2';
self.addEventListener('install',e=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil((async()=>{
  const ks=await caches.keys();
  await Promise.all(ks.filter(k=>k!==SHELL).map(k=>caches.delete(k)));   // keep the shell, clear the rest
  await self.clients.claim();
  const cs=await self.clients.matchAll();
  cs.forEach(c=>c.navigate&&c.navigate(c.url));                          // apply a new build immediately
})()));
// Page loads are NETWORK-FIRST (so the screen is never stale) but fall back to the last good copy when
// the server is down. Previously a navigation was network-ONLY: restarting the backend left every
// kiosk on a blank white page with nothing to retry it.
const RETRY=`<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<style>html,body{height:100%;margin:0;background:#0b0d12;color:#e6e9ef;
font:600 16px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;display:flex;align-items:center;
justify-content:center}div{text-align:center}i{display:block;width:34px;height:34px;margin:0 auto 14px;
border:3px solid #2a3040;border-top-color:#fb9b24;border-radius:50%;animation:s 1s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}small{display:block;color:#8b93a3;font-weight:500;margin-top:6px}
</style><div><i></i>Reconnecting to the kitchen server…<small>This screen will come back on its own.</small></div>
<script>setTimeout(()=>location.reload(),2000)</script>`;
self.addEventListener('fetch',e=>{
  const req=e.request;
  if(req.mode==='navigate'){
    e.respondWith((async()=>{
      try{
        const fresh=await fetch(req);
        if(fresh&&fresh.ok){try{const c=await caches.open(SHELL);await c.put('shell',fresh.clone());}catch(_){}}
        return fresh;
      }catch(_){
        try{
          const c=await caches.open(SHELL);
          const cached=await c.match('shell');
          if(cached)return cached;            // last good screen; its own polling resumes when the server is back
        }catch(__){}
        return new Response(RETRY,{headers:{'Content-Type':'text/html'}});   // auto-retries every 2s
      }
    })());
    return;
  }
  e.respondWith(fetch(req).catch(()=>caches.match(req)));
});
"""
@app.route("/sw.js")
def sw():
    return Response(_SW_JS,mimetype="application/javascript",
                    headers={"Cache-Control":"no-store, must-revalidate"})   # a fixed SW must actually reach the kiosks

@app.route("/")
def index():
    ui=os.path.join(os.path.dirname(os.path.abspath(__file__)),"dashboard_ui.html")
    with open(ui,encoding="utf-8") as f: html=f.read()
    return Response(html,mimetype="text/html",headers={"Cache-Control":"no-store, must-revalidate"})  # always serve the freshest screen (no stale cached copy on tablets)

# ===== CUSTOMER ORDER STATUS DISPLAY (/status) ==============================================
# A customer-facing board fed from the SAME Square order data the KDS/Orders board already polls
# (_KDS_RAW, refreshed every cycle by _orders_refresh → _kds_fetch). Read-only: it never writes to
# Square. IN PROGRESS = not yet ready; READY = staff bumped it (fulfillment PREPARED) — except paid
# in-store "Point of Sale" tickets, which Square auto-completes on ring-up with NO KDS-bump signal in
# the API (documented in _orders_refresh), so those flip to READY on a prep-time estimate instead.
def _status_cfg():
    def _i(k,d):
        try: return int(db.get(k) or d)
        except (TypeError,ValueError): return d
    return {"prep_min":_i("order_status_prep_min",8),      # in-store ticket: minutes till shown READY (estimate)
            "ready_min":_i("order_status_ready_min",10),   # how long a READY card stays on screen
            "est_sources":[s.strip().lower() for s in (db.get("order_status_est_sources") or ["Point of Sale"]) if str(s).strip()],
            # in-store orders have no automatic ready signal from Square; until the KDS screen-reader is
            # wired, keep them OFF the board (show_instore=False) so only the auto-flowing sources appear.
            "show_instore":bool(db.get("order_status_show_instore",False)),
            "hide":{s.strip().lower() for s in (db.get("orders_hide_sources") or ["Payment Links"]) if str(s).strip()}}
def _status_name(o):
    raw=(o.get("ticket_name") or "").strip()
    if not raw:
        for fu in o.get("fulfillments") or []:
            rec=(fu.get("pickup_details") or {}).get("recipient") or (fu.get("delivery_details") or {}).get("recipient") or {}
            if rec.get("display_name"): raw=(rec.get("display_name") or "").strip(); break
    if not raw: raw=(o.get("reference_id") or "").strip()
    if not raw: return "Order"
    if re.fullmatch(r'#?\d+',raw): return "Order #"+raw.lstrip('#')   # a bare ticket number
    parts=[p for p in raw.split() if p]
    if len(parts)>=2 and parts[0][:1].isalpha():                       # First name + surname initial (privacy)
        return parts[0]+" "+parts[-1][:1].upper()
    return raw
def _status_number(o):
    # only a short, customer-meaningful reference. Numbered POS tickets carry their number in the name
    # ("Order #80"); delivery orders (Uber/DoorDash) use a long UUID as reference_id — useless to a
    # customer and it wraps the card, so suppress it and let the name identify the order.
    src=((o.get("source") or {}).get("name") or "").strip().lower()
    if src=="square online": return ""   # Marcel: online shows the name only, no number
    ref=(o.get("reference_id") or "").strip().lstrip('#')
    if not ref or '-' in ref or len(ref)>12: return ""
    return "#"+ref
def _order_status_payload():
    cfg=_status_cfg(); nows=time.time()
    inprog=[]; ready=[]
    for o in (_KDS_RAW.get("orders") or []):
        oid=o.get("id")
        if not oid or not o.get("fulfillments"): continue
        src=((o.get("source") or {}).get("name") or "").strip()
        if src.lower() in cfg["hide"]: continue
        created=_parse_dt(o.get("created_at"))
        if not created: continue
        # SCHEDULED pre-orders only appear once they're near their pickup time — a same-day later order
        # (or tomorrow's) shouldn't clutter the board hours early. Show only within `sched_lead_min`
        # (default 30) minutes before the scheduled pickup/deliver time.
        _due=None
        for _fu in (o.get("fulfillments") or []):
            _pd=_fu.get("pickup_details") or {}; _dd=_fu.get("delivery_details") or {}
            if (_pd.get("schedule_type") or _dd.get("schedule_type"))=="SCHEDULED":
                _d=_parse_dt(_pd.get("pickup_at") or _dd.get("deliver_at"))
                if _d and (_due is None or _d<_due): _due=_d
        if _due:
            try: _lead=int(db.get("order_status_sched_lead_min",30) or 30)
            except Exception: _lead=30
            if time.time() < (_due.timestamp()-_lead*60): continue   # still too early → hide for now
        ff=[(fu.get("state") or "").upper() for fu in (o.get("fulfillments") or [])]
        if ff and all(s in ("CANCELED","CANCELLED","FAILED") for s in ff): continue   # cancelled: never show
        fulfilled=bool(ff) and all(s in ("PREPARED","COMPLETED","CANCELED","CANCELLED","FAILED") for s in ff)
        if src.lower() in cfg["est_sources"]:            # in-store POS: no automatic ready signal
            if not cfg["show_instore"]: continue          # hidden until the KDS screen-reader is live
            is_ready=(nows-created.timestamp())>=cfg["prep_min"]*60
            ready_at=created.timestamp()+cfg["prep_min"]*60
        else:                                             # online/kiosk/delivery: real bump = PREPARED
            is_ready=fulfilled
            # stateless ready-time = when Square last changed the order (≈ the bump), so a card only shows
            # in READY for the display window after it was actually bumped — not flooded in on a restart.
            ready_at=((_parse_dt(o.get("updated_at")) or created).timestamp()) if is_ready else None
        row={"id":oid,"name":_status_name(o),"number":_status_number(o),
             "source":src,"created":int(created.timestamp()*1000)}
        if is_ready:
            if ready_at and (nows-ready_at)<cfg["ready_min"]*60:
                row["_r"]=ready_at; ready.append(row)
        else:
            inprog.append(row)
    ki,kr=_kds_instore_orders()                            # in-store orders read from the KDS screen
    # The screen reader sometimes takes an ONLINE ticket for an in-store one ('Ollie Pontifex' read off the KDS next to
    # Square Online's 'Ollie P', 13 Nov). Any name that matches a recent non-POS Square order belongs to that order.
    def _pkey(nm):
        ps=[x for x in re.split(r'\s+',(nm or '').strip()) if x]
        return (_norm_name(ps[0])+'|'+ps[-1][:1].lower()) if len(ps)>=2 else _norm_name(nm)
    _online=set()
    for o in (_KDS_RAW.get('orders') or []):
        _s=((o.get('source') or {}).get('name') or '').lower()
        if _s in cfg['est_sources'] or 'point of sale' in _s: continue
        _online.add(_pkey(_status_name(o)))
    def _short(r):                                         # same privacy rule as Square names: first + initial
        ps=[x for x in (r.get('name') or '').split() if x]
        if len(ps)>=2 and ps[0][:1].isalpha() and not (r.get('name') or '').lower().startswith('order'): r['name']=ps[0]+' '+ps[-1][:1].upper()
        return r
    ki=[_short(r) for r in ki if _pkey(r.get('name'))not in _online]
    kr=[_short(r) for r in kr if _pkey(r.get('name')) not in _online]
    inprog+=ki; ready+=kr
    inprog.sort(key=lambda r:r["created"])                 # longest-waiting at the top
    ready.sort(key=lambda r:r.get("_r",0),reverse=True)    # most recently ready first
    # --- reconcile the two feeds (Square orders + KDS screen reader) ---------------------------
    # The SAME order can arrive from BOTH feeds (e.g. a POS ticket the Square estimate calls "ready"
    # while the KDS screen still shows it OPEN), and a re-opened/brought-back ticket can sit in the
    # bumped=READY set while it is open again. Collapse duplicates by a customer-facing key and let
    # OPEN win: anything currently IN PROGRESS is removed from READY, so a not-yet-done order can
    # never show as ready (the issue staff reported 2026-09-21).
    def _skey(r):
        num=str(r.get("number") or "").strip().lstrip('#')
        if not num:
            nm=(r.get("name") or "").strip()
            m=re.search(r'(\d+)',nm)
            if m and nm.lower().startswith("order"): num=m.group(1)
        if num: return "#"+num
        return _norm_name(r.get("name") or "")+"|"+((r.get("source") or "").strip().lower())
    def _dedup(rows):
        seen=set(); out=[]
        for r in rows:
            k=_skey(r)
            if k in seen: continue
            seen.add(k); out.append(r)
        return out
    inprog=_dedup(inprog); ready=_dedup(ready)
    prog_keys={_skey(r) for r in inprog}
    ready=[r for r in ready if _skey(r) not in prog_keys]  # OPEN wins over a stale READY twin
    for r in ready: r.pop("_r",None)
    return {"in_progress":inprog,"ready":ready,"ts":int(nows),"board_age_s":int(nows-(_KDS_RAW.get("ts") or 0))}
@app.route("/api/order_status")
def api_order_status():
    return jsonify(_order_status_payload())
# ===== KDS SCREEN READER ====================================================================
# Reads the Square Expo KDS by grabbing the tablet's Screen Stream (MJPEG) and asking Gemini which
# order tickets are in the OPEN list. When a ticket that was open disappears (staff bumped it), that
# order is READY — this is the ONLY signal that captures in-store bumps, which Square's API hides.
KDS_SCREEN={"open":{}, "bumped":{}, "at":0.0, "raw":"", "err":"", "tickets":[]}   # open: key->{first,last,name,source}; bumped: key->ts
# 10 Dec 2026: the bumped list lived in memory only, so a dash restart (self-update) put every already-bumped
# till order back on PREPARING for up to 45 min. Keep it in a small file next to the script and reload it on start.
_KDS_BUMPED_FILE=os.path.join(BASE_DIR,"kds_bumped.json")
def _kds_bumped_save():
    try:
        tmp=_KDS_BUMPED_FILE+".tmp"
        with open(tmp,"w",encoding="utf-8") as f: json.dump(KDS_SCREEN.get("bumped") or {},f)
        os.replace(tmp,_KDS_BUMPED_FILE)
    except Exception as e: print("kds_bumped_save:",str(e)[:100])
def _kds_bumped_load():
    try:
        with open(_KDS_BUMPED_FILE,encoding="utf-8") as f: d=json.load(f)
        now=time.time()
        KDS_SCREEN["bumped"]={k:v for k,v in d.items() if isinstance(v,dict) and now-float(v.get("ts",0))<3600}
    except Exception: pass
_kds_bumped_load()
def _kds_cfg():
    c=dict(db.get("kds_reader",{}) or {})
    c.setdefault("enabled",False); c.setdefault("url","http://192.168.0.167:8080")
    c.setdefault("interval",2); c.setdefault("confirm",2)
    return c
_FFMPEG_BIN=None
def _ffmpeg_bin():
    # Resolve the ffmpeg executable robustly. Relying on the bare name "ffmpeg" broke after a reboot
    # (server started without ffmpeg on PATH → WinError 2). Check an explicit db override, then PATH,
    # then the usual Windows install spots; only cache a real hit so a later fix is still picked up.
    global _FFMPEG_BIN
    if _FFMPEG_BIN: return _FFMPEG_BIN
    import shutil,glob
    cands=[]
    try:
        p=(db.get("ffmpeg_path") or "").strip()
        if p: cands.append(p)
    except Exception: pass
    w=shutil.which("ffmpeg")
    if w: cands.append(w)
    la=os.environ.get("LOCALAPPDATA","")
    cands+=[r"C:\ffmpeg\bin\ffmpeg.exe",r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
            r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",os.path.join(BASE_DIR,"ffmpeg.exe")]
    if la:
        cands.append(os.path.join(la,"Microsoft","WinGet","Links","ffmpeg.exe"))
        try: cands+=glob.glob(os.path.join(la,"Microsoft","WinGet","Packages","Gyan.FFmpeg*","ffmpeg-*","bin","ffmpeg.exe"))
        except Exception: pass
    # The boot task can run us with no one signed in (SYSTEM), so LOCALAPPDATA isn't the user's and a per-user winget
    # install is invisible. Look in every profile too.
    try:
        cands+=glob.glob(r"C:\Users\*\AppData\Local\ffmpeg\ffmpeg.exe")+glob.glob(r"C:\Users\*\AppData\Local\ffmpeg\bin\ffmpeg.exe")
        for root in glob.glob(r"C:\Users\*\AppData\Local\Microsoft\WinGet"):
            cands.append(os.path.join(root,"Links","ffmpeg.exe"))
            cands+=glob.glob(os.path.join(root,"Packages","Gyan.FFmpeg*","ffmpeg-*","bin","ffmpeg.exe"))
            cands+=glob.glob(os.path.join(root,"Packages","BtbN.FFmpeg*","ffmpeg-*","bin","ffmpeg.exe"))
        cands+=glob.glob(r"C:\Users\*\Downloads\ffmpeg*\bin\ffmpeg.exe")+glob.glob(r"C:\ffmpeg*\bin\ffmpeg.exe")
    except Exception: pass
    for c in cands:
        try:
            if c and os.path.exists(c): _FFMPEG_BIN=c; return c
        except Exception: pass
    return "ffmpeg"   # last resort: hope it's on PATH (don't cache, so a later fix is retried)
def _mjpeg_grab(url,timeout=8):
    # Pull ONE JPEG straight from an MJPEG (multipart) HTTP stream in pure Python — NO ffmpeg needed,
    # so the KDS reader works even if ffmpeg isn't installed/on PATH. Scans bytes for a full JPEG.
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"brunos-kds"})
        with urllib.request.urlopen(req,timeout=timeout) as r:
            buf=b""; deadline=time.time()+timeout
            while time.time()<deadline:
                chunk=r.read(8192)
                if not chunk: break
                buf+=chunk
                s=buf.find(b"\xff\xd8")
                if s>=0:
                    e=buf.find(b"\xff\xd9",s+2)
                    if e>=0: return buf[s:e+2],None
                if len(buf)>6000000: break
        return None,"no jpeg in stream"
    except Exception as ex:
        return None,str(ex)[:160]
def _kds_frame(cfg):
    url=(cfg.get("url") or "").rstrip("/")
    if not url: return None,"no url"
    # 1) native grab first (no ffmpeg). Newer Screen Stream (Nov 2026 update) serves /jpeg (one picture)
    #    and /mjpeg; older versions served /stream.mjpeg (now 404) - try the new ones first.
    last=""
    try:
        req=urllib.request.Request(url+"/jpeg?requestSequence=%d"%int(time.time()),headers={"User-Agent":"brunos-kds"})
        with urllib.request.urlopen(req,timeout=6) as r:
            if "multipart" not in (r.headers.get("Content-Type") or ""):
                b=r.read(6000000)
                if b[:2]==b"\xff\xd8": return b,None
    except Exception as ex: last=str(ex)[:160]
    for path in ("/mjpeg","/stream.mjpeg"):
        jpeg,err=_mjpeg_grab(url+path)
        if jpeg and jpeg[:2]==b"\xff\xd8": return jpeg,None
        last=err or last
    # 2) fall back to ffmpeg if present (also handles a plain "/" snapshot)
    import subprocess
    for u in (url+"/mjpeg", url+"/stream.mjpeg"):
        try:
            p=subprocess.run([_ffmpeg_bin(),"-nostdin","-i",u,"-frames:v","1","-q:v","4","-f","image2","-"],
                             capture_output=True,timeout=15)
            if p.returncode==0 and p.stdout[:2]==b"\xff\xd8": return p.stdout,None
            last=(p.stderr or b"")[-160:].decode("latin1","ignore")
        except Exception as e: last=str(e)[:160]
    return None,("no frame: "+last)
_KDS_PROMPT=("This is a kitchen 'Expo' order-display screen showing order tickets. FIRST decide which tab is "
  "on screen. If the tickets have a 'Recall ticket' button, or the 'Completed' tab at the top is the "
  "highlighted/selected one, then these are ALREADY-DONE orders (the Completed view) — in that case output "
  "the single token COMPLETED_VIEW and nothing else. Otherwise it is the OPEN list (open tickets have a bump "
  "control, NOT a 'Recall ticket' button). Look ONLY at the tickets "
  "in the OPEN list (ignore the 'Completed' tab, the top status bar, and the page arrows). For EACH open "
  "ticket output ONE line, exactly 'NAME | CHANNEL', where:\n"
  "- NAME = the big bold customer name OR order number at the very top-left of the ticket (e.g. '149' or "
  "'Nick M.').\n"
  "- CHANNEL = the ordering channel, which is the SMALL grey text on the ticket, and must be one of: "
  "Point of Sale, Kiosk, Online, Uber Eats, DoorDash. Do NOT output the order type (Takeaway, Delivery, "
  "Dine In) — that is different from the channel. If a ticket says 'Point of Sale' use exactly that. If that "
  "small text is instead a STAFF MEMBER'S NAME (a person's name, e.g. 'James Dryden'), the order was rung up "
  "in-store at the register, so output 'Point of Sale' for it.\n"
  "If there are NO open tickets, output the single word NONE.")
# KDS screen words that are UI/status labels, never a real ticket name — the reader sometimes catches a
# transient one (e.g. "Completing" mid-bump) and it would otherwise land on the customer board as a fake
# order. Compared after stripping to lowercase letters/digits.
_KDS_JUNK={"completing","completed","complete","recall","recallticket","allday","alldayview","done",
           "open","closed","void","voided","paid","refund","refunded","cancel","cancelled","canceled",
           "bump","bumped","new","newticket","ready","preparing","inprogress","pass","expo","kds",
           "total","items","item","ticket","tickets","order","orders","view","tab","all","none"}
def _kds_ticket_junk(nm):
    n=re.sub(r'[^a-z0-9]','',(nm or '').lower())
    return (not n) or n in _KDS_JUNK
def _kds_read_tickets(jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None,"no key/frame"
    img=_downscale_jpeg(jpeg,1100)
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":400}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    body={"contents":[{"parts":[{"text":_KDS_PROMPT},
          {"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(img).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt="".join(pp.get("text","") for pp in parts if isinstance(pp,dict)).strip()
        if "COMPLETED_VIEW" in txt.upper(): return "COMPLETED_VIEW",txt   # staff peeking at the Completed tab
        if txt.strip().upper()=="NONE": return [],txt
        out=[]
        for line in txt.splitlines():
            line=line.strip().lstrip("-*• ").strip()
            if not line or "|" not in line: continue
            nm,_,sc=line.partition("|")
            nm=nm.strip(); sc=sc.strip()
            if nm and not _kds_ticket_junk(nm): out.append({"name":nm,"source":sc})   # drop UI/status words like "Completing"
        return out,txt
    except Exception as e:
        return None,("error: "+str(e)[:120])
def _kds_key(name):
    return re.sub(r'[^a-z0-9]','',(name or "").lower())[:24]
def _kds_check_once(save=False,force=False):
    cfg=_kds_cfg(); jpeg,err=_kds_frame(cfg)
    if err or not jpeg:
        KDS_SCREEN["err"]=err or "no frame"; return {"err":KDS_SCREEN["err"]}
    now=time.time()
    # MOTION GATE: only spend a Gemini call when the KDS screen actually changed (an order was added or
    # bumped). Between changes the frame is static, so we skip — keeps the AI cost tiny for an all-day loop.
    sig=_frame_sig(jpeg); prev_sig=KDS_SCREEN.get("sig"); KDS_SCREEN["sig"]=sig
    moved=True
    if prev_sig is not None and sig is not None and len(prev_sig)==len(sig):
        moved=(sum(abs(a-b) for a,b in zip(prev_sig,sig))/float(len(sig)))>=6.0
    if not force and not moved and KDS_SCREEN.get("at"):
        KDS_SCREEN["at"]=now
        return {"open":[{"name":e["name"],"source":e.get("source","")} for e in (KDS_SCREEN.get("open") or {}).values()],
                "bumped_keys":list(KDS_SCREEN.get("bumped",{}).keys()),"skipped":True}
    tickets,raw=_kds_read_tickets(jpeg)
    KDS_SCREEN["at"]=now; KDS_SCREEN["raw"]=raw; KDS_SCREEN["err"]=""
    if tickets=="COMPLETED_VIEW":
        # Staff are looking at the Completed tab. Do NOT touch the open set or compute bumps — those are
        # finished orders; treating them as open would re-post done orders, and treating their absence (when
        # staff flip back) as a bump would flood READY. Just leave the board exactly as it was.
        return {"open":[{"name":e["name"],"source":e.get("source","")} for e in (KDS_SCREEN.get("open") or {}).values()],
                "bumped_keys":list(KDS_SCREEN.get("bumped",{}).keys()),"completed_view":True}
    if tickets is None:
        KDS_SCREEN["err"]="unreadable"; return {"err":"unreadable","raw":raw}
    KDS_SCREEN["tickets"]=tickets
    curkeys={}
    for t in tickets:
        k=_kds_key(t["name"])
        if k: curkeys[k]=t
    prev=KDS_SCREEN.get("open") or {}
    # the screen changed and a ticket that was open is now gone → staff bumped it = READY
    for k,e in prev.items():
        if k in curkeys: continue
        KDS_SCREEN.setdefault("bumped",{})[k]={"ts":now,"name":e.get("name",""),
                                               "source":e.get("source",""),"first":e.get("first",now)}
    newopen={}
    for k,t in curkeys.items():
        e=prev.get(k) or {"first":now}
        e.update({"name":t["name"],"source":t.get("source",""),"last":now}); e.setdefault("first",now)
        newopen[k]=e
        # a ticket that is (still, or again) OPEN is NOT ready — drop any stale bumped
        # record so a re-opened / brought-back ticket can't show as READY and PREPARING at once
        KDS_SCREEN.get("bumped",{}).pop(k,None)
    KDS_SCREEN["open"]=newopen
    for k in list(KDS_SCREEN.get("bumped",{}).keys()):   # prune bumped entries older than 30 min
        if now-KDS_SCREEN["bumped"][k]["ts"]>1800: KDS_SCREEN["bumped"].pop(k,None)
    row={"open":[{"name":e["name"],"source":e.get("source","")} for e in newopen.values()],
         "bumped_keys":list(KDS_SCREEN.get("bumped",{}).keys()),"raw":raw}
    if save:
        try: row["frame"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,900)).decode()
        except Exception: pass
    return row
def _kds_instore_orders():
    # in-store (Point of Sale) orders for the customer board, sourced from the KDS screen: open POS
    # tickets = IN PROGRESS; a POS ticket that was bumped (left the Open list) = READY for the window.
    kcfg=_kds_cfg()
    if not kcfg.get("enabled"): return [],[]
    scfg=_status_cfg(); nows=time.time()
    def _isPOS(src,name=""):
        s=(src or "").lower()
        if re.fullmatch(r'#?\d+',(name or "").strip()): return True   # in-store tickets show a plain order number (27 Nov: AI gave the staff name as the source, so they were dropped)
        if any(w in s for w in ("online","kiosk","uber","door","deliveroo","menulog")): return False
        return bool(s)   # 'Point of Sale' or a staff member's name = register order
    def _disp(name):
        n=(name or "").strip()
        return ("Order #"+n.lstrip('#')) if re.fullmatch(r'#?\d+',n) else n
    inprog=[]; ready=[]
    for k,e in (KDS_SCREEN.get("open") or {}).items():
        if e.get("gone") or not _isPOS(e.get("source"),e.get("name")): continue
        inprog.append({"id":"kds-"+k,"name":_disp(e.get("name")),"number":"",
                       "source":"Point of Sale","created":int(e.get("first",nows)*1000)})
    for k,b in (KDS_SCREEN.get("bumped") or {}).items():
        if not _isPOS(b.get("source"),b.get("name")): continue
        if (nows-b.get("ts",0))<scfg["ready_min"]*60:
            ready.append({"id":"kds-"+k,"name":_disp(b.get("name")),"number":"",
                          "source":"Point of Sale","created":int(b.get("first",nows)*1000),"_r":b.get("ts",0)})
    return inprog,ready
def kds_loop():
    while True:
        cfg=_kds_cfg(); iv=max(1,int(cfg.get("interval",2) or 2))   # 1s floor: motion-gate keeps Gemini cheap, so a fast loop just spots changes sooner
        try:
            if cfg.get("mode")=="print":            # 9 Dec 2026: READY comes from the Pass KDS bump slip (print catcher), no screen grab
                _kds_print_tick(); time.sleep(iv); continue
            if not (cfg.get("enabled") and (_rotcam_cfg().get("gemini_key") or "").strip()):
                time.sleep(iv); continue
            _kds_check_once()
        except Exception as e:
            print("kds_loop:",str(e)[:120])
        time.sleep(iv)
KDS_PRINT_OPEN_MIN=45          # a till order nobody bumped drops off the open list after this long

def _kds_print_tick():
    """print mode: open = recent till orders not bumped yet (from Square's order list the dash already holds)."""
    now=time.time(); bumped=KDS_SCREEN.setdefault("bumped",{}); prev=KDS_SCREEN.get("open") or {}; newopen={}
    for o in (_KDS_RAW.get("orders") or []):
        if ((o.get("source") or {}).get("name") or "").strip().lower()!="point of sale": continue
        tn=(o.get("ticket_name") or "").strip()
        if not re.fullmatch(r'#?\d+',tn): continue
        cr=_parse_dt(o.get("created_at"))
        if not cr or now-cr.timestamp()>KDS_PRINT_OPEN_MIN*60: continue
        k=_kds_key(tn); b=bumped.get(k)
        if b and b.get("ts",0)>=cr.timestamp(): continue          # bumped after this order was rung = READY
        if b: bumped.pop(k,None)                                   # an older order with the same number
        e=prev.get(k) or {"first":cr.timestamp()}
        e.update({"name":tn.lstrip('#'),"source":"Point of Sale","last":now}); newopen[k]=e
    KDS_SCREEN["open"]=newopen; KDS_SCREEN["at"]=now; KDS_SCREEN["err"]=""
    for k in list(bumped.keys()):
        if now-bumped[k]["ts"]>3600: bumped.pop(k,None)        # was 30 min: shorter than the 45-min open window, so an early-bumped order came back as PREPARING

@app.route("/api/kds_bump",methods=["POST"])
def api_kds_bump():
    """Called by the print catcher when the Pass KDS prints a bumped ticket to the Lenovo fake printer."""
    if request.remote_addr not in ("127.0.0.1","::1"): return jsonify({"ok":False,"err":"local only"}),403
    d=request.get_json(silent=True) or {}; name=str(d.get("name") or "").strip(); k=_kds_key(name)
    if not k: return jsonify({"ok":False,"err":"no name"}),400
    now=time.time(); e=(KDS_SCREEN.get("open") or {}).pop(k,None) or {}
    KDS_SCREEN.setdefault("bumped",{})[k]={"ts":now,"name":name.lstrip('#'),"source":str(d.get("source") or e.get("source") or ""),
                                           "first":e.get("first",now)}
    KDS_SCREEN["at"]=now; KDS_SCREEN["err"]=""
    _kds_bumped_save()
    return jsonify({"ok":True,"key":k,"mode":_kds_cfg().get("mode","screen")})
@app.route("/api/kds_read")
def api_kds_read():
    # live read now (for testing/verifying accuracy) — force bypasses the motion gate
    row=_kds_check_once(save=(request.args.get("frame")=="1"),force=True)
    return jsonify({"ok":"err" not in row or not row.get("err"),"cfg":{k:_kds_cfg()[k] for k in ("enabled","url","interval","confirm")},**row})
@app.route("/api/kds_config",methods=["POST"])
def api_kds_config():
    d=request.get_json(silent=True) or {}; cur=dict(_kds_cfg())
    if "enabled" in d: cur["enabled"]=bool(d["enabled"])
    if "url" in d: cur["url"]=str(d["url"] or "").strip() or cur.get("url")
    if d.get("mode") in ("screen","print"): cur["mode"]=d["mode"]
    for k2 in ("interval","confirm"):
        if k2 in d:
            try: cur[k2]=int(d[k2])
            except Exception: pass
    with data_lock: db["kds_reader"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})
@app.route("/api/kds_probe.jpg")
def api_kds_probe():
    base=(request.args.get("url") or _kds_cfg().get("url") or "http://192.168.0.167:8080").rstrip("/")
    jpeg,err=_kds_frame({"url":base})
    if jpeg: return Response(jpeg,mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
    return Response("no frame from "+base+" :: "+str(err),status=502)
@app.route("/api/kds_status")
def api_kds_status():
    # CHEAP status for the Settings panel — reports config + the LAST-KNOWN reading (no Gemini call, no
    # frame grab), so opening Settings never spends credit. Use /api/kds_read to force a fresh read.
    cfg={k:_kds_cfg()[k] for k in ("enabled","url","interval","confirm")}
    now=time.time(); at=KDS_SCREEN.get("at") or 0
    return jsonify({"ok":True,"config":cfg,
        "open":[{"name":e.get("name",""),"source":e.get("source","")} for e in (KDS_SCREEN.get("open") or {}).values()],
        "bumped":[{"name":b.get("name",""),"source":b.get("source",""),"ago":int(now-b.get("ts",now))}
                  for b in (KDS_SCREEN.get("bumped") or {}).values()],
        "err":KDS_SCREEN.get("err",""), "age":(int(now-at) if at else None),
        "has_key":bool((_rotcam_cfg().get("gemini_key") or "").strip())})
@app.route("/status")
def order_status_page():
    p=os.path.join(BASE_DIR,"order_status.html")
    if not os.path.exists(p): return ("Order status page not deployed yet.",404)
    with open(p,encoding="utf-8") as f: html=f.read()
    return Response(html,mimetype="text/html",headers={"Cache-Control":"no-store, must-revalidate"})

@app.route("/api/netinfo")
def api_netinfo():
    ips=[]
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.connect(("8.8.8.8",80));ips.append(s.getsockname()[0]);s.close()
    except Exception: pass
    try:
        for ai in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET):
            a=ai[4][0]
            if a not in ips and not a.startswith("127."): ips.append(a)
    except Exception: pass
    return jsonify({"hostname":socket.gethostname(),"ips":ips,"port":8080})

@app.route("/api/version")
def api_version():
    # UI build id = mtime of the served HTML; changes whenever auto-deploy swaps in a new screen.
    try: v=int(os.stat(os.path.join(BASE_DIR,"dashboard_ui.html")).st_mtime)
    except Exception: v=0
    return jsonify({"ui":v})

def _books_gate_page(setup):
    title="Set a password for Weekly Books" if setup else "Weekly Books — locked"
    sub=("Choose an owner password. You'll need it to view the figures from now on." if setup
         else "Enter the owner password to view the figures.")
    btn="Set password &amp; open" if setup else "Unlock"
    setjs="true" if setup else "false"
    return ("<!doctype html><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Weekly Books</title>"
        "<style>body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;"
        "background:#0a0c10;color:#eef1f6;font-family:-apple-system,Segoe UI,Roboto,sans-serif}"
        ".c{width:320px;max-width:90vw;background:#14171e;border:1px solid rgba(255,255,255,.12);"
        "border-radius:16px;padding:26px;text-align:center}h1{font-size:18px;margin:0 0 6px}"
        "p{font-size:13px;color:#98a2b3;margin:0 0 16px}input{width:100%;box-sizing:border-box;"
        "padding:12px;border-radius:10px;border:1px solid rgba(255,255,255,.15);background:#1e222b;"
        "color:#fff;font-size:16px;margin-bottom:10px}button{width:100%;padding:12px;border:none;"
        "border-radius:10px;background:#b45309;color:#fff6e6;font-size:15px;font-weight:600;cursor:pointer}"
        ".e{color:#f87171;font-size:12px;min-height:16px;margin-top:8px}</style>"
        "<div class='c'><h1>"+title+"</h1><p>"+sub+"</p>"
        "<input id='pw' type='password' placeholder='Password' autofocus "
        "onkeydown=\"if(event.key==='Enter')go()\">"
        +("<input id='pw2' type='password' placeholder='Repeat password' onkeydown=\"if(event.key==='Enter')go()\">" if setup else "")+
        "<button onclick='go()'>"+btn+"</button><div class='e' id='err'></div></div>"
        "<script>var SET="+setjs+";async function go(){var pw=document.getElementById('pw').value;"
        "if(SET){var p2=document.getElementById('pw2').value;if(pw.length<4){err('At least 4 characters.');return;}"
        "if(pw!==p2){err('Passwords do not match.');return;}}"
        "var r=await fetch('/books/auth',{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({password:pw,set:SET})});var j=await r.json();"
        "if(j.ok){location.href='/books';}else{err(j.error==='wrong'?'Wrong password.':(j.error||'Error'));}}"
        "function err(m){document.getElementById('err').textContent=m;}</script>")

# ── Customer feedback list (10 Dec 2026) ─────────────────────────────────────────────────────────────
# The bag-tag QR sends customers to brunos-feedback.netlify.app; BrunosServer/feedback/feedback_sync.py pulls the
# answers into data/feedback.jsonl on this PC. This page just lists them (newest first). Phone numbers are
# shown as the last 3 digits only.
_FEEDBACK_DIR=os.path.join(os.path.expanduser("~"),"BrunosServer","feedback","data")
def _feedback_rows():
    rows=[]; toks={}
    try:
        with open(os.path.join(_FEEDBACK_DIR,"tokens.json"),encoding="utf-8") as f: toks=json.load(f)
    except Exception: pass
    try:
        with open(os.path.join(_FEEDBACK_DIR,"feedback.jsonl"),encoding="utf-8") as f:
            for ln in f:
                ln=ln.strip()
                if not ln: continue
                try: d=json.loads(ln)
                except Exception: continue
                t=toks.get(d.get("code") or "") or {}
                ph=re.sub(r"\D","",str(d.get("phone") or ""))
                aw=d.get("award") or {}
                rows.append({"ts":float(d.get("ts") or 0),"stars":int(d.get("stars") or 0),"comment":str(d.get("comment") or "")[:1000],
                             "order":str(t.get("name") or ""),"source":str(t.get("src") or ""),
                             "items":[("%s x %s"%(i.get("q",1),i.get("n",""))) for i in (t.get("items") or [])][:12],
                             "phone":("…"+ph[-3:]) if ph else "","reward":("given" if aw.get("ok") else (str(aw.get("note") or "")[:60] if aw else ("waiting" if ph else ""))),
                             "known":bool(d.get("known"))})
    except Exception: pass
    rows.sort(key=lambda r:-r["ts"])
    return rows

@app.route("/api/feedback")
def api_feedback():
    rows=_feedback_rows(); n=len(rows)
    return jsonify({"ok":True,"count":n,"avg":round(sum(r["stars"] for r in rows)/n,2) if n else 0,
                    "low":sum(1 for r in rows if r["stars"]<=3),"rows":rows[:500]})

@app.route("/feedback")
def feedback_page():
    return Response("""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Customer feedback</title><style>
body{font-family:-apple-system,Segoe UI,Arial,sans-serif;background:#f7efe2;color:#222;margin:0;padding:18px}
h1{font-size:22px;margin:0 0 4px}.sum{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0 16px}
.box{background:#fff;border-radius:12px;padding:10px 16px;min-width:110px}.box b{display:block;font-size:24px}
.box span{font-size:13px;color:#666}.card{background:#fff;border-radius:12px;padding:12px 16px;margin:0 0 10px;border-left:6px solid #2e9e5b}
.card.low{border-left-color:#c62828}.st{font-size:20px;letter-spacing:2px;color:#e0a100}.meta{font-size:13px;color:#666;margin-top:2px}
.cm{font-size:16px;margin:8px 0 2px;white-space:pre-wrap}.it{font-size:13px;color:#555;margin-top:6px}
.tabs button{font-size:15px;padding:8px 14px;border-radius:999px;border:1px solid #bbb;background:#fff;margin-right:6px}
.tabs button.on{background:#b3261e;color:#fff;border-color:#b3261e}.none{color:#666;padding:20px 0}
</style></head><body><h1>Customer feedback</h1><div class="meta">From the QR code on the bag tag. Newest first.</div>
<div class="sum" id="sum"></div><div class="tabs"><button id="t0" class="on" onclick="show(0)">All</button><button id="t1" onclick="show(1)">3 stars or less</button><button id="t2" onclick="show(2)">With a comment</button></div>
<div id="list" style="margin-top:14px"></div><script>
var D={rows:[]},F=0;
function esc(s){return String(s||'').replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
function when(ts){var d=new Date(ts*1000);return d.toLocaleDateString('en-AU',{weekday:'short',day:'numeric',month:'short'})+' '+d.toLocaleTimeString('en-AU',{hour:'numeric',minute:'2-digit'})}
function show(f){F=f;for(var i=0;i<3;i++)document.getElementById('t'+i).className=i==f?'on':'';draw()}
function draw(){var r=D.rows.filter(function(x){return F==0||(F==1&&x.stars<=3)||(F==2&&x.comment)});
 document.getElementById('sum').innerHTML='<div class="box"><b>'+D.count+'</b><span>answers</span></div><div class="box"><b>'+(D.count?D.avg.toFixed(1):'-')+'</b><span>average stars</span></div><div class="box"><b>'+D.low+'</b><span>3 stars or less</span></div>';
 document.getElementById('list').innerHTML=r.length?r.map(function(x){return '<div class="card'+(x.stars<=3?' low':'')+'"><div class="st">'+'★'.repeat(x.stars)+'<span style="color:#ddd">'+'★'.repeat(5-x.stars)+'</span></div><div class="meta">'+when(x.ts)+(x.order?' · Order '+esc(x.order):'')+(x.source?' · '+esc(x.source):'')+(x.phone?' · mobile '+esc(x.phone):'')+(x.reward?' · $5 reward: '+esc(x.reward):'')+'</div>'+(x.comment?'<div class="cm">'+esc(x.comment)+'</div>':'')+(x.items.length?'<div class="it">'+esc(x.items.join(', '))+'</div>':'')+'</div>'}).join(''):'<div class="none">Nothing here yet.</div>'}
function load(){fetch('/api/feedback').then(function(r){return r.json()}).then(function(j){D=j;draw()}).catch(function(){})}
load();setInterval(load,60000);
</script></body></html>""",mimetype="text/html")

@app.route("/books")
def books():
    if not _books_ok():
        return Response(_books_gate_page(setup=not _books_pw_set()),mimetype="text/html")
    p=os.path.join(os.path.dirname(os.path.abspath(__file__)),"weekly-books.html")
    if not os.path.exists(p): return Response("weekly-books.html not found",status=404)
    with open(p,encoding="utf-8") as f: return f.read()

@app.route("/books/auth",methods=["POST"])
def books_auth():
    d=request.get_json(silent=True) or {}
    pw=str(d.get("password","")); setting=bool(d.get("set"))
    if setting:
        if _books_pw_set(): return jsonify({"ok":False,"error":"already set"})
        if len(pw)<4: return jsonify({"ok":False,"error":"too short"})
        with data_lock: db["books_auth"]={"hash":_hash_pw(pw)}; save_data(db)
        session.permanent=True; session["books_ok"]=True; return jsonify({"ok":True})
    if not _books_pw_set(): return jsonify({"ok":False,"error":"not set"})
    if _hash_pw(pw)==db["books_auth"]["hash"]:
        session.permanent=True; session["books_ok"]=True; return jsonify({"ok":True})
    return jsonify({"ok":False,"error":"wrong"})

@app.route("/books/logout",methods=["POST"])
def books_logout():
    session.pop("books_ok",None); return jsonify({"ok":True})

# ── Weekly Books live-data proxy: the Books app posts {name,args}; we answer with the same
#    shape Square/Google MCP tools return. Square is wired (reuses the stored token); Google
#    (Gmail/Drive) returns benign empties until OAuth is added, so the app falls back to its
#    baked-in verified history. READ-ONLY — no money is ever moved. ──
_GOOGLE_EMPTY={"search_threads":{"threads":[]},"get_thread":{"messages":[]},
               "search_files":{"files":[]},"read_file_content":{}}
_SQ_POST={("labor","searchTimecards"):"/v2/labor/timecards/search",
          ("orders","search"):"/v2/orders/search",("payments","search"):"/v2/payments/search",
          ("team","searchMembers"):"/v2/team-members/search"}   # staff names for Weekly Books wages

def _square_proxy(args):
    cfg=db.get("square_config",{}) or {}
    token=(cfg.get("access_token") or "").strip()
    if not token: return {"errors":[{"detail":"No Square access token configured in settings."}]}
    service=str(args.get("service","")); method=str(args.get("method",""))
    reqp=args.get("request",{}) or {}; key=(service,method)
    hdr={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"}
    try:
        if key==("payments","list"):
            params={k:v for k,v in reqp.items() if v not in (None,"")}
            req=urllib.request.Request(SQUARE_BASE+"/v2/payments?"+urllib.parse.urlencode(params),headers=hdr)
            with urllib.request.urlopen(req,timeout=15,context=SSL_CTX) as r: return json.loads(r.read().decode())
        if key in _SQ_POST:
            req=urllib.request.Request(SQUARE_BASE+_SQ_POST[key],data=json.dumps(reqp).encode(),headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: return json.loads(r.read().decode())
        return {"errors":[{"detail":"Unsupported Square call %s.%s"%(service,method)}]}
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: return json.loads(e.read().decode())
            except Exception: pass
        return {"errors":[{"detail":str(e)}]}

# ===== SOLD-OUT / TURNED-OFF PRODUCTS (Square Catalog) =============================
def _sq_headers():
    cfg=db.get("square_config",{}) or {}; token=(cfg.get("access_token") or "").strip()
    if not token: return None
    return {"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"}
# Nested add-on lists (e.g. the dressings under a pack-side salad) live in modifier_data.child_modifier_list_ids,
# a BETA field Square only reads/writes with Square-Version 2999-01-01. At SQUARE_VERSION it is invisible, so any
# add-on we recreated (twin-swap, 86-bin restore, pack guard heal) was born without its dressings (2 Nov 2026).
_SQ_BETA_VERSION="2999-01-01"
def _sq_beta_hdr(hdr): return dict(hdr,**{"Square-Version":_SQ_BETA_VERSION})
def _sq_mod_children(vid,hdr):
    """child_modifier_list_ids of one modifier ([] if none, None if it couldn't be read)."""
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid)
        with urllib.request.urlopen(urllib.request.Request(u,headers=_sq_beta_hdr(hdr)),timeout=20,context=SSL_CTX) as r:
            o=(json.loads(r.read().decode()) or {}).get("object") or {}
        return list((o.get("modifier_data") or {}).get("child_modifier_list_ids") or [])
    except Exception as e:
        print("sq_mod_children %s: %s"%(vid,str(e)[:120])); return None
def _sq_create_modifier(new_obj,hdr,children=None):
    """POST a new MODIFIER; with children it sends child_modifier_list_ids at the beta version. If Square
    rejects the nested create, retries plain so the add-on still comes back. Returns Square's response."""
    import uuid as _uuid
    def _post(obj,h):
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object",
            data=json.dumps({"idempotency_key":str(_uuid.uuid4()),"object":obj}).encode(),headers=h)
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: return json.loads(r.read().decode())
    if children:
        o=copy.deepcopy(new_obj); o["modifier_data"]["child_modifier_list_ids"]=list(children)
        try:
            res=_post(o,_sq_beta_hdr(hdr))
            if not res.get("errors"): return res
            print("sq_create_modifier nested create rejected, retrying plain:",str(res.get("errors"))[:200])
        except Exception as e:
            print("sq_create_modifier nested create failed, retrying plain:",str(e)[:160])
    o=copy.deepcopy(new_obj); (o.get("modifier_data") or {}).pop("child_modifier_list_ids",None)
    return _post(o,hdr)
def _sq_set_mod_children(vid,children,hdr):
    """Re-nest an existing modifier: upsert it with child_modifier_list_ids at the beta version. Returns (ok,err)."""
    import uuid as _uuid
    try:
        bh=_sq_beta_hdr(hdr); u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid)
        with urllib.request.urlopen(urllib.request.Request(u,headers=bh),timeout=20,context=SSL_CTX) as r:
            o=(json.loads(r.read().decode()) or {}).get("object") or {}
        if o.get("type")!="MODIFIER": return False,"not a modifier"
        o.setdefault("modifier_data",{})["child_modifier_list_ids"]=list(children)
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object",
            data=json.dumps({"idempotency_key":str(_uuid.uuid4()),"object":o}).encode(),headers=bh)
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: res=json.loads(r.read().decode())
        if res.get("errors"): return False,str(res["errors"])[:160]
        return True,None
    except Exception as e:
        return False,str(e)[:160]
_SQ_OBJ_CACHE={}   # id -> full CatalogObject (variation/modifier) captured during the offline scan, so we can
                   # upsert it back ON without re-fetching by id (Square's retrieve-by-id 404s for these variations)
def _sq_offline_products():
    # returns [{id,version,item,variation}] for item-variations marked SOLD OUT at this location
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip(); hdr=_sq_headers()
    if not hdr or not loc: return None,"Square not configured"
    out=[]; _SQ_OBJ_CACHE.clear()
    try:
        # --- ITEM variations marked sold out at this location ---
        cursor=None
        for _ in range(25):   # paginate, safety-capped
            url=SQUARE_BASE+"/v2/catalog/list?types=ITEM"+("&cursor="+urllib.parse.quote(cursor) if cursor else "")
            with urllib.request.urlopen(urllib.request.Request(url,headers=hdr),timeout=20,context=SSL_CTX) as r:
                data=json.loads(r.read().decode())
            for obj in data.get("objects",[]) or []:
                if obj.get("type")!="ITEM": continue
                idata=obj.get("item_data") or {}
                if idata.get("is_archived") or obj.get("is_deleted"): continue   # archived/deleted items are hidden in Square → don't flag them as "product off"
                name=idata.get("name") or "?"
                for v in idata.get("variations",[]) or []:
                    vd=v.get("item_variation_data") or {}
                    for ov in vd.get("location_overrides") or []:
                        if ov.get("location_id")==loc and ov.get("sold_out"):
                            out.append({"id":v.get("id"),"version":v.get("version"),"item":name,"variation":(vd.get("name") or ""),"kind":"item"})
                            _SQ_OBJ_CACHE[v.get("id")]=v   # cache the VARIATION object itself — upsert it directly (parent-item upsert no-ops the override change)
            cursor=data.get("cursor")
            if not cursor: break
        # --- MODIFIERS (add-ons) marked sold out at this location ---
        cursor=None
        for _ in range(25):
            url=SQUARE_BASE+"/v2/catalog/list?types=MODIFIER"+("&cursor="+urllib.parse.quote(cursor) if cursor else "")
            with urllib.request.urlopen(urllib.request.Request(url,headers=hdr),timeout=20,context=SSL_CTX) as r:
                data=json.loads(r.read().decode())
            for obj in data.get("objects",[]) or []:
                if obj.get("type")!="MODIFIER": continue
                md=obj.get("modifier_data") or {}
                name=md.get("name") or "?"
                _off=any(ov.get("location_id")==loc and ov.get("sold_out") for ov in md.get("location_overrides") or [])
                if _off:
                    out.append({"id":obj.get("id"),"version":obj.get("version"),"item":name,"variation":"add-on","kind":"modifier"})
                    _SQ_OBJ_CACHE[obj.get("id")]=obj
            # THESE TWO LINES BELONG TO THE PAGE LOOP. They were accidentally indented into the
            # mod_86_bin loop below when it was added, so `cursor` never advanced: the scan re-read
            # page ONE 25 times and appended every sold-out add-on 25 times over. That is what made
            # SLAW show "54 off" from 3 real add-ons (16 Aug).
            cursor=data.get("cursor")
            if not cursor: break
        for bid,b in (db.get("mod_86_bin") or {}).items():   # dash-86'd add-ons (deleted, archived here)
            out.append({"id":bid,"version":0,"item":b.get("name") or "?","variation":"add-on","kind":"modifier","dash86":True})
        # belt and braces: never report the same catalog object twice, whatever the scan does
        _seen=set(); _uniq=[]
        for row in out:
            rid=row.get("id")
            if rid in _seen: continue
            _seen.add(rid); _uniq.append(row)
        out=_uniq
        return out,None
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: return None,"Square error: "+e.read().decode()[:180]
            except Exception: pass
        return None,str(e)
_ENABLE_DBG=None
def _sq_mods_by_name_in_list(list_id,name,hdr,loc):
    """Every modifier named `name` inside modifier-list `list_id`, as [{'id','sold_out'}].
    Used to stop the turn-on path from stacking duplicate add-ons (the 6x sweet-potato bug)."""
    out=[]
    if not list_id or not hdr or not name: return out
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(list_id)
        with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
            o=(json.loads(r.read().decode()) or {}).get("object") or {}
    except Exception:
        return out
    nm=(name or "").strip().lower()
    for m in ((o.get("modifier_list_data") or {}).get("modifiers") or []):
        md=m.get("modifier_data") or {}
        if ((md.get("name") or "").strip().lower())!=nm: continue
        so=next((ov.get("sold_out") for ov in (md.get("location_overrides") or []) if ov.get("location_id")==loc),None)
        out.append({"id":m.get("id"),"sold_out":bool(so)})
    return out

def _sq_delete_catalog_obj(oid,hdr):
    try:
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(oid),headers=hdr,method="DELETE")
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: r.read()
        _SQ_OBJ_CACHE.pop(oid,None)
        return True
    except Exception:
        return False

def _sq_dedup_mod_list(list_id,name,keep_id,hdr,loc):
    """Ensure at most one copy of `name` survives in `list_id`: delete every same-name modifier
    except `keep_id` (pass keep_id=None to remove ALL of them, e.g. on 86). Returns count deleted."""
    n=0
    for m in _sq_mods_by_name_in_list(list_id,name,hdr,loc):
        if m["id"] and m["id"]!=keep_id:
            if _sq_delete_catalog_obj(m["id"],hdr): n+=1
    return n

def _sq_swap_modifier(vid,obj,loc,hdr,dbg):
    """Revive a sold-out modifier by twin-swap (see comment at the call site). Returns (ok,err)."""
    import uuid as _uuid
    md=(obj.get("modifier_data") or {})
    # If a good copy of this add-on already exists (e.g. an earlier swap made the twin but couldn't
    # delete the stuck original), adopt it and clear every other same-name copy — never make a 3rd.
    _ex=[e for e in _sq_mods_by_name_in_list(md.get("modifier_list_id"),md.get("name"),hdr,loc)
         if not e["sold_out"] and e["id"]!=vid]
    if _ex:
        keep=_ex[0]["id"]
        _sq_dedup_mod_list(md.get("modifier_list_id"),md.get("name"),keep,hdr,loc)
        dbg["steps"].append({"adopted_existing":keep,"deduped":True})
        return True,None
    new_md=copy.deepcopy(md)
    new_md["location_overrides"]=[{k:v for k,v in ov.items() if k not in ("sold_out","sold_out_valid_until")}
                                  for ov in (md.get("location_overrides") or [])]
    new_md["location_overrides"]=[ov for ov in new_md["location_overrides"] if len(ov)>1]   # drop now-empty overrides
    if not new_md["location_overrides"]: new_md.pop("location_overrides",None)
    new_obj={"type":"MODIFIER","id":"#revive","present_at_all_locations":obj.get("present_at_all_locations",True),
             "modifier_data":new_md}
    for f in ("present_at_location_ids","absent_at_location_ids"):
        if obj.get(f): new_obj[f]=obj[f]
    kids=_sq_mod_children(vid,hdr)          # nested dressings: invisible at SQUARE_VERSION, so read them at beta
    if kids: dbg["steps"].append({"children":kids})
    try:
        res=_sq_create_modifier(new_obj,hdr,kids)
    except Exception as e:
        dbg["steps"].append({"twin_create_err":str(e)[:160]});return False,"couldn't create the replacement add-on: "+str(e)[:120]
    if res.get("errors"):
        dbg["steps"].append({"twin_create_errors":res["errors"]});return False,"Square rejected the replacement add-on"
    newid=((res.get("id_mappings") or [{}])[0].get("object_id")) or (res.get("catalog_object") or {}).get("id")
    if not newid: return False,"replacement created but Square returned no id"
    dbg["steps"].append({"twin_id":newid})
    # verify the twin before touching the original
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(newid)
        with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
            tw=(json.loads(r.read().decode()) or {}).get("object") or {}
    except Exception as e:
        return False,"replacement made but couldn't verify it: "+str(e)[:120]
    tmd=tw.get("modifier_data") or {}
    so=next((ov.get("sold_out") for ov in (tmd.get("location_overrides") or []) if ov.get("location_id")==loc),None)
    if tmd.get("name")!=md.get("name") or tmd.get("modifier_list_id")!=md.get("modifier_list_id") or so:
        return False,"replacement didn't verify — left both copies in place, check this add-on in Square"
    # twin is live and available → delete the stuck original
    try:
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid),headers=hdr,method="DELETE")
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: json.loads(r.read().decode())
    except Exception as e:
        dbg["steps"].append({"old_delete_err":str(e)[:160]})
        return True,"add-on revived, but the old sold-out copy couldn't be deleted — it may show twice until removed in Square"
    _SQ_OBJ_CACHE.pop(vid,None);_SQ_OBJ_CACHE.pop(newid,None)
    # sweep any leftover same-name copies from earlier interrupted swaps — keep only the fresh twin
    _d=_sq_dedup_mod_list(md.get("modifier_list_id"),md.get("name"),newid,hdr,loc)
    if _d: dbg["steps"].append({"deduped":_d})
    dbg["steps"].append({"swapped":True})
    return True,None

def _sq_enable_variation(vid):
    # Clear SOLD OUT for one item-variation OR modifier at this location (turn it back on).
    # Where the flag actually lives depends on the object:
    #   • track_inventory TRUE  → sold_out is derived from the Inventory state → set IN_STOCK
    #   • track_inventory FALSE → sold_out is a plain Catalog location_override flag → clear it there
    # Most of this shop's items are NOT inventory-tracked, so the catalog write is the one that counts.
    # Always re-read afterwards and only report success if Square really cleared it.
    global _ENABLE_DBG; _ENABLE_DBG=None
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip(); hdr=_sq_headers()
    if not hdr or not loc: return False,"Square not configured"
    if vid in (db.get("mod_86_bin") or {}): return _sq_restore_modifier(vid)   # dash-86'd add-on → recreate from archive
    dbg={"loc":loc,"vid":vid,"steps":[]}
    def _get_obj():
        try:
            u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid)
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
                return (json.loads(r.read().decode()) or {}).get("object")
        except Exception as e:
            dbg["steps"].append({"read_err":str(e)[:140]}); return None
    def _ov(o):
        d=((o or {}).get("item_variation_data") or (o or {}).get("modifier_data") or {})
        for x in (d.get("location_overrides") or []):
            if x.get("location_id")==loc: return x
        return None
    obj=_get_obj()
    if not obj:
        _ENABLE_DBG=dbg; return False,"couldn't read this product from Square"
    is_mod=(obj.get("type")=="MODIFIER")
    ov0=_ov(obj) or {}
    tracked=bool(ov0.get("track_inventory"))
    dbg.update({"type":obj.get("type"),"sold_out_before":bool(ov0.get("sold_out")),"track_inventory":tracked})
    if not ov0.get("sold_out"):
        _SQ_OBJ_CACHE.pop(vid,None); _ENABLE_DBG=dbg; return True,None      # already on
    if is_mod:
        # Square's API silently ignores every write that would clear a modifier's sold_out (direct
        # upsert, parent-list upsert, even sold_out_valid_until — all verified no-ops, 3 Aug 2026).
        # The ONE working path: create an identical twin (same name/price/ordinal/list — born
        # available), verify it, then delete the stuck original. Create-first, so the option never
        # leaves the menu even for a second. New catalog id each revive — POS layouts, reports and
        # order history follow the list + name, so nothing downstream notices.
        ok,err=_sq_swap_modifier(vid,obj,loc,hdr,dbg)
        _ENABLE_DBG=dbg
        return ok,err
    def _set_tracking(val,scope="override"):
        o=_get_obj()
        if not o: return "read failed"
        o2=copy.deepcopy(o); d=o2.get("item_variation_data") or {}
        if scope=="global":
            # some overrides are governed by a Square rule (e.g. timed sold-out) and "may not be
            # changed in place" — but the variation-level flag is still writable
            d["track_inventory"]=val
        else:
            los=d.get("location_overrides") or []; hit=False
            for x in los:
                if x.get("location_id")==loc: x["track_inventory"]=val; hit=True
            if not hit: los.append({"location_id":loc,"track_inventory":val})
            d["location_overrides"]=los
        o2["item_variation_data"]=d
        try:
            body={"idempotency_key":_secrets.token_hex(16),"batches":[{"objects":[o2]}]}
            req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/batch-upsert",data=json.dumps(body).encode(),headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: res=json.loads(r.read().decode())
            return (res.get("errors") or [{}])[0].get("detail") if res.get("errors") else None
        except Exception as e:
            rd=getattr(e,"read",None)
            if rd:
                try: return e.read().decode()[:900]
                except Exception: pass
            return str(e)[:400]
    if tracked:
        # genuinely inventory-tracked → the documented route: put stock back
        try:
            now_iso=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            body={"idempotency_key":_secrets.token_hex(16),"changes":[{"type":"PHYSICAL_COUNT","physical_count":{
                "catalog_object_id":vid,"location_id":loc,"state":"IN_STOCK","quantity":"1","occurred_at":now_iso}}]}
            req=urllib.request.Request(SQUARE_BASE+"/v2/inventory/changes/batch-create",data=json.dumps(body).encode(),headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: dbg["steps"].append({"restock":json.loads(r.read().decode()).get("errors")})
        except Exception as e: dbg["steps"].append({"restock_err":str(e)[:140]})
        # BLIND SPOT FIX (3 Aug 2026): restocking to qty 1 clears the sold-out, but leaving tracking ON
        # means ONE sale drives it to zero and Square auto-86s it again — the negative-stock loop. After
        # restoring, untrack (verified below) unless this item is deliberately tracked (retail allowlist).
        allow=[str(a).strip().upper() for a in (db.get("sq_tracking_allow") or ["BRUNOS COTTON CAP","CHOTTO MOTTO"])]
        _iname=""
        try:
            iid=(obj.get("item_variation_data") or {}).get("item_id")
            if iid:
                ureq=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(iid),headers=hdr)
                with urllib.request.urlopen(ureq,timeout=20,context=SSL_CTX) as r:
                    _iname=(((json.loads(r.read().decode()) or {}).get("object") or {}).get("item_data") or {}).get("name") or ""
        except Exception: pass
        if not any(a in _iname.upper() for a in allow):
            dbg["steps"].append({"untrack_after_restock":_set_tracking(False)})
            tracked=False              # run the verify-untrack loop below (both levels, 3 retries)
    else:
        # NOT inventory-tracked: sold_out is a manual flag and is read-only… but toggling track_inventory
        # makes Square drop it. Flip it on then straight back off — ends in the original state, so Square
        # never starts decrementing stock or auto-86ing at zero. (Verified live; no restock needed.)
        e1=_set_tracking(True); dbg["steps"].append({"tracking_on":e1})
        dbg["steps"].append({"tracking_restore":_set_tracking(False)})
        if e1 and "may not be changed" in str(e1):
            # rule-managed override (timed sold-out etc) — try the variation-level flag instead
            _orig=bool((( _get_obj() or {}).get("item_variation_data") or {}).get("track_inventory"))
            dbg["steps"].append({"tracking_global_on":_set_tracking(True,"global")})
            dbg["steps"].append({"tracking_global_restore":_set_tracking(_orig,"global")})
    # VERIFY THE TRACKING RESTORE — the cause of the negative-stock bug. The flip-on/flip-off dance
    # clears sold_out, but if the flip-OFF write fails (rate limit, hiccup) tracking stayed ON and this
    # function still reported success — the item then sold into negative stock with no quantity set.
    # Now: re-read, retry the restore up to 3 times, and if Square still won't release it, say so.
    track_stuck=False
    if not tracked:
        for _try in range(3):
            _o=_get_obj()
            _ovX=_ov(_o) or {}
            _d=(_o or {}).get("item_variation_data") or {}
            if not _ovX.get("track_inventory") and not _d.get("track_inventory"): break
            dbg["steps"].append({"restore_retry":_try+1})
            _set_tracking(False)
            if _d.get("track_inventory"): _set_tracking(False,"global")
            time.sleep(0.6)
        else:
            track_stuck=True
        dbg["track_restored"]=(not track_stuck)
    still=bool((_ov(_get_obj()) or {}).get("sold_out"))                     # verify — never claim a false success
    dbg["sold_out_after"]=still; _ENABLE_DBG=dbg
    _SQ_OBJ_CACHE.pop(vid,None)
    if still:
        _errs=" ".join(str(s) for s in dbg.get("steps",[]))
        if "may not be changed" in _errs:
            # a Square RULE owns this override (timed sold-out / scheduled availability). Square blocks
            # every API write while it holds — and will flip the product back on itself at the set time.
            return False,"SCHEDULED: on a Square timer — it switches back on by itself, or use the Square app"
        return False,"Square still shows it sold out — switch it on in the Square app"
    if track_stuck:
        return True,"WARNING: it's back ON, but Square left inventory tracking enabled on this item and refused to turn it off — open it in the Square app and switch Tracking off, or it will sell as negative stock"
    return True,None
# ══════════════════════════════════════════════════════════════════════════════════════════════════
# COMP VOUCHERS — a customer rings up because something was missed, staff issue them a Square gift
# card and it goes to their mobile. Square generates the code (no pre-made codes to manage) and it
# redeems on the POS. Expiry is NOT settable through Square's API, so we track it ourselves and put
# it in the message. Every voucher is logged against the staff member who issued it.
def _sq_gift_card(amount_cents,currency="AUD",note=""):
    """Create a digital gift card and activate it with a balance. Returns (gan, gift_card_id, error)."""
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not hdr or not loc: return None,None,"Square not configured"
    def _post(path,body):
        req=urllib.request.Request(SQUARE_BASE+path,data=json.dumps(body).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: return json.loads(r.read().decode())
    try:
        made=_post("/v2/gift-cards",{"idempotency_key":_secrets.token_hex(16),"location_id":loc,
                                     "gift_card":{"type":"DIGITAL"}})
        if made.get("errors"): return None,None,(made["errors"][0].get("detail") or "create failed")
        gc=made.get("gift_card") or {}; gid=gc.get("id"); gan=gc.get("gan")
        if not gid: return None,None,"Square did not return a gift card"
        money={"amount":int(amount_cents),"currency":currency}
        # A comp has no sale behind it, so ACTIVATE is the wrong verb — Square rejects it without either
        # an order or a buyer payment instrument. ADJUST_INCREMENT with reason COMPLIMENTARY is the
        # activity meant for adding balance for a non-purchase reason. Try that first, then fall back.
        # ACTIVATE needs EITHER an order (a real sale) OR amount + buyer_payment_instrument_ids. A comp has
        # no sale, but per Square's own developer forum that instrument field is just a free-text reference
        # for custom processing systems — it accepts any value. So we stamp it with our own comp reference.
        # ADJUST_INCREMENT is kept as a fallback but can only run on an already-ACTIVE card.
        ref=("comp-"+_secrets.token_hex(4))
        attempts=[
            ("ACTIVATE",{"amount_money":money,"buyer_payment_instrument_ids":[ref],
                         "reference_id":(note or "comp")[:40]}),
            ("ADJUST_INCREMENT",{"amount_money":money,"reason":"COMPLIMENTARY"}),
        ]
        errs=[]
        for typ,details in attempts:
            body={"idempotency_key":_secrets.token_hex(16),
                  "gift_card_activity":{"gift_card_id":gid,"type":typ,"location_id":loc,
                                        typ.lower()+"_activity_details":details}}
            try: act=_post("/v2/gift-cards/activities",body)
            except Exception as e:
                rd=getattr(e,"read",None); msg=str(e)[:160]
                if rd:
                    try: msg=e.read().decode()[:200]
                    except Exception: pass
                errs.append(typ+": "+msg); continue
            if act.get("errors"):
                errs.append(typ+": "+(act["errors"][0].get("detail") or "failed")); continue
            gan=gan or ((act.get("gift_card_activity") or {}).get("gift_card_gan"))
            return gan,gid,None
        return gan,gid,("could not add the balance — "+" | ".join(errs))
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: return None,None,"Square error: "+e.read().decode()[:200]
            except Exception: pass
        return None,None,str(e)[:200]

def _clicksend_sms(to,body):
    """Send one SMS via ClickSend. Credentials live in db['clicksend'] — entered by the owner."""
    cs=db.get("clicksend") or {}
    user=(cs.get("user") or "").strip(); key=(cs.get("key") or "").strip()
    if not user or not key: return False,"ClickSend not set up yet"
    num=re.sub(r"[^\d+]","",to or "")
    if num.startswith("0"): num="+61"+num[1:]              # AU mobile typed as 04xx
    elif not num.startswith("+"): num="+"+num
    payload={"messages":[{"source":"kitchen-dash","body":body,"to":num}]}
    sender=(cs.get("sender") or "").strip()
    if sender: payload["messages"][0]["from"]=sender
    try:
        req=urllib.request.Request("https://rest.clicksend.com/v3/sms/send",
            data=json.dumps(payload).encode(),
            headers={"Content-Type":"application/json",
                     "Authorization":"Basic "+base64.b64encode((user+":"+key).encode()).decode()})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: res=json.loads(r.read().decode())
        msgs=((res.get("data") or {}).get("messages") or [{}])
        st=(msgs[0].get("status") or "").upper()
        if st in ("SUCCESS","QUEUED","SENT"): return True,None
        return False,(msgs[0].get("status") or res.get("response_msg") or "send failed")
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: return False,"ClickSend: "+e.read().decode()[:180]
            except Exception: pass
        return False,str(e)[:180]

def _clicksend_mms(to,subject,body,media_url):
    """Send an MMS (logo + text). Returns (ok, error). ClickSend needs media_file to be a PUBLIC url."""
    cs=db.get("clicksend") or {}
    user=(cs.get("user") or "").strip(); key=(cs.get("key") or "").strip()
    if not user or not key: return False,"ClickSend not set up yet"
    if not media_url: return False,"No logo image set"
    num=re.sub(r"[^\d+]","",to or "")
    if num.startswith("0"): num="+61"+num[1:]
    elif not num.startswith("+"): num="+"+num
    m={"source":"kitchen-dash","to":num,"subject":(subject or "Voucher")[:20],"body":body,"country":"AU"}
    sender=(cs.get("sender") or "").strip()
    if sender: m["from"]=sender
    payload={"media_file":media_url,"messages":[m]}
    try:
        req=urllib.request.Request("https://rest.clicksend.com/v3/mms/send",
            data=json.dumps(payload).encode(),
            headers={"Content-Type":"application/json",
                     "Authorization":"Basic "+base64.b64encode((user+":"+key).encode()).decode()})
        with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: res=json.loads(r.read().decode())
        msgs=((res.get("data") or {}).get("messages") or [{}])
        st=(msgs[0].get("status") or "").upper()
        if st in ("SUCCESS","QUEUED","SENT"): return True,None
        return False,(msgs[0].get("status") or res.get("response_msg") or "send failed")
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: return False,"ClickSend MMS: "+e.read().decode()[:180]
            except Exception: pass
        return False,str(e)[:180]

@app.route("/api/comp_mms_test",methods=["POST"])
def api_comp_mms_test():
    d=request.get_json(silent=True) or {}
    if not _comp_ok(d.get("code")): return jsonify({"ok":False,"error":"Wrong access code"})
    to=str(d.get("phone","")).strip()
    if len(re.sub(r"\D","",to))<8: return jsonify({"ok":False,"error":"Enter a mobile number to test with"})
    url=((db.get("clicksend") or {}).get("media_url") or "").strip()
    if not url: return jsonify({"ok":False,"error":"No logo image URL saved — add one in Setup"})
    ok,err=_clicksend_mms(to,"Test","Test MMS from the kitchen dashboard — the logo should appear above.",url)
    return jsonify({"ok":bool(ok),"error":err or ""})

# ══════════════════════════════════════════════════════════════════════════════════════════
# STAFF PIN SECURITY (16 Aug 2026). Until now every staff PIN sat in db['staff'][i]['pin'] in plain
# text AND was shipped to every screen in /api/data — any device on the shop WiFi could read the lot,
# so the browser-side PIN prompts gated nothing. Now: PINs are stored as salted SHA-256 hashes
# (`pin_hash`), never sent to the browser, and every check happens HERE via /api/pin_verify.
# Legacy plaintext `pin` values are hashed on first sight (both at load and on save) — the shop keeps
# working through the migration; nobody has to re-enter anything.
def _pin_hash(pin):
    pin=str(pin or "").strip()
    if not pin: return ""
    salt=(db.get("_pin_salt") or "")
    if not salt:
        salt=_secrets.token_hex(16); db["_pin_salt"]=salt
    return hashlib.sha256((salt+":"+pin).encode()).hexdigest()

def _migrate_pins():
    """Replace any plaintext staff PIN with its hash. Idempotent, safe to call often."""
    changed=False
    for st in (db.get("staff") or []):
        if not isinstance(st,dict): continue
        raw=st.get("pin")
        if raw not in (None,""):
            st["pin_hash"]=_pin_hash(raw); st.pop("pin",None); changed=True
        elif "pin" in st:
            st.pop("pin",None); changed=True
    return changed

def _pin_owner(pin,roles=None):
    """The staff record whose PIN this is (and whose role is in `roles`, if given), else None.
    Empty staff list + '0000' = the built-in Admin, exactly as the browser used to allow."""
    pin=str(pin or "").strip()
    if not pin: return None
    staff=[x for x in (db.get("staff") or []) if isinstance(x,dict)]
    if not staff:
        return {"name":"Admin","role":"admin"} if pin=="0000" and (not roles or "admin" in roles) else None
    h=_pin_hash(pin)
    for st in staff:
        if st.get("pin_hash")==h or (st.get("pin") not in (None,"") and str(st.get("pin"))==pin):
            if roles and str(st.get("role","")).lower() not in [r.lower() for r in roles]: return None
            return st
    return None

def _comp_staff(pin):
    st=_pin_owner(pin)
    return (st.get("name") or "Staff") if st else None

def _comp_ok(code):
    # Comp gate: the old standalone access code still works, and so does any Manager/Admin staff PIN —
    # the owner wants one PIN system, not a separate code to remember.
    c=str(code or "").strip()
    if not c: return False
    if c==str(db.get("comp_code","1989")): return True
    return _pin_owner(c,("admin","manager")) is not None

# ── DIALPAD phone-order text-back ────────────────────────────────────────────
# Goal: when a caller presses "1 — place an order" on the Dialpad phone menu, we
# text them the online ordering link automatically. In Dialpad, menu option 1 is
# routed to a dedicated department ("Online Orders"). We POLL Dialpad's call log
# (same style as square_poll_loop) for calls that reached that department and text
# each caller via ClickSend — the very same sender used for vouchers. Polling means
# the dashboard only makes OUTBOUND calls, so it needs no public webhook and works
# behind Tailscale/NAT. Docs: GET https://dialpad.com/api/v2/call (Bearer key).
DIALPAD_API="https://dialpad.com/api/v2"
_dialpad_status={"last_poll":0,"last_ok":0,"texted_total":0,"last_error":"","last_number":""}

def _dialpad_get(path,params=None):
    """GET a Dialpad API endpoint with the saved admin API key. Returns (json, error)."""
    key=((db.get("dialpad") or {}).get("api_key") or "").strip()
    if not key: return None,"Dialpad API key not set"
    url=DIALPAD_API+path
    if params:
        clean={k:v for k,v in params.items() if v not in (None,"")}
        if clean: url+="?"+urllib.parse.urlencode(clean)
    try:
        req=urllib.request.Request(url,headers={"Authorization":"Bearer "+key,"Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r:
            return json.loads(r.read().decode()),None
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: return None,"Dialpad: "+e.read().decode()[:180]
            except Exception: pass
        return None,str(e)[:180]

def _dialpad_routes():
    """The list of text-back rules. Each = {id,label,target_id,target_type,link,sms_text}.
    Migrates the OLD single-target config into one 'Orders' rule so nothing breaks on upgrade."""
    cfg=db.get("dialpad") or {}
    routes=cfg.get("routes")
    if isinstance(routes,list) and routes: return routes
    if cfg.get("target_id"):                                    # legacy single-target → one Orders rule
        return [{"id":"orders","label":"Orders","target_id":cfg.get("target_id"),
                 "target_type":cfg.get("target_type") or "department",
                 "link":(db.get("online_url") or "").strip(),"sms_text":cfg.get("sms_text") or ""}]
    return []

def _dialpad_route_msg(route):
    """The text a caller receives for one rule. {link} is filled with that rule's link."""
    tpl=(str(route.get("sms_text") or "")).strip()
    link=(str(route.get("link") or "") or (db.get("online_url") or "")).strip()
    if not tpl: tpl="Thanks for calling Bruno's! \U0001F357 Here's your link: {link} — see you soon."
    return tpl.replace("{link}",link).strip()

def dialpad_poll_loop():
    """Every 10s: for EACH rule, find callers who reached that rule's department and text them its link once."""
    while True:
        try:
            cfg=db.get("dialpad") or {}
            routes=[r for r in _dialpad_routes() if r.get("target_id")]
            if cfg.get("enabled") and ((cfg.get("api_key") or "").strip()) and routes:
                now_ms=int(time.time()*1000)
                baseline=int(cfg.get("since_ms") or 0)                 # only calls from when it was switched on
                started_after=max(baseline,now_ms-15*60*1000)          # bounded 15-min look-back each poll
                texted=list(cfg.get("texted") or [])
                seen=set(str(x) for x in texted)
                new_sent=0
                for route in routes:                                   # one Dialpad query per rule (Orders, Catering, …)
                    cursor=None
                    for _page in range(3):                             # low volume; cap pages defensively
                        params={"target_id":route.get("target_id"),"target_type":route.get("target_type") or "department",
                                "started_after":started_after}
                        if cursor: params["cursor"]=cursor
                        res,err=_dialpad_get("/call",params)
                        if err: _dialpad_status["last_error"]=err; break
                        _dialpad_status["last_error"]=""
                        calls=(res.get("items") if isinstance(res,dict) else res) or []
                        for c in calls:
                            cid=str(c.get("call_id") or c.get("id") or "")
                            num=(c.get("external_number") or "").strip()
                            started=int(c.get("date_started") or 0)
                            direction=(c.get("direction") or "").lower()
                            if not cid or not num or cid in seen: continue
                            if started and started<baseline: continue   # older than switch-on
                            if direction and direction!="inbound": continue
                            ok,serr=_clicksend_sms(num,_dialpad_route_msg(route))
                            seen.add(cid); texted.append(cid)
                            if ok:
                                new_sent+=1; _dialpad_status["last_number"]=num; _dialpad_status["last_ok"]=now_ms
                            else:
                                _dialpad_status["last_error"]="SMS: "+str(serr or "")[:120]
                        cursor=(res.get("cursor") if isinstance(res,dict) else None)
                        if not cursor: break
                if new_sent or len(texted)>1200:
                    with data_lock:
                        d2=dict(db.get("dialpad") or {}); d2["texted"]=texted[-1000:]   # cap dedupe list
                        db["dialpad"]=d2; save_data(db)
                    _dialpad_status["texted_total"]=_dialpad_status.get("texted_total",0)+new_sent
                _dialpad_status["last_poll"]=now_ms
        except Exception as e:
            _dialpad_status["last_error"]=str(e)[:160]
        time.sleep(10)

@app.route("/api/dialpad_config",methods=["GET","POST"])
def api_dialpad_config():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        with data_lock:
            cfg=dict(db.get("dialpad") or {})
            _k=str(d.get("key") or d.get("api_key") or "").strip()   # browser sends "key"; accept "api_key" too. blank = keep saved
            if _k: cfg["api_key"]=_k
            if "routes" in d and isinstance(d["routes"],list):
                clean=[]
                for r in d["routes"][:10]:
                    if not isinstance(r,dict): continue
                    clean.append({"id":(str(r.get("id") or "").strip()[:40] or ("r"+str(len(clean)))),
                                  "label":str(r.get("label") or "").strip()[:40],
                                  "target_id":str(r.get("target_id") or "").strip(),
                                  "target_type":(str(r.get("target_type") or "").strip() or "department"),
                                  "link":str(r.get("link") or "").strip()[:200],
                                  "sms_text":str(r.get("sms_text") or "")[:300]})
                cfg["routes"]=clean
                cfg.pop("target_id",None); cfg.pop("sms_text",None)   # retire the legacy single-target fields
            if "enabled" in d:
                was=bool(cfg.get("enabled")); cfg["enabled"]=bool(d.get("enabled"))
                if cfg["enabled"] and not was: cfg["since_ms"]=int(time.time()*1000)   # baseline: ignore old calls
            if "online_url" in d: db["online_url"]=str(d.get("online_url") or "").strip()[:200]
            db["dialpad"]=cfg; save_data(db)
        return jsonify({"ok":True})
    cfg=db.get("dialpad") or {}
    return jsonify({"enabled":bool(cfg.get("enabled")),"has_key":bool((cfg.get("api_key") or "").strip()),
                    "routes":_dialpad_routes(),"online_url":db.get("online_url",""),
                    "sms_ready":bool((db.get("clicksend") or {}).get("user") and (db.get("clicksend") or {}).get("key")),
                    "status":_dialpad_status})

@app.route("/api/dialpad_check",methods=["POST"])
def api_dialpad_check():
    # Prove the API key works by listing offices (lightweight, admin-scoped) — no SMS burned.
    res,err=_dialpad_get("/offices",{"limit":1})
    if err: return jsonify({"ok":False,"error":err})
    return jsonify({"ok":True})

@app.route("/api/dialpad_departments")
def api_dialpad_departments():
    # Populate the "Online Orders" dropdown. Departments live under offices, so gather across offices.
    offs,err=_dialpad_get("/offices",{"limit":100})
    if err: return jsonify({"ok":False,"error":err})
    offices=(offs.get("items") if isinstance(offs,dict) else offs) or []
    out=[]
    for o in offices:
        oid=o.get("id")
        if not oid: continue
        res,e2=_dialpad_get("/offices/%s/departments"%oid,{"limit":100})   # Dialpad: GET /offices/{id}/departments
        if e2: continue
        for x in ((res.get("items") if isinstance(res,dict) else res) or []):
            if x.get("id"): out.append({"id":str(x.get("id")),"name":(x.get("name") or ("Dept "+str(x.get("id"))))})
    return jsonify({"ok":True,"departments":out})

@app.route("/api/dialpad_test",methods=["POST"])
def api_dialpad_test():
    # Send ONE rule's text to a number you choose, so you can see exactly what a caller gets.
    d=request.get_json(silent=True) or {}
    to=str(d.get("phone") or "").strip()
    if len(re.sub(r"\D","",to))<8: return jsonify({"ok":False,"error":"Enter a mobile number to test with"})
    msg=_dialpad_route_msg({"link":d.get("link"),"sms_text":d.get("sms_text")})
    ok,err=_clicksend_sms(to,msg)
    return jsonify({"ok":bool(ok),"error":err or "","sent":msg})

@app.route("/api/rfx_config",methods=["GET","POST"])
def api_rfx_config():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        with data_lock:
            tw=dict(db.get("thermoworks") or {})
            if "email" in d: tw["email"]=str(d.get("email") or "").strip()
            if str(d.get("password") or "").strip(): tw["password"]=str(d["password"]).strip()   # blank = keep saved
            if str(d.get("api_key") or "").strip(): tw["api_key"]=str(d["api_key"]).strip()      # blank = keep saved
            if d.get("clear_api_key"): tw.pop("api_key",None)
            if "source" in d: tw["source"]="rfx"   # only source left (FM230 Bluetooth dock retired)
            if "tx_mode" in d: tw["tx_mode"]="saver" if d.get("tx_mode")=="saver" else "fast"

            if "poll_secs" in d:
                try: tw["poll_secs"]=max(2,int(d.get("poll_secs") or 5))   # reads are ~0.4s now, so 2s is safe
                except (TypeError,ValueError): pass
            if isinstance(d.get("map"),dict): tw["map"]=d["map"]   # {"1":[serial,channel],...}
            db["thermoworks"]=tw; save_data(db)
        return jsonify({"ok":True})
    tw=db.get("thermoworks") or {}
    return jsonify({"email":tw.get("email",""),"source":_probe_source(),"tx_mode":tw.get("tx_mode","fast"),
                    "poll_secs":tw.get("poll_secs",20),"map":tw.get("map") or {},
                    "has_password":bool(tw.get("password")),"has_api_key":bool(tw.get("api_key")),"status":_rfx_status})

@app.route("/api/rfx_test",methods=["POST"])
def api_rfx_test():
    if not rfx_bridge: return jsonify({"ok":False,"error":"RFX bridge not loaded on the server."})
    d=request.get_json(silent=True) or {}
    tw=db.get("thermoworks") or {}
    key=(str(d.get("api_key") or "").strip() or tw.get("api_key") or "")   # typed wins, else saved
    if key: return jsonify(rfx_bridge.rfx_diagnose_key(key,log=print))
    email=(d.get("email") or tw.get("email") or "").strip()
    password=(str(d.get("password") or "").strip() or tw.get("password") or "")   # typed wins, else saved
    return jsonify(rfx_bridge.rfx_diagnose(email,password,log=print))

@app.route("/api/comp_config",methods=["GET","POST"])
def api_comp_config():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        if not _comp_ok(d.get("code")):
            return jsonify({"ok":False,"error":"Wrong access code"})   # settings hold the SMS credentials
        with data_lock:
            cs=dict(db.get("clicksend") or {})
            for k in ("user","sender"):
                if k in d: cs[k]=str(d.get(k) or "").strip()
            # the key is never sent back to the browser, so a blank field means "leave it alone" —
            # otherwise saving any other setting would silently wipe the API key
            if str(d.get("key") or "").strip(): cs["key"]=str(d["key"]).strip()
            db["clicksend"]=cs
            if "new_code" in d: db["comp_code"]=str(d.get("new_code") or "1989").strip()[:8]
            if "online_url" in d: db["online_url"]=str(d.get("online_url") or "").strip()[:200]
            if "media_url" in d: cs["media_url"]=str(d.get("media_url") or "").strip()[:400]
            if "mms_default" in d: db["comp_mms_default"]=bool(d.get("mms_default"))
            if "amounts" in d and isinstance(d["amounts"],list):
                db["comp_amounts"]=[float(x) for x in d["amounts"] if str(x).replace(".","",1).isdigit()][:8]
            if "expiry_months" in d:
                try: db["comp_expiry_months"]=max(1,min(60,int(d["expiry_months"])))
                except Exception: pass
            save_data(db)
    cs=db.get("clicksend") or {}
    return jsonify({"ok":True,"sms_ready":bool(cs.get("user") and cs.get("key")),
                    "user":cs.get("user",""),"sender":cs.get("sender",""),"has_key":bool(cs.get("key")),
                    "online_url":db.get("online_url",""),
                    "media_url":cs.get("media_url",""),"mms_default":bool(db.get("comp_mms_default")),
                    "amounts":db.get("comp_amounts") or [5,10,15,20,25,50],
                    "expiry_months":db.get("comp_expiry_months",12)})

@app.route("/api/comp_sms_check",methods=["POST"])
def api_comp_sms_check():
    # Validate the ClickSend credentials on their own against the account endpoint — no SMS sent, so
    # this separates "wrong username/key" from anything to do with sender IDs or numbers.
    if not _comp_ok((request.get_json(silent=True) or {}).get("code")):
        return jsonify({"ok":False,"error":"Wrong access code"})
    cs=db.get("clicksend") or {}
    user=(cs.get("user") or "").strip(); key=(cs.get("key") or "").strip()
    if not user or not key: return jsonify({"ok":False,"error":"Nothing saved yet — tap Setup."})
    hint=""
    if "@" in user: hint=" Your username is saved as an email address; ClickSend wants the USERNAME from Developers → API Credentials."
    try:
        req=urllib.request.Request("https://rest.clicksend.com/v3/account",
            headers={"Authorization":"Basic "+base64.b64encode((user+":"+key).encode()).decode()})
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: res=json.loads(r.read().decode())
        d=(res.get("data") or {})
        return jsonify({"ok":True,"account":d.get("username") or d.get("user_email") or "",
                        "balance":d.get("balance"),"currency":d.get("currency",{}).get("currency_code") if isinstance(d.get("currency"),dict) else d.get("currency")})
    except Exception as e:
        body=""
        rd=getattr(e,"read",None)
        if rd:
            try: body=e.read().decode()[:200]
            except Exception: pass
        code=getattr(e,"code",None)
        msg=("HTTP %s "%code if code else "")+(body or str(e)[:160])
        return jsonify({"ok":False,"error":msg+hint,"used_username":user})

@app.route("/api/comp_sms_test",methods=["POST"])
def api_comp_sms_test():
    # Prove the SMS credentials on their own — no gift card burned while getting ClickSend right.
    d=request.get_json(silent=True) or {}
    if not _comp_ok(d.get("code")): return jsonify({"ok":False,"error":"Wrong access code"})
    to=str(d.get("phone","")).strip()
    if len(re.sub(r"\D","",to))<8: return jsonify({"ok":False,"error":"Enter a mobile number to test with"})
    ok,err=_clicksend_sms(to,"Test message from the kitchen dashboard — SMS is working.")
    return jsonify({"ok":bool(ok),"error":err or ""})

@app.route("/api/comp_verify")
def api_comp_verify():
    # Look a voucher up in Square and report its real state + balance, so a code can be checked
    # without walking to the till.
    gan="".join(ch for ch in (request.args.get("gan") or "") if ch.isdigit())   # tolerate grouped input
    if not gan: return jsonify({"ok":False,"error":"no code given"})
    hdr=_sq_headers()
    if not hdr: return jsonify({"ok":False,"error":"Square not configured"})
    try:
        req=urllib.request.Request(SQUARE_BASE+"/v2/gift-cards/from-gan",
            data=json.dumps({"gan":gan}).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: res=json.loads(r.read().decode())
        if res.get("errors"): return jsonify({"ok":False,"error":res["errors"][0].get("detail") or "not found"})
        gc=res.get("gift_card") or {}
        bal=(gc.get("balance_money") or {}).get("amount")
        return jsonify({"ok":True,"state":gc.get("state"),"balance":(bal/100.0 if bal is not None else None),
                        "currency":(gc.get("balance_money") or {}).get("currency"),"created_at":gc.get("created_at")})
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: return jsonify({"ok":False,"error":e.read().decode()[:200]})
            except Exception: pass
        return jsonify({"ok":False,"error":str(e)[:180]})

@app.route("/api/comp_check",methods=["POST"])
def api_comp_check():
    code=str((request.get_json(silent=True) or {}).get("code","")).strip()
    return jsonify({"ok":_comp_ok(code)})

def _sq_gift_balance(gan):
    """Look one code up in Square → (state, balance_dollars, error)."""
    hdr=_sq_headers()
    if not hdr: return None,None,"Square not configured"
    try:
        req=urllib.request.Request(SQUARE_BASE+"/v2/gift-cards/from-gan",
            data=json.dumps({"gan":gan}).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: res=json.loads(r.read().decode())
        if res.get("errors"): return None,None,(res["errors"][0].get("detail") or "not found")
        gc=res.get("gift_card") or {}
        amt=(gc.get("balance_money") or {}).get("amount")
        return gc.get("state"),(amt/100.0 if amt is not None else None),None
    except Exception as e:
        return None,None,str(e)[:120]

@app.route("/api/comp_refresh",methods=["POST"])
def api_comp_refresh():
    # Ask Square for the current state of recent vouchers and cache it on each log entry, so the
    # dashboard can show what's been used without a call per page load.
    if not _comp_ok((request.get_json(silent=True) or {}).get("code")):
        return jsonify({"ok":False,"error":"Wrong access code"})
    log=list(db.get("comp_log",[]) or [])
    checked=0
    for e in log[-40:]:                                   # bounded so this can't hang on a long history
        gan=e.get("gan")
        if not gan: continue
        st,bal,err=_sq_gift_balance(gan)
        if err: e["check_err"]=err; continue
        e["state"]=st; e["balance"]=bal; e["checked_at"]=int(time.time()*1000); e.pop("check_err",None)
        checked+=1
    with data_lock:
        db["comp_log"]=log; save_data(db)
    return jsonify({"ok":True,"checked":checked,"vouchers":log[-200:]})

def _is_admin_pin(pin):
    st=_pin_owner(pin,("admin",))
    return (st.get("name") or "Admin") if st else None

@app.route("/api/comp_remove",methods=["POST"])
def api_comp_remove():
    d=request.get_json(silent=True) or {}
    if not _comp_ok(d.get("code")): return jsonify({"ok":False,"error":"Comp locked"})
    admin=_is_admin_pin(d.get("staff_pin"))
    if not admin: return jsonify({"ok":False,"error":"Admin PIN required to remove a voucher"})
    try: ts=int(d.get("ts") or 0)
    except (TypeError,ValueError): ts=0
    with data_lock:
        log=db.get("comp_log") or []
        gone=[x for x in log if x.get("ts")==ts]
        db["comp_log"]=[x for x in log if x.get("ts")!=ts]; save_data(db)
    # note: this removes it from the dashboard log only — the Square gift card itself is not voided here
    return jsonify({"ok":True,"removed":len(gone),"by":admin})

@app.route("/api/comp_log")
def api_comp_log():
    log=(db.get("comp_log",[]) or [])[-200:]
    now=datetime.now(); today=now.strftime("%Y-%m-%d"); month=now.strftime("%Y-%m")
    def day(e): return datetime.fromtimestamp((e.get("ts") or 0)/1000).strftime("%Y-%m-%d")
    issued_today=sum(e.get("amount",0) or 0 for e in log if day(e)==today)
    issued_month=sum(e.get("amount",0) or 0 for e in log if day(e).startswith(month))
    # money still sitting on vouchers we've checked — the real outstanding liability
    known=[e for e in log if e.get("balance") is not None]
    outstanding=sum(e.get("balance") or 0 for e in known)
    redeemed=sum(1 for e in known if (e.get("balance") or 0)<=0)
    return jsonify({"ok":True,"vouchers":log,
                    "summary":{"count":len(log),"today":round(issued_today,2),"month":round(issued_month,2),
                               "outstanding":round(outstanding,2),"redeemed":redeemed,"checked":len(known)}})

def _comp_gsm(s):
    # Straight quotes/dashes only: one curly apostrophe flips SMS to UCS-2, where a segment is 70
    # characters instead of 160 — i.e. it silently doubles the cost of every message.
    for a,b in (("\u2019","'"),("\u2018","'"),("\u201c",'"'),("\u201d",'"'),
                ("\u2014","-"),("\u2013","-"),("\u2026","...")):
        s=s.replace(a,b)
    return s

# Opening lines. The old set led with the shop name and price and only THEN said "Hi Sarah!" —
# the greeting arrived after the pitch, which reads like spam. These greet first and say it in one
# natural sentence. Two variants each: with and without a customer name.
_COMP_LINES={
 "sorry":  ("Hi %(n)s, sorry about that - here's $%(a)s credit at %(s)s.",
            "Sorry about that - here's $%(a)s credit at %(s)s."),
 "thanks": ("Hi %(n)s, thank you! Here's $%(a)s credit at %(s)s.",
            "Thank you! Here's $%(a)s credit at %(s)s."),
 "gift":   ("Hi %(n)s, here's $%(a)s credit at %(s)s - enjoy!",
            "Here's $%(a)s credit at %(s)s - enjoy!"),
 "loyal":  ("Hi %(n)s, thanks for being a regular - $%(a)s credit at %(s)s.",
            "Thanks for being a regular - $%(a)s credit at %(s)s."),
}
def _comp_short():
    """Short shop name for inside the sentence — the URL already spells the full one out, and the
       long form is what pushed these texts over 160 characters (= double the send cost)."""
    s=(db.get("shop_short") or "").strip()
    if s: return s
    full=(db.get("shop_name") or "Bruno's Chicken Shop").strip()
    return full.split(" ")[0] or full

_GSM7=set("@\u00a3$\u00a5\u00e8\u00e9\u00f9\u00ec\u00f2\u00c7\n\u00d8\u00f8\r\u00c5\u00e5\u0394_\u03a6\u0393\u039b\u03a9\u03a0\u03a8\u03a3\u0398\u039e\u00c6\u00e6\u00df\u00c9 !\"#\u00a4%&'()*+,-./0123456789:;<=>?"
            "\u00a1ABCDEFGHIJKLMNOPQRSTUVWXYZ\u00c4\u00d6\u00d1\u00dc\u00a7\u00bfabcdefghijklmnopqrstuvwxyz\u00e4\u00f6\u00f1\u00fc\u00e0")
def _comp_segments(msg):
    """How many SMS this text costs. GSM-7 = 160 chars (153 when concatenated); anything outside the
       GSM alphabet forces UCS-2 = 70 (67 concatenated). Staff see the cost before they send."""
    s=str(msg or "")
    gsm=all(ch in _GSM7 for ch in s)
    single,multi=(160,153) if gsm else (70,67)
    n=len(s)
    segs=1 if n<=single else -(-n//multi)
    return {"chars":n,"segments":segs,"encoding":("GSM-7" if gsm else "Unicode")}

def _comp_gan_fmt(gan):
    """16 digits in one run is unreadable off a phone screen — group in 4s. Display/SMS only;
       every lookup strips back to digits so a grouped code still verifies."""
    d="".join(ch for ch in str(gan or "") if ch.isdigit())
    return " ".join(d[i:i+4] for i in range(0,len(d),4)) if len(d)>=8 else str(gan or "")

def _comp_message(amt,gan,expiry,name="",mtype="sorry",custom=""):
    """The customer-facing voucher text. Shared by send and resend so they can never drift apart."""
    amt_s=("%.2f"%float(amt)).rstrip("0").rstrip(".")
    first=_comp_gsm((str(name or "").split(" ")[0]).strip())
    shop=_comp_gsm(_comp_short())
    if str(mtype).lower()=="custom" and custom:
        opener=_comp_gsm(custom)
        if first: opener="Hi %s! %s"%(first,opener)
    else:
        pair=_COMP_LINES.get(str(mtype).lower()) or _COMP_LINES["sorry"]
        tpl=pair[0] if first else pair[1]
        opener=_comp_gsm(tpl%{"n":first,"a":amt_s,"s":shop})
    msg=opener+"\n\nCODE %s\n\n"%_comp_gan_fmt(gan)
    # scheme and trailing slash trimmed: phones still auto-link it, and those 8 characters are the
    # difference between one SMS segment and two
    url=re.sub(r"^https?://","",(db.get("online_url") or "").strip()).rstrip("/")
    msg+=("Use at %s\n"%url) if url else "Use in store or at online checkout.\n"
    return msg+"Valid to %s"%expiry

def _comp_deliver(phone,msg,want_mms):
    """Send it. Always falls back to plain SMS — a customer must never lose their credit over a picture.
       Returns (sent, error, via)."""
    shop=(db.get("shop_name") or "Bruno's Chicken Shop")
    media=((db.get("clicksend") or {}).get("media_url") or "").strip()
    if want_mms and media:
        ok,err=_clicksend_mms(phone,(shop[:20] or "Voucher"),msg,media)
        if ok: return True,None,"mms"
        ok2,err2=_clicksend_sms(phone,msg)
        if ok2: return True,("MMS failed (%s) - sent as a normal text instead"%err),"sms"
        return False,(err or err2),"mms"
    ok,err=_clicksend_sms(phone,msg)
    return ok,err,"sms"

@app.route("/api/comp_resend",methods=["POST"])
def api_comp_resend():
    """Re-send an existing voucher — same code, optionally to a corrected number."""
    d=request.get_json(silent=True) or {}
    if not _comp_ok(d.get("code")): return jsonify({"ok":False,"error":"Wrong access code"})
    ts=d.get("ts"); gan=str(d.get("gan","")).strip()
    log=list(db.get("comp_log",[]) or [])
    v=next((e for e in log if (ts and e.get("ts")==ts) or (gan and e.get("gan")==gan)),None)
    if not v: return jsonify({"ok":False,"error":"Couldn't find that voucher"})
    phone=str(d.get("phone","")).strip() or str(v.get("phone","")).strip()
    if len(re.sub(r"\D","",phone))<8: return jsonify({"ok":False,"error":"Enter a valid mobile number"})
    msg=_comp_message(v.get("amount",0),v.get("gan"),v.get("expiry",""),v.get("name",""),
                      v.get("msg_type","sorry"),v.get("custom_line",""))
    want_mms=bool(d.get("mms")) if ("mms" in d) else bool(db.get("comp_mms_default"))
    sent,err,via=_comp_deliver(phone,msg,want_mms)
    with data_lock:
        v["phone"]=phone                                  # a corrected number replaces the old one
        v["sms"]=bool(sent); v["sms_err"]=(err or ""); v["via"]=via
        v["resent"]=int(v.get("resent",0))+1; v["resent_at"]=int(time.time()*1000)
        db["comp_log"]=log; save_data(db)
    return jsonify({"ok":bool(sent),"error":("" if sent else (err or "send failed")),
                    "note":(err or ""),"via":via,"phone":phone})

@app.route("/api/comp_preview",methods=["POST"])
def api_comp_preview():
    # Builds the REAL customer text (same _comp_message as send/resend) with a placeholder code, so the
    # iPhone preview can never drift from what actually gets sent. Creates nothing, sends nothing.
    d=request.get_json(silent=True) or {}
    if not _comp_ok(d.get("code")): return jsonify({"ok":False,"error":"Wrong access code"})
    try: amt=float(d.get("amount") or 0)
    except (TypeError,ValueError): amt=0.0
    months=int(d.get("expiry_months") or db.get("comp_expiry_months",12) or 12)
    expiry=(datetime.now()+timedelta(days=30*months)).strftime("%d %b %Y")
    msg=_comp_message(amt,"0000000000000000",expiry,d.get("name",""),d.get("mtype","sorry"),d.get("custom",""))
    return jsonify({"ok":True,"message":msg,"expiry":expiry,"sms":_comp_segments(msg)})

@app.route("/api/comp_send",methods=["POST"])
def api_comp_send():
    d=request.get_json(silent=True) or {}
    if not _comp_ok(d.get("code")): return jsonify({"ok":False,"error":"Wrong access code"})
    staff=_comp_staff(str(d.get("staff_pin","")).strip())
    if not staff: return jsonify({"ok":False,"error":"That PIN doesn't match a staff member"})
    try: amt=round(float(d.get("amount",0)),2)
    except (TypeError,ValueError): amt=0
    if amt<1 or amt>500: return jsonify({"ok":False,"error":"Amount must be between $1 and $500"})
    phone=str(d.get("phone","")).strip(); name=str(d.get("name","")).strip()[:60]
    reason=str(d.get("reason","")).strip()[:200]
    if len(re.sub(r"\D","",phone))<8: return jsonify({"ok":False,"error":"Enter a valid mobile number"})
    try: months=max(1,min(60,int(d.get("expiry_months",db.get("comp_expiry_months",12)))))
    except Exception: months=12
    gan,gid,err=_sq_gift_card(int(round(amt*100)),str(d.get("currency","AUD")),note="comp "+(name or ""))
    if err or not gan: return jsonify({"ok":False,"error":err or "Square did not return a code"})
    expiry=(datetime.now()+timedelta(days=int(months*30.44))).strftime("%d %b %Y")
    shop=(db.get("shop_name") or "Bruno's Chicken Shop")
    mtype=str(d.get("msg_type","sorry")).strip().lower()
    custom=str(d.get("custom_line","")).strip()[:80]
    msg=_comp_message(amt,gan,expiry,name,mtype,custom)
    want_mms=bool(d.get("mms")) if ("mms" in d) else bool(db.get("comp_mms_default"))
    sent,serr,via=_comp_deliver(phone,msg,want_mms)
    entry={"ts":int(time.time()*1000),"amount":amt,"gan":gan,"gift_card_id":gid,
           "name":name,"phone":phone,"reason":reason,"staff":staff,
           "expiry":expiry,"expiry_months":months,"sms":bool(sent),"sms_err":(serr or ""),"via":via,
           "msg_type":mtype,"custom_line":custom}
    with data_lock:
        log=db.setdefault("comp_log",[]); log.append(entry); db["comp_log"]=log[-500:]; save_data(db)
    return jsonify({"ok":True,"gan":gan,"expiry":expiry,"sms":bool(sent),
                    "note":("" if sent else ("Voucher created, but the text didn't send: "+(serr or "unknown")+" — read the code to them.")),
                    "entry":entry})

@app.route("/api/rotcam_local")
def api_rotcam_local():
    return jsonify({"ok":True,"status":ROTLOCAL,"today":_rl_today(),"log":(db.get("rotcam_visit_log",[]) or [])[-120:]})
@app.route("/api/rotcam_local_shot/<name>")
def api_rotcam_local_shot(name):
    if not re.fullmatch(r"\d+\.jpg",name or ""): return jsonify({"ok":False}),404
    p=os.path.join(_RL_SHOTS,name)
    if not os.path.exists(p): return jsonify({"ok":False}),404
    return send_file(p,mimetype="image/jpeg")

@app.route("/api/pull_log")
def api_pull_log():
    return jsonify({"ok":True,"pulls":(db.get("pull_log",[]) or [])[-300:]})

_OFFL_CACHE={"at":0,"items":None}
def _offl_stale(): _OFFL_CACHE["at"]=0
@app.route("/api/products_offline")
def api_products_offline():
    # Every tablet polls this once a minute and each call is a full Square catalog scan (~3 s). Share
    # one scan between them for 20 s; any switch on/off clears it so the panel never shows stale state.
    if _OFFL_CACHE["items"] is not None and time.time()-_OFFL_CACHE["at"]<20 and not request.args.get("fresh"):
        items,err=copy.deepcopy(_OFFL_CACHE["items"]),None
    else:
        items,err=_sq_offline_products()
        if not err and items is not None: _OFFL_CACHE.update({"at":time.time(),"items":copy.deepcopy(items)})
    if err: return jsonify({"ok":False,"error":err})
    # Stamp when each product was FIRST seen switched off (server-side so every device agrees, and it survives
    # device reloads). The frontend uses off_since to delay the alarm by the owner's time-of-day rules. Entries
    # for products switched back on are dropped so the next off starts a fresh clock.
    now=int(time.time()*1000)
    with data_lock:
        since=dict(db.get("prodoff_since") or {}); cur=set()
        for it in items:
            pid=str(it.get("id")); cur.add(pid)
            if pid not in since: since[pid]=now
            it["off_since"]=since[pid]
        for k in [k for k in since if k not in cur]: del since[k]
        if since!=(db.get("prodoff_since") or {}): db["prodoff_since"]=since; save_data(db)
    return jsonify({"ok":True,"off":items,"count":len(items),"now":now})
@app.route("/api/sq_tracking_audit",methods=["GET","POST"])
def api_sq_tracking_audit():
    """Find (GET) and heal (POST {fix:true}) items where inventory tracking got left ON — the residue of
    the negative-stock bug. This shop tracks inventory on NOTHING, so any variation with tracking on
    (variation-level or our location override) is damage. GET is read-only; POST rewrites each hit to
    tracking-off and reports per-item results."""
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not hdr or not loc: return jsonify({"ok":False,"error":"Square not configured"})
    fix=bool((request.get_json(silent=True) or {}).get("fix")) if request.method=="POST" else False
    hits=[]; cursor=None
    try:
        for _pg in range(40):
            u=SQUARE_BASE+"/v2/catalog/list?types=ITEM"+(("&cursor="+urllib.parse.quote(cursor)) if cursor else "")
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=25,context=SSL_CTX) as r:
                data=json.loads(r.read().decode())
            for it in data.get("objects") or []:
                iname=((it.get("item_data") or {}).get("name") or "?")
                for v in ((it.get("item_data") or {}).get("variations") or []):
                    vd=v.get("item_variation_data") or {}
                    ov=next((x for x in (vd.get("location_overrides") or []) if x.get("location_id")==loc),{})
                    if vd.get("track_inventory") or ov.get("track_inventory"):
                        # A variation that is SOLD OUT is tracked ON PURPOSE — tracking at zero is what
                        # holds the 86 (proven 8 Aug: untracking clears sold_out). Healing it would
                        # silently put the product back on sale, so leave those alone.
                        if ov.get("sold_out"): continue
                        vn=(vd.get("name") or "").strip()
                        hits.append({"vid":v.get("id"),"name":iname+((" — "+vn) if vn and vn.lower()!="regular" else ""),
                                     "variation_level":bool(vd.get("track_inventory")),"override_level":bool(ov.get("track_inventory"))})
            cursor=data.get("cursor")
            if not cursor: break
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)[:200]})
    allow=[str(a).strip().upper() for a in (db.get("sq_tracking_allow") or ["BRUNOS COTTON CAP","CHOTTO MOTTO"])]
    for h in hits:
        h["allowed"]=any(a in (h.get("name") or "").upper() for a in allow)   # intentionally tracked (retail)
    if not fix:
        return jsonify({"ok":True,"tracking_on":len(hits),"items":hits})
    fixed=0; fails=[]
    for h in [x for x in hits if not x.get("allowed")]:
        try:
            u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(h["vid"])
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
                o=(json.loads(r.read().decode()) or {}).get("object")
            if not o: fails.append({"vid":h["vid"],"err":"read failed"}); continue
            o2=copy.deepcopy(o); vd=o2.get("item_variation_data") or {}
            vd["track_inventory"]=False
            for x in (vd.get("location_overrides") or []):
                if x.get("location_id")==loc: x["track_inventory"]=False
            o2["item_variation_data"]=vd
            body={"idempotency_key":_secrets.token_hex(16),"batches":[{"objects":[o2]}]}
            req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/batch-upsert",data=json.dumps(body).encode(),headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: res=json.loads(r.read().decode())
            if res.get("errors"): fails.append({"vid":h["vid"],"name":h["name"],"err":(res["errors"][0].get("detail") or "")[:140]})
            else: fixed+=1; _SQ_OBJ_CACHE.pop(h["vid"],None)
        except Exception as e:
            fails.append({"vid":h["vid"],"name":h.get("name"),"err":str(e)[:140]})
    return jsonify({"ok":True,"found":len(hits),"fixed":fixed,"failed":fails})

@app.route("/api/sq_addon_dedup",methods=["GET","POST"])
def api_sq_addon_dedup():
    """Find (GET) and clean (POST {fix:true}) duplicate add-ons — modifiers with the SAME name inside
    the same modifier list, the residue of the turn-on-stacks-copies bug (the 6x sweet-potato). Only
    collapses copies that are truly identical (same name AND same price): keeps one, deletes the rest.
    Different-priced same-name modifiers are left alone (could be intentional). GET is read-only."""
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not hdr or not loc: return jsonify({"ok":False,"error":"Square not configured"})
    fix=bool((request.get_json(silent=True) or {}).get("fix")) if request.method=="POST" else False
    groups=[]; cursor=None
    try:
        for _pg in range(50):
            u=SQUARE_BASE+"/v2/catalog/list?types=MODIFIER_LIST"+(("&cursor="+urllib.parse.quote(cursor)) if cursor else "")
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=25,context=SSL_CTX) as r:
                data=json.loads(r.read().decode())
            for ml in data.get("objects") or []:
                mld=ml.get("modifier_list_data") or {}; lname=mld.get("name") or "?"
                by={}
                for m in (mld.get("modifiers") or []):
                    md=m.get("modifier_data") or {}
                    key=((md.get("name") or "?"),((md.get("price_money") or {}).get("amount")))
                    by.setdefault(key,[]).append(m.get("id"))
                for (nm,price),ids in by.items():
                    if len(ids)<2: continue
                    groups.append({"list":lname,"name":nm,"price":price,"copies":len(ids),
                                   "keep":ids[0],"remove":ids[1:]})
            cursor=data.get("cursor")
            if not cursor: break
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)[:200]})
    extra=sum(len(g["remove"]) for g in groups)
    if not fix:
        return jsonify({"ok":True,"dup_names":len(groups),"extra_rows":extra,"groups":groups})
    removed=0; fails=[]
    for g in groups:
        for oid in g["remove"]:
            if _sq_delete_catalog_obj(oid,hdr): removed+=1
            else: fails.append({"list":g["list"],"name":g["name"],"id":oid})
    return jsonify({"ok":True,"dup_names":len(groups),"removed":removed,"failed":fails})

_PSRCH_CACHE={"at":0,"items":[],"building":False}
_PSRCH_LOCK=threading.Lock()
_CATERING_CATS={"SHARE PACKS","CHICKEN & SIDES","PARTY FOOD","BURGERS & SLIDERS","FUNCTION PACKS","KIDS MEALS","EXTRAS"}
def _psrch_build():
    """Rebuild the ITEMS search index from Square (~3 s). One build at a time; callers that find a
    build already running just skip. Add-on copies are GROUPED by normalised name: GREEK SALAD lives
    as 4 modifier objects (one per pack menu) but it is ONE add-on to staff, and switching any copy
    off already switches every copy off (cascade) — so it is one row, not four (20 Oct audit)."""
    if not _PSRCH_LOCK.acquire(blocking=False): return False
    _PSRCH_CACHE["building"]=True
    try:
        cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip(); hdr=_sq_headers()
        if not hdr or not loc: return False
        # the catering menu's category ids, so results can be tagged/filtered
        catering_ids={o.get("id") for o in _sq_catalog_list("CATEGORY")
                      if (o.get("category_data") or {}).get("name") in _CATERING_CATS}
        items=[]
        for obj in _sq_catalog_list("ITEM"):
            idata=obj.get("item_data") or {}
            if idata.get("is_archived"): continue
            vs=[];off=False
            for v in idata.get("variations",[]) or []:
                vd=v.get("item_variation_data") or {}
                voff=any(ov.get("location_id")==loc and ov.get("sold_out") for ov in (vd.get("location_overrides") or []))
                vs.append({"id":v.get("id"),"name":vd.get("name") or "","off":voff})
                if voff: off=True
            catering=any(c.get("id") in catering_ids for c in (idata.get("categories") or []))
            if vs: items.append({"name":idata.get("name") or "?","ids":[x["id"] for x in vs],
                                 "sizes":[x["name"] for x in vs if (x["name"] or "").lower() not in ("","regular")],
                                 "vars":vs,"off":off,"catering":catering,
                                 "combo":idata.get("product_type")=="COMBO" or bool(idata.get("combo_type_details"))})
        groups={}
        for obj in _sq_catalog_list("MODIFIER"):
            md=obj.get("modifier_data") or {}; nm=md.get("name") or "?"
            g=groups.setdefault(_norm_name(nm) or nm,{"name":nm,"ids":[],"sizes":["ADD-ON"],"off":False,"kind":"modifier"})
            g["ids"].append(obj.get("id"))
            if any(ov.get("location_id")==loc and ov.get("sold_out") for ov in (md.get("location_overrides") or [])): g["off"]=True
        for g in groups.values():
            g["copies"]=len(g["ids"])
            items.append(g)
        _PSRCH_CACHE.update({"at":time.time(),"items":items})
        return True
    except Exception as e:
        print("psrch_build:",str(e)[:160]); return False
    finally:
        _PSRCH_CACHE["building"]=False
        _PSRCH_LOCK.release()
def _psrch_stale():
    """Mark the search index out of date. The next search still answers instantly from the old index
    and a fresh one builds in the background — no more 3-second 'Searching…' after every switch."""
    _PSRCH_CACHE["at"]=0
@app.route("/api/product_search")
def api_product_search():
    """Search the whole Square catalog by name so staff can 86 a product FROM the dash.
    Returns item groups: {name, ids:[variation ids], sizes:[names], off:bool-any-off}."""
    q=(request.args.get("q") or "").strip().lower()
    if len(q)<2: return jsonify({"ok":True,"items":[]})
    # scope: "retail" (default) hides the catering menu so 86-ing a busy-service item doesn't also
    # switch off its catering twin; "both" searches everything.
    scope=(request.args.get("scope") or "retail").strip().lower()
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not _sq_headers() or not loc: return jsonify({"ok":False,"error":"Square not configured"})
    if not _PSRCH_CACHE["items"]:
        _psrch_build()                                   # very first search: nothing to serve yet, wait for it
        if not _PSRCH_CACHE["items"]: return jsonify({"ok":False,"error":"couldn't load the menu from Square - try again"})
    elif time.time()-_PSRCH_CACHE["at"]>180 and not _PSRCH_CACHE["building"]:
        threading.Thread(target=_psrch_build,daemon=True).start()   # serve the current index, refresh behind it
    bench={_norm_name(b.get("name")) for b in (db.get("mod_86_bin") or {}).values()}
    hits=[]
    for it in _PSRCH_CACHE["items"]:
        if q not in it["name"].lower(): continue
        if it.get("kind")=="modifier" and _norm_name(it["name"]) in bench:
            continue                                     # switched off from the dash — it's in the OFF list already
        hits.append(it)
    n_catering=sum(1 for it in hits if it.get("catering"))
    if scope!="both": hits=[it for it in hits if not it.get("catering")]
    hits.sort(key=lambda it:(it.get("kind")=="modifier",not it["name"].lower().startswith(q)))   # items first, best match first
    return jsonify({"ok":True,"items":hits[:30],"scope":scope,"hidden_catering":(n_catering if scope!="both" else 0)})

@app.route("/api/product_index")
def api_product_index():
    """The whole search index in one go, so the ITEMS panel searches on the tablet with no server trip per letter
    (Marcel 9 Nov: search too laggy). Add-ons switched off from the dash are deleted from Square and live in
    mod_86_bin, so they are added back here as off rows."""
    if not _PSRCH_CACHE["items"]: _psrch_build()
    elif time.time()-_PSRCH_CACHE["at"]>180 and not _PSRCH_CACHE["building"]:
        threading.Thread(target=_psrch_build,daemon=True).start()
    if not _PSRCH_CACHE["items"]: return jsonify({"ok":False,"error":"couldn't load the menu from Square - try again"})
    binned={}
    for bid,b in (db.get("mod_86_bin") or {}).items():
        g=binned.setdefault(_norm_name(b.get("name")),{"name":b.get("name") or "?","ids":[],"sizes":["ADD-ON"],"off":True,"kind":"modifier"})
        g["ids"].append(bid)
    for g in binned.values(): g["copies"]=len(g["ids"])
    items=[it for it in _PSRCH_CACHE["items"] if not (it.get("kind")=="modifier" and _norm_name(it["name"]) in binned)]
    return jsonify({"ok":True,"items":items+list(binned.values())})

# ── PRODUCTS page (13 Nov 2026, TEST next to ITEMS) — the Items switch laid out like the Square POS ──
# Sections = the BRUNOS MENU menu groups in the POS nav order; tiles = their items in menu order with the
# item photo. On/off state + switching reuse /api/product_index and /api/product_job (the ITEMS machinery).
_POSMENU_ORDER=["CHICKEN & PACKS","SIDES & SNACKS","BURGERS","SALADS & BAKED DISHES","KIDS MEALS","DRINKS","DESSERT",
                "MERCH & RETAIL","MONDAY SPECIALS","TUESDAY SPECIALS","WEDNESDAY SPECIALS","SUNDAY SPECIALS"]
_POSMENU_CACHE={"at":0,"data":None}
@app.route("/api/pos_menu")
def api_pos_menu():
    if _POSMENU_CACHE["data"] and time.time()-_POSMENU_CACHE["at"]<600 and not request.args.get("fresh"):
        return jsonify(_POSMENU_CACHE["data"])
    if not _sq_headers(): return jsonify({"ok":False,"error":"Square not configured"})
    objs=_sq_catalog_list("ITEM,CATEGORY,IMAGE,MODIFIER_LIST")
    if not objs: return jsonify({"ok":False,"error":"couldn't load the menu from Square - try again"})
    cats={o["id"]:o for o in objs if o.get("type")=="CATEGORY"}
    imgs={o["id"]:(o.get("image_data") or {}).get("url") for o in objs if o.get("type")=="IMAGE"}
    items={o["id"]:o for o in objs if o.get("type")=="ITEM"}
    mlists={o["id"]:o for o in objs if o.get("type")=="MODIFIER_LIST"}
    menu_id=next((c["id"] for c in cats.values() if (c.get("category_data") or {}).get("name")=="BRUNOS MENU"
                  and (c.get("category_data") or {}).get("category_type")=="MENU_CATEGORY"),None)
    groups={}
    for c in cats.values():
        cd=c.get("category_data") or {}
        if menu_id and (cd.get("parent_category") or {}).get("id")==menu_id: groups[cd.get("name")]=c["id"]
    v2i={v.get("id"):o["id"] for o in items.values() for v in ((o.get("item_data") or {}).get("variations") or [])}
    def _nm(iid): return ((items.get(iid) or {}).get("item_data") or {}).get("name") or ""
    secs=[]
    for sname in _POSMENU_ORDER+sorted(k for k in groups if k not in _POSMENU_ORDER):
        cid=groups.get(sname)
        if not cid: continue
        rows=[]
        for o in items.values():
            d=o.get("item_data") or {}
            if d.get("is_archived"): continue
            ent=next((c for c in (d.get("categories") or []) if c.get("id")==cid),None)
            if not ent: continue
            combo=d.get("product_type")=="COMBO" or bool(d.get("combo_type_details"))
            parts=[]
            if combo:
                for s in ((d.get("combo_type_details") or {}).get("slots") or []):
                    ids=list(s.get("item_ids") or [])+[v2i.get(v) for v in (s.get("item_variation_ids") or [])]
                    parts.append({"slot":s.get("name") or "","items":sorted({_nm(i) for i in ids if i and _nm(i)})})
            u=imgs.get((d.get("image_ids") or [None])[0]) or ""
            mods=[]                                         # the item's own modifier lists + options (13 Nov)
            for mi in (d.get("modifier_list_info") or []):
                if mi.get("enabled") is False: continue
                ml=(mlists.get(mi.get("modifier_list_id")) or {}).get("modifier_list_data") or {}
                opts=[(m.get("modifier_data") or {}).get("name") for m in (ml.get("modifiers") or []) if (m.get("modifier_data") or {}).get("name")]
                if opts: mods.append({"list":ml.get("name") or "Options","opts":opts})
            rows.append({"id":o["id"],"name":d.get("name") or "?","ord":ent.get("ordinal") or 0,"combo":combo,"parts":parts,"mods":mods,
                         "img":("/api/pos_img?u="+urllib.parse.quote(u,safe="")) if u else ""})
        rows.sort(key=lambda r:r["ord"])
        secs.append({"name":sname,"items":rows})
    # which packs use each variation, so a pack-only copy can be labelled "In Tender Box" / "In chicken packs"
    uses={}
    for o in items.values():
        d=o.get("item_data") or {}
        if d.get("is_archived") or not d.get("combo_type_details"): continue
        for s in (d["combo_type_details"].get("slots") or []):
            vids=list(s.get("item_variation_ids") or [])
            for iid in s.get("item_ids") or []:
                vids+=[v.get("id") for v in (((items.get(iid) or {}).get("item_data") or {}).get("variations") or [])]
            for v in vids:
                if v: uses.setdefault(v,set()).add(d.get("name") or "?")
    # a photo for every pack part (Marcel 13 Nov): its own photo, else any same-name item's photo
    pimg={}
    for o in items.values():
        d=o.get("item_data") or {}; u=imgs.get((d.get("image_ids") or [None])[0])
        if u and not d.get("is_archived"): pimg.setdefault((d.get("name") or "").strip().upper(),u)
    need={n for sct in secs for r in sct["items"] for pt in r["parts"] for n in pt["items"]}
    part_imgs={n:"/api/pos_img?u="+urllib.parse.quote(pimg[n.strip().upper()],safe="") for n in need if n.strip().upper() in pimg}
    data={"ok":True,"sections":secs,"uses":{k:sorted(v) for k,v in uses.items()},"part_imgs":part_imgs,"at":int(time.time()*1000)}
    _POSMENU_CACHE.update({"at":time.time(),"data":data})
    return jsonify(data)

_POSLIM_CACHE={"at":0,"data":None}
@app.route("/api/pos_limits")
def api_pos_limits():
    """Items with a stock limit (Square inventory tracking on, e.g. 'Set stock' on the POS) and how many are
    left — shown at the bottom of the PRODUCTS page (Marcel 13 Nov). Sold-out ones are in the OFF list instead."""
    if _POSLIM_CACHE["data"] and time.time()-_POSLIM_CACHE["at"]<45: return jsonify(_POSLIM_CACHE["data"])
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip(); hdr=_sq_headers()
    if not hdr or not loc: return jsonify({"ok":False,"error":"Square not configured"})
    tr={}
    for o in _sq_catalog_list("ITEM"):
        d=o.get("item_data") or {}
        if d.get("is_archived"): continue
        for v in d.get("variations") or []:
            vd=v.get("item_variation_data") or {}
            ov=next((x for x in (vd.get("location_overrides") or []) if x.get("location_id")==loc),{})
            if (vd.get("track_inventory") or ov.get("track_inventory")) and not ov.get("sold_out"):
                vn=(vd.get("name") or "").strip()
                tr[v.get("id")]=d.get("name","?")+((" "+vn) if vn and vn.lower()!="regular" else "")
    out=[]
    ids=list(tr)
    try:
        for k in range(0,len(ids),500):
            req=urllib.request.Request(SQUARE_BASE+"/v2/inventory/counts/batch-retrieve",headers=hdr,
                data=json.dumps({"catalog_object_ids":ids[k:k+500],"location_ids":[loc],"states":["IN_STOCK"]}).encode())
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: res=json.loads(r.read().decode())
            for c in res.get("counts") or []:
                try: q=float(c.get("quantity") or 0)
                except Exception: q=0
                out.append({"id":c.get("catalog_object_id"),"name":tr.get(c.get("catalog_object_id"),"?"),"left":int(q) if q==int(q) else q})
        seen={x["id"] for x in out}
        out+=[{"id":i,"name":n,"left":0} for i,n in tr.items() if i not in seen]
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)[:160]})
    data={"ok":True,"limits":sorted(out,key=lambda x:x["name"])}
    _POSLIM_CACHE.update({"at":time.time(),"data":data})
    return jsonify(data)

_POSIMG_DIR=os.path.join(BASE_DIR,"pos_img_cache")
@app.route("/api/pos_img")
def api_pos_img():
    # Square's item photos are ~1500 px originals; 80+ of them made the PRODUCTS page heavy on the tablets.
    # Fetch once, shrink to 360 px, keep on disk. Only Square's own image host is allowed.
    u=request.args.get("u") or ""
    if not re.match(r"^https://items-images-production\.s3\.[a-z0-9-]+\.amazonaws\.com/",u): return ("bad image",400)
    fn=os.path.join(_POSIMG_DIR,hashlib.sha1(u.encode()).hexdigest()+".jpg")
    if not os.path.exists(fn):
        try:
            from PIL import Image; import io
            with urllib.request.urlopen(u,timeout=20,context=SSL_CTX) as r: raw=r.read()
            im=Image.open(io.BytesIO(raw)).convert("RGB"); im.thumbnail((360,360))
            os.makedirs(_POSIMG_DIR,exist_ok=True); tmp=fn+".tmp"; im.save(tmp,"JPEG",quality=78); os.replace(tmp,fn)
        except Exception as e:
            return redirect(u)                                          # fall back to the original
    resp=send_file(fn,mimetype="image/jpeg"); resp.headers["Cache-Control"]="public, max-age=604800"; return resp

def _sq_disable_variation(vid):
    """Mark one item-variation SOLD OUT at this location (86 it) — the reverse of enable.
    Variations honour this write (modifiers do not — those stay POS-only for switching OFF)."""
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip(); hdr=_sq_headers()
    if not hdr or not loc: return False,"Square not configured"
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid)
        with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
            obj=(json.loads(r.read().decode()) or {}).get("object")
    except Exception as e:
        return False,"couldn't read this product from Square: "+str(e)[:120]
    if not obj or obj.get("type")!="ITEM_VARIATION": return False,"not an item variation"
    o2=copy.deepcopy(obj); vd=o2.get("item_variation_data") or {}
    ovs=vd.setdefault("location_overrides",[])
    ov=next((x for x in ovs if x.get("location_id")==loc),None)
    if ov is None: ov={"location_id":loc};ovs.append(ov)
    if ov.get("sold_out"): return True,None                      # already off
    # (A plain sold_out=true write used to be tried first. Square silently ignores it — proven 3 Aug and
    # 8 Aug — so it only cost 3 round trips per size. Straight to the zero-count route now.)
    # live check of the sold-out flag (used while waiting for Square to apply the auto-86)
    def _is_off():
        try:
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
                chk=(json.loads(r.read().decode()) or {}).get("object") or {}
            return any(x.get("location_id")==loc and x.get("sold_out")
                       for x in (chk.get("item_variation_data") or {}).get("location_overrides") or [])
        except Exception: return None
    # Square guards sold_out=true against API writes (clear-only, verified live 3 Aug 2026). The one
    # sanctioned road: switch the variation to inventory tracking and count it to ZERO — Square then
    # marks it sold out ITSELF (the exact mechanics of the old negative-stock bug, now used on purpose).
    # Turn-on already reverses this fully: clears sold-out AND verifiably untracks (see bug #12 fix).
    import uuid as _uu
    try:
        o3=copy.deepcopy(obj); vd3=o3.get("item_variation_data") or {}
        ovs3=vd3.setdefault("location_overrides",[])
        ov3=next((x for x in ovs3 if x.get("location_id")==loc),None)
        if ov3 is None: ov3={"location_id":loc};ovs3.append(ov3)
        ov3["track_inventory"]=True
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object",
            data=json.dumps({"idempotency_key":str(_uu.uuid4()),"object":o3}).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r:
            if (json.loads(r.read().decode()) or {}).get("errors"): return False,"couldn't arm stock tracking"
        body={"idempotency_key":str(_uu.uuid4()),"changes":[{"type":"PHYSICAL_COUNT","physical_count":{
              "catalog_object_id":vid,"state":"IN_STOCK","location_id":loc,"quantity":"0",
              "occurred_at":datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")}}]}
        req=urllib.request.Request(SQUARE_BASE+"/v2/inventory/changes/batch-create",data=json.dumps(body).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r:
            if (json.loads(r.read().decode()) or {}).get("errors"): return False,"couldn't zero the stock count"
        # Square applies the auto-86 asynchronously and is NOT quick about it. On 6 Aug 2026 four
        # sweet-potato sizes came back "failed" here, then Square 86'd them by itself minutes later —
        # meanwhile they sat TRACKED at a count of 1, i.e. one sale from a real sell-out. Whatever
        # happens, tracking must not be left armed, so the wait now finishes in the background and
        # always untracks at the end (sold_out survives untracking — verified live).
        for _ in range(10):
            time.sleep(1.2)
            if _is_off():
                # DO NOT untrack here. Proven live 8 Aug: clearing track_inventory also clears
                # sold_out, silently un-86ing the item. Tracking stays armed at ZERO, which is the
                # state that HOLDS the sold-out. Turn-on clears both (see _sq_enable_variation).
                return True,None
        threading.Thread(target=_sq_disable_watch,args=(vid,loc,hdr,u),daemon=True).start()
        return False,"PENDING: Square is still greying this out — it usually lands within a minute, no need to tap again."
    except Exception as e:
        try: _sq_untrack(vid)          # never leave tracking armed behind a crash
        except Exception: pass
        return False,str(e)[:140]

def _sq_untrack(vid):
    """Turn inventory tracking back off on one variation. The shop tracks nothing (bar the two retail
    allowlist items), so tracking is only ever a means to an end here — never a state to leave behind."""
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not hdr or not loc: return False
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid)
        with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
            o=(json.loads(r.read().decode()) or {}).get("object")
        if not o: return False
        o2=copy.deepcopy(o); vd=o2.get("item_variation_data") or {}
        if not vd.get("track_inventory") and not any(x.get("location_id")==loc and x.get("track_inventory")
                                                     for x in (vd.get("location_overrides") or [])):
            return True                                        # already clean
        vd["track_inventory"]=False
        for x in (vd.get("location_overrides") or []):
            if x.get("location_id")==loc: x["track_inventory"]=False
        o2["item_variation_data"]=vd
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object",
            data=json.dumps({"idempotency_key":_secrets.token_hex(16),"object":o2}).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r:
            if (json.loads(r.read().decode()) or {}).get("errors"): return False
        _SQ_OBJ_CACHE.pop(vid,None); return True
    except Exception as e:
        print("sq_untrack %s: %s"%(vid,e)); return False

def _sq_disable_watch(vid,loc,hdr,u):
    """Keep watching a slow auto-86 for up to ~2 min, then untrack whichever way it went."""
    def _off():
        try:
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
                chk=(json.loads(r.read().decode()) or {}).get("object") or {}
            return any(x.get("location_id")==loc and x.get("sold_out")
                       for x in (chk.get("item_variation_data") or {}).get("location_overrides") or [])
        except Exception: return False
    got=False
    for _ in range(24):
        time.sleep(5)
        if _off(): got=True; break
    # Only untrack when the 86 never landed. Tracking at ZERO is what HOLDS a sold-out (untracking
    # clears sold_out — proven 8 Aug), so untracking a successful 86 put the item straight back on
    # sale (20 Oct audit: "turned off all sizes but it didn't stick"). Turn-on clears both later.
    if not got: _sq_untrack(vid)
    print("sq_disable_watch %s: %s"%(vid,"sold out, tracking kept at zero to hold it" if got
          else "NEVER went sold out - tracking cleared, item still on sale"))

def _sq_disable_modifier(vid):
    """86 an add-on from the dash — the only way Square permits: archive its full definition in OUR
    data, then DELETE it from the catalog (drops off POS + online instantly). Turn-on recreates it
    from the archive. sold_out writes are API-guarded and location-presence can't go to zero
    locations (both proven no-ops live, 3 Aug 2026); create + delete are the proven primitives."""
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip(); hdr=_sq_headers()
    if not hdr or not loc: return False,"Square not configured"
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid)
        with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
            obj=(json.loads(r.read().decode()) or {}).get("object")
    except Exception as e:
        return False,"couldn't read this add-on from Square: "+str(e)[:120]
    if not obj or obj.get("type")!="MODIFIER": return False,"not an add-on"
    md=obj.get("modifier_data") or {}
    with data_lock:
        bin_=db.setdefault("mod_86_bin",{})
        bin_[vid]={"obj":obj,"name":md.get("name") or "?","list_id":md.get("modifier_list_id"),
                   "children":_sq_mod_children(vid,hdr) or [],"at":int(time.time()*1000)}
        save_data(db)                       # archive FIRST — the delete only happens once this is on disk
    try:
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid),headers=hdr,method="DELETE")
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: r.read()
    except Exception as e:
        with data_lock: db.get("mod_86_bin",{}).pop(vid,None); save_data(db)
        return False,"Square refused the delete: "+str(e)[:120]
    _SQ_OBJ_CACHE.pop(vid,None)
    _sq_dedup_mod_list(md.get("modifier_list_id"),md.get("name"),None,hdr,loc)  # remove any stray duplicates too
    return True,None

def _sq_restore_modifier(vid):
    """Turn a dash-86'd add-on back on: recreate it from the archive."""
    hdr=_sq_headers()
    b=(db.get("mod_86_bin") or {}).get(vid)
    if not b or not hdr: return False,"no archived copy for this add-on"
    old=b["obj"];md=old.get("modifier_data") or {}
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    list_id=md.get("modifier_list_id"); nm=md.get("name")
    # IDEMPOTENCY: if a working copy of this add-on is already in the list, adopt it (and clear any
    # strays) instead of creating another — this is what stops repeated toggles stacking duplicates.
    _avail=[e for e in _sq_mods_by_name_in_list(list_id,nm,hdr,loc) if not e["sold_out"]]
    if _avail:
        keep=_avail[0]["id"]
        _sq_dedup_mod_list(list_id,nm,keep,hdr,loc)
        with data_lock:
            db.get("mod_86_bin",{}).pop(vid,None)
            m=db.setdefault("mod_id_map",{}); m[vid]=keep; save_data(db)
        return True,None
    new_obj={"type":"MODIFIER","id":"#restore","present_at_all_locations":old.get("present_at_all_locations",True),
             "modifier_data":copy.deepcopy(md)}
    for f in ("present_at_location_ids","absent_at_location_ids"):
        if old.get(f): new_obj[f]=old[f]
    try:
        res=_sq_create_modifier(new_obj,hdr,b.get("children"))
    except Exception as e:
        return False,"couldn't recreate the add-on: "+str(e)[:120]
    if res.get("errors"): return False,"Square rejected the recreate"
    newid=((res.get("id_mappings") or [{}])[0].get("object_id")) or (res.get("catalog_object") or {}).get("id")
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(newid)
        with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
            tw=(json.loads(r.read().decode()) or {}).get("object") or {}
        if (tw.get("modifier_data") or {}).get("name")!=md.get("name"): return False,"recreate didn't verify"
    except Exception:
        return False,"recreated but couldn't verify"
    _sq_dedup_mod_list(list_id,nm,newid,hdr,loc)   # clear any strays; keep only the copy we just made
    with data_lock:
        db.get("mod_86_bin",{}).pop(vid,None)
        # A dash-86'd add-on is DELETED from Square and RECREATED here, so it gets a brand new id
        # every off/on cycle. Anything still holding the old id — a search listing, another tablet's
        # open panel — used to just 404 with "search again". Remember old -> new so we can follow it.
        m=db.setdefault("mod_id_map",{}); m[vid]=newid
        if len(m)>800:
            for k in list(m)[:len(m)-800]: m.pop(k,None)
        save_data(db)
    return True,None

def _sq_follow_mod_id(vid,depth=6):
    """Translate a stale add-on id through however many off/on cycles it has been through."""
    m=db.get("mod_id_map") or {}; seen=set()
    while vid in m and vid not in seen and depth>0:
        seen.add(vid); vid=m[vid]; depth-=1
    return vid


def _norm_name(s):
    # normalise an add-on name so slight spelling differences count as the SAME add-on: DROP '&' and the
    # word 'and' (so 'A & B' == 'A B' == 'A and B'), then strip all punctuation/spacing and lowercase.
    # e.g. 'PUMPKIN BEETROOT SALAD' and 'Pumpkin & Beetroot Salad' both -> 'pumpkinbeetrootsalad'.
    s=re.sub(r'&|\band\b',' ',(s or "").lower())
    return re.sub(r'[^a-z0-9]','',s)

# Catering function-pack choice lists (THE FEED / SPREAD / WORKS). Staff 86-ing a retail side must NOT
# delete the same-named option from these: the cascade silently emptied them from 11 to 5 (Oct-Nov 2026).
# Extra list ids can be added in db["mod86_protect_lists"].
MOD86_PROTECT_LISTS={"KBONGMALTPKOSSD3XTEAX6CR","ZPFPO5XNANJBZIU7RKRWNASQ","BHCJY3J3VR3DIMNV4C2EJBE6","JEEAEM2QCT3MR23W3GO3OD64"}
def _mod86_protected():
    return MOD86_PROTECT_LISTS|set(db.get("mod86_protect_lists") or [])
def _sq_all_modifier_ids_by_norm(name):
    """Every LIVE modifier id whose name matches `name` after normalising — so
    'PUMPKIN & BEETROOT SALAD' and 'PUMPKIN BEETROOT SALAD' are treated as one add-on."""
    target=_norm_name(name)
    if not target: return []
    hdr=_sq_headers()
    if not hdr: return []
    ids=[]; cursor=None; prot=_mod86_protected()
    try:
        for _pg in range(40):
            u=SQUARE_BASE+"/v2/catalog/list?types=MODIFIER_LIST"+(("&cursor="+urllib.parse.quote(cursor)) if cursor else "")
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=25,context=SSL_CTX) as r:
                data=json.loads(r.read().decode())
            for ml in data.get("objects") or []:
                if ml.get("id") in prot: continue          # catering function lists are never cascaded
                for mod in ((ml.get("modifier_list_data") or {}).get("modifiers") or []):
                    if _norm_name((mod.get("modifier_data") or {}).get("name"))==target:
                        ids.append(mod.get("id"))
            cursor=data.get("cursor")
            if not cursor: break
    except Exception as e:
        print("all_modifier_ids_by_norm:",str(e)[:120])
    return list(dict.fromkeys(ids))

def _sq_disable_modifier_all(vid,name):
    """Switch an add-on OFF across EVERY copy. The same side often exists as several modifier objects
    named slightly differently across menus; turning off just the tapped one leaves the twins orderable.
    Match by normalised name, archive+delete each, then re-scan to CONFIRM none remain live."""
    vid=_sq_follow_mod_id(vid)
    if not name:                                    # discover the real name if the caller didn't send one
        try:
            u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid)
            with urllib.request.urlopen(urllib.request.Request(u,headers=_sq_headers()),timeout=20,context=SSL_CTX) as r:
                name=((((json.loads(r.read().decode()) or {}).get("object") or {}).get("modifier_data") or {}).get("name")) or ""
        except Exception: name=""
    ids=[vid]+([i for i in _sq_all_modifier_ids_by_norm(name) if i!=vid] if name else [])
    ids=list(dict.fromkeys([i for i in ids if i]))
    done=0; lasterr=None
    for _id in ids:
        try: o,e=_sq_disable_modifier(_id)
        except Exception as ex: o,e=False,str(ex)[:140]
        if o: done+=1
        elif e and "404" in str(e): continue        # a listed copy already vanished — fine
        elif e: lasterr=e
    if name:
        remain=_sq_all_modifier_ids_by_norm(name)
        if not remain: return True,None
        return False,("switched off %d, but %d cop%s still showing on POS — tap again in a moment"
                      %(done,len(remain),"y" if len(remain)==1 else "ies"))
    return (done>0),(None if done>0 else (lasterr or "couldn't switch this add-on off"))

def _sq_restore_modifier_all(vid):
    """Turn an add-on back ON across every archived copy (the reverse of the cascade off)."""
    bin_=db.get("mod_86_bin") or {}
    b=bin_.get(vid); target=_norm_name((b or {}).get("name")) if b else None
    ids=[vid]+([k for k,v in bin_.items() if k!=vid and target and _norm_name(v.get("name"))==target] if target else [])
    ids=list(dict.fromkeys([i for i in ids if i]))
    done=0; lasterr=None
    for _id in ids:
        try: o,e=_sq_restore_modifier(_id)
        except Exception as ex: o,e=False,str(ex)[:140]
        if o: done+=1
        elif e: lasterr=e
    return (done>0),(None if done>0 else (lasterr or "couldn't bring this add-on back"))

def _product_disable_one(vid,kind="",nm="",sweep=True):
    """Switch ONE id off (item variation, or an add-on + every copy of it). sweep=False skips the
    same-name add-on sweep for items — the batch job runs that ONCE per product instead of once per
    size (4 sizes of GREEK SALAD used to run it 4 times, 2 full catalog scans each)."""
    if kind=="modifier":
        # CASCADE: switch OFF every copy of this add-on (matched by normalised name) + verify none remain.
        ok,err=_sq_disable_modifier_all(vid,nm)
    else:
        ok,err=_sq_disable_variation(vid)
        if not ok and err and "POS" not in str(err) and not str(err).startswith("PENDING"):
            time.sleep(0.8); ok,err=_sq_disable_variation(vid)
        # ALSO switch off the same-named ADD-ON (modifier), so turning a menu item OFF removes it as an
        # add-on too (Marcel: 'turning the item off didn't turn off the add-ons' → had to do it in POS).
        # Best-effort by name; never fail the item result on the add-on sweep.
        if nm and sweep:
            try: _sq_disable_modifier_all("",nm)
            except Exception as _e: print("product_disable addon-sweep:",str(_e)[:120])
    _psrch_stale(); _offl_stale()
    if ok:
        # Fresh grace clock NOW. The offline scan only clears a stamp when it SEES the product back on
        # (scans are ~1/min), so off→on→off inside that window kept the old stamp and the "1 hour after
        # switch-off" alarm delay looked already spent (owner, 7 Aug: "the alarm instantly starts").
        with data_lock:
            st=db.setdefault("prodoff_since",{}); st[vid]=int(time.time()*1000); save_data(db)
    return ok,err

@app.route("/api/product_disable",methods=["POST"])
def api_product_disable():
    d=request.get_json(silent=True) or {}; vid=str(d.get("id",""))
    if not vid: return jsonify({"ok":False,"error":"no id"})
    ok,err=_product_disable_one(vid,str(d.get("kind") or ""),str(d.get("name") or ""))
    return jsonify({"ok":ok,"error":(None if ok else err)})

def _sq_catalog_list(types):
    """All non-deleted catalog objects of the given type(s) (paginated)."""
    hdr=_sq_headers()
    if not hdr: return []
    out=[]; cursor=None
    for _ in range(80):
        u=SQUARE_BASE+"/v2/catalog/list?types="+types+(("&cursor="+urllib.parse.quote(cursor)) if cursor else "")
        try:
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=25,context=SSL_CTX) as r:
                d=json.loads(r.read().decode())
        except Exception as e:
            print("catalog_list:",str(e)[:120]); break
        for o in d.get("objects") or []:
            if not o.get("is_deleted"): out.append(o)
        cursor=d.get("cursor")
        if not cursor: break
    return out
def _name_toks(s):
    return set(t for t in re.sub(r'[^a-z0-9 ]',' ',(s or "").lower().replace("&"," and ")).split() if t and t!="and")
@app.route("/api/name_audit")
def api_name_audit():
    # READ-ONLY audit: find menu ITEMs and their matching ADD-ON (MODIFIER) whose names don't match
    # EXACTLY, so they can be standardised. Match item<->modifier by exact name, then normalised name
    # (case/&/punct/space ignored), then token-subset (one name's words contained in the other, >=2 words).
    if not _sq_headers(): return jsonify({"ok":False,"error":"Square not configured"})
    item_names=[]
    for o in _sq_catalog_list("ITEM"):
        nm=((o.get("item_data") or {}).get("name") or "").strip()
        if nm: item_names.append(nm)
    uniq_items=sorted(set(item_names))
    mods={}
    for o in _sq_catalog_list("MODIFIER"):
        nm=((o.get("modifier_data") or {}).get("name") or "").strip()
        if nm: mods[nm]=mods.get(nm,0)+1
    inconsistent=[]; mod_no_item=[]
    item_norm={inm:_norm_name(inm) for inm in uniq_items}
    item_tok={inm:_name_toks(inm) for inm in uniq_items}
    for mnm in sorted(mods):
        mnorm=_norm_name(mnm); mt=_name_toks(mnm); best=None; how=None
        if mnm in uniq_items: best=mnm; how="exact"
        if best is None:
            for inm in uniq_items:
                if item_norm[inm]==mnorm: best=inm; how="normalised"; break
        if best is None and len(mt)>=2:
            cands=[]
            for inm in uniq_items:
                it=item_tok[inm]
                if len(it)>=2 and (mt<=it or it<=mt): cands.append((len(mt&it),inm))
            if cands: cands.sort(reverse=True); best=cands[0][1]; how="tokens"
        if best is None: mod_no_item.append({"modifier":mnm,"copies":mods[mnm]})
        elif best!=mnm: inconsistent.append({"item":best,"modifier":mnm,"copies":mods[mnm],"match":how})
    inconsistent.sort(key=lambda r:r["item"].lower())
    return jsonify({"ok":True,"counts":{"items":len(uniq_items),"modifier_names":len(mods)},
                    "inconsistent":inconsistent,"modifiers_without_matching_item":mod_no_item})

def _sq_rename_modifier(mid,newname,obj=None):
    """Rename ONE modifier object (keeps its id/price/list membership — just changes the display name)."""
    hdr=_sq_headers()
    try:
        if obj is None:
            u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(mid)
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
                obj=(json.loads(r.read().decode()) or {}).get("object")
        if not obj or obj.get("type")!="MODIFIER": return False
        o2=copy.deepcopy(obj); md=o2.get("modifier_data") or {}
        if (md.get("name") or "")==newname: return True
        md["name"]=newname; o2["modifier_data"]=md
        req=urllib.request.Request(SQUARE_BASE+"/v2/catalog/object",
            data=json.dumps({"idempotency_key":_secrets.token_hex(16),"object":o2}).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r:
            res=json.loads(r.read().decode())
        if res.get("errors"): return False
        _SQ_OBJ_CACHE.pop(mid,None); return True
    except Exception as e:
        print("rename_modifier:",str(e)[:120]); return False
@app.route("/api/name_fix",methods=["POST"])
def api_name_fix():
    # Standardise ADD-ON (modifier) names to EXACTLY match their menu item — but ONLY when the sole
    # difference is case/&/spacing (normalised names equal). Never touches ADD/REMOVE/size modifiers
    # (they never normalise-equal an item name). GET-style dry run unless {"fix":true}.
    d=request.get_json(silent=True) or {}
    if not _sq_headers(): return jsonify({"ok":False,"error":"Square not configured"})
    items={}
    for o in _sq_catalog_list("ITEM"):
        nm=((o.get("item_data") or {}).get("name") or "").strip()
        if nm: items.setdefault(_norm_name(nm),nm)
    todo=[]
    for o in _sq_catalog_list("MODIFIER"):
        md=o.get("modifier_data") or {}; mnm=(md.get("name") or "").strip()
        if not mnm: continue
        canon=items.get(_norm_name(mnm))
        if canon and canon!=mnm: todo.append((o,mnm,canon))
    if not d.get("fix"):
        return jsonify({"ok":True,"applied":False,"would_rename":[{"from":m,"to":c} for _o,m,c in todo]})
    renamed=[]; failed=[]
    for o,mnm,canon in todo:
        if _sq_rename_modifier(o.get("id"),canon,o): renamed.append({"from":mnm,"to":canon})
        else: failed.append({"from":mnm,"to":canon})
    _psrch_stale()
    return jsonify({"ok":True,"applied":True,"renamed":renamed,"failed":failed})

def _product_enable_one(vid):
    """Switch ONE id back on. Returns (ok, err, warn)."""
    bin_=db.get("mod_86_bin") or {}
    if vid not in bin_:
        fv=_sq_follow_mod_id(vid)
        if fv!=vid:
            # an archived add-on copy that a sibling's cascade turn-on already brought back (it has a
            # new id now) — that's a success, not the "failed" the group Turn-on used to report
            if fv in bin_: vid=fv
            else: return True,None,None
    if vid in bin_:
        ok,err=_sq_restore_modifier_all(vid)     # cascade: bring back EVERY archived copy of this add-on
    else:
        ok,err=_sq_enable_variation(vid)
        if not ok and err and "add-on" not in str(err):
            # transient Square hiccup (e.g. concurrent edits to sibling sizes of the same item bump
            # versions under us) — one fresh read-modify-write attempt fixes virtually all of them
            time.sleep(0.8)
            ok,err=_sq_enable_variation(vid)
    _psrch_stale(); _offl_stale()             # revive swaps mint new ids — refresh the search index
    if ok:
        with data_lock:            # back on → drop its grace stamp so the NEXT off starts a fresh hour
            st=db.get("prodoff_since") or {}
            if vid in st: del st[vid]; db["prodoff_since"]=st; save_data(db)
    return ok,(None if ok else err),(err if ok and err else None)

@app.route("/api/product_enable",methods=["POST"])
def api_product_enable():
    d=request.get_json(silent=True) or {}; vid=str(d.get("id",""))
    if not vid: return jsonify({"ok":False,"error":"no id"})
    ok,err,warn=_product_enable_one(vid)
    out={"ok":ok,"error":err}
    if warn: out["warn"]=warn          # e.g. tracking stuck ON — item works but needs a look in Square
    if request.args.get("debug"): out["debug"]=_ENABLE_DBG   # diagnostic: raw Square upsert response
    return jsonify(out)

# ── SWITCH JOBS (20 Oct 2026): "Switch OFF all sizes" / "Turn on all" used to be a loop running IN THE
#    TABLET, one request per size. Leave the screen mid-way (the page reloads when a new build is
#    waiting, or after a server restart) and the rest never got sent. Now the tablet hands the whole
#    list over in ONE request and the server finishes it no matter what the screen does; any tablet
#    can watch the progress. Jobs run one at a time so two tablets can't race Square on the same item.
_PJOBS={}; _PJOB_RUN_LOCK=threading.Lock()
def _pjob_run(jid):
    j=_PJOBS[jid]
    with _PJOB_RUN_LOCK:
        j["state"]="running"; j["started"]=int(time.time()*1000)
        swept=set()
        for op in j["ops"]:
            vid=str(op.get("id") or ""); kind=str(op.get("kind") or ""); nm=str(op.get("name") or "")
            j["current"]=nm
            try:
                if j["action"]=="off":
                    key=_norm_name(nm)
                    if kind=="modifier" and key and key in swept:
                        ok,err=True,None              # this add-on's cascade already took every copy off
                    else:
                        ok,err=_product_disable_one(vid,kind,nm,sweep=False)
                        if kind=="modifier" and ok: swept.add(key)
                else:
                    ok,err,_w=_product_enable_one(vid)
            except Exception as ex:
                ok,err=False,str(ex)[:140]
            if ok: j["ok"]+=1
            elif err and str(err).startswith("PENDING"): j["pending"]+=1
            elif err and "add-on" in str(err) and j["action"]=="on": j["addon"]+=1
            else:
                j["fail"]+=1
                if err: j["errors"].append((nm+": " if nm else "")+str(err)[:140])
            j["done"]+=1
        if j["action"]=="off":
            # the same-name add-on sweep, ONCE per product (not once per size)
            for nm in dict.fromkeys(str(op.get("name") or "") for op in j["ops"] if op.get("kind")!="modifier"):
                key=_norm_name(nm)
                if not key or key in swept: continue
                j["current"]=nm+" (add-on)"; swept.add(key)
                try: _sq_disable_modifier_all("",nm)
                except Exception as _e: print("pjob addon-sweep:",str(_e)[:120])
        j["current"]="refreshing the list"
        _psrch_build()                                # fresh search index BEFORE we report done
        _offl_stale()
        j["state"]="done"; j["finished"]=int(time.time()*1000); j["current"]=""
@app.route("/api/product_job",methods=["POST"])
def api_product_job():
    d=request.get_json(silent=True) or {}
    action=str(d.get("action") or ""); ops=[o for o in (d.get("ops") or []) if isinstance(o,dict) and o.get("id")]
    if action not in ("off","on") or not ops: return jsonify({"ok":False,"error":"nothing to do"})
    jid="pj%d"%int(time.time()*1000)
    _PJOBS[jid]={"id":jid,"action":action,"label":str(d.get("label") or "")[:80],"ops":ops[:200],
                 "total":len(ops[:200]),"done":0,"ok":0,"fail":0,"pending":0,"addon":0,"errors":[],
                 "state":"queued","current":"","created":int(time.time()*1000)}
    for k in sorted(_PJOBS)[:-20]: _PJOBS.pop(k,None)      # keep the last 20
    threading.Thread(target=_pjob_run,args=(jid,),daemon=True).start()
    return jsonify({"ok":True,"job":jid})
@app.route("/api/product_job/<jid>")
def api_product_job_get(jid):
    j=_PJOBS.get(jid)
    if not j: return jsonify({"ok":False,"error":"unknown job"})
    return jsonify({"ok":True,"job":{k:v for k,v in j.items() if k!="ops"}})   # nested: the job's own "ok" COUNT must not clobber the response flag
@app.route("/api/product_jobs")
def api_product_jobs():
    # unfinished + finished-in-the-last-minute jobs, so a tablet that reloaded (or a second tablet)
    # can pick the progress bar back up
    now=int(time.time()*1000)
    js=[{k:v for k,v in j.items() if k!="ops"} for j in _PJOBS.values()
        if j["state"]!="done" or now-j.get("finished",now)<60000]
    return jsonify({"ok":True,"jobs":sorted(js,key=lambda x:x["created"])})

# ── Morning auto-switch-on: staff switch a product off and forget to switch it back, so every
#    morning before open we un-86 everything EXCEPT the owner's never-touch list (db['prodoff_never'],
#    edited live from the dash, matched on product NAME since one product = many Square objects).
def _prodoff_auto_enable(manual=False):
    items,err=_sq_offline_products()
    if err or items is None: return {"ok":False,"error":err or "no data"}
    never={str(n).strip().upper() for n in (db.get("prodoff_never") or [])}
    enabled=[];skipped=[];failed=[];addons=[];scheduled=[]
    for it in items:
        nm=(it.get("item") or "").strip()
        if nm.upper() in never: skipped.append(nm); continue
        try: ok,e=_sq_enable_variation(it.get("id"))
        except Exception as ex: ok,e=False,str(ex)
        if not ok and e and "add-on" not in str(e) and not str(e).startswith("SCHEDULED"):
            time.sleep(0.8)                       # same transient-hiccup retry as the manual Turn on button
            try: ok,e=_sq_enable_variation(it.get("id"))
            except Exception as ex: ok,e=False,str(ex)
        if ok: enabled.append(nm)
        elif it.get("kind")=="modifier": addons.append(nm)      # Square can't do add-ons from an app
        elif e and str(e).startswith("SCHEDULED"): scheduled.append(nm)   # on a Square timer — comes back by itself
        else: failed.append(nm)
    def uniq(l):
        out=[]
        for x in l:
            if x not in out: out.append(x)
        return out
    # one product = many Square objects, so the same name can land in several buckets. Report it once,
    # under the most actionable outcome, or the summary reads as a contradiction.
    try: _psrch_stale()     # products changed state → force the search index to rebuild so "already off" labels aren't stale
    except Exception: pass
    fl=uniq(failed); ad=[x for x in uniq(addons) if x not in fl]
    sc=[x for x in uniq(scheduled) if x not in fl and x not in ad]
    en=[x for x in uniq(enabled) if x not in fl and x not in ad and x not in sc]
    res={"ok":True,"at":int(time.time()*1000),"date":datetime.now().strftime("%Y-%m-%d"),
         "enabled":en,"skipped":uniq(skipped),"failed":fl,"addons":ad,"scheduled":sc,
         "manual":bool(manual),"seen":True if manual else False}
    if not manual:
        try:
            with app.test_request_context("/api/sq_tracking_audit",method="POST",json={"fix":True}):
                heal=api_sq_tracking_audit().get_json()
            if heal and heal.get("fixed"): print("morning tracking heal:",heal.get("fixed"),"untracked")
        except Exception as e: print("morning tracking heal:",e)
    with data_lock:
        db["prodoff_autolog"]=res
        if not manual: db["prodoff_auto_lastrun"]=res["date"]
        save_data(db)
    return res

@app.route("/api/prodoff_auto_run",methods=["POST"])
def api_prodoff_auto_run():
    return jsonify(_prodoff_auto_enable(manual=True))

@app.route("/api/sq_diag/<vid>")
def api_sq_diag(vid):
    # READ-ONLY diagnostic: how does Square actually hold this object's sold-out state?
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not hdr or not loc: return jsonify({"ok":False,"error":"Square not configured"})
    out={"ok":True,"loc":loc,"id":vid}
    def _get(u):
        try:
            with urllib.request.urlopen(urllib.request.Request(u,headers=hdr),timeout=20,context=SSL_CTX) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            rd=getattr(e,"read",None)
            if rd:
                try: return {"_err":e.read().decode()[:300]}
                except Exception: pass
            return {"_err":str(e)}
    obj=_get(SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(vid))
    o=(obj or {}).get("object") or {}
    out["type"]=o.get("type"); out["catalog_err"]=obj.get("_err")
    d=o.get("item_variation_data") or o.get("modifier_data") or {}
    out["track_inventory"]=d.get("track_inventory")
    out["location_overrides"]=[ov for ov in (d.get("location_overrides") or []) if ov.get("location_id")==loc]
    out["inventory"]=_get(SQUARE_BASE+"/v2/inventory/"+urllib.parse.quote(vid))
    return jsonify(out)

@app.route("/api/products_all")
def api_products_all():
    # every product NAME at this location (items + add-on modifiers) — feeds the never-touch picker,
    # so a product can be excluded even while it's currently switched ON
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}
    if not hdr or not (cfg.get("location_id") or "").strip(): return jsonify({"ok":False,"error":"Square not configured"})
    names=set()
    try:
        for typ,key in (("ITEM","item_data"),("MODIFIER","modifier_data")):
            cursor=None
            for _ in range(25):
                url=SQUARE_BASE+"/v2/catalog/list?types="+typ+("&cursor="+urllib.parse.quote(cursor) if cursor else "")
                with urllib.request.urlopen(urllib.request.Request(url,headers=hdr),timeout=20,context=SSL_CTX) as r:
                    data=json.loads(r.read().decode())
                for obj in data.get("objects",[]) or []:
                    if obj.get("type")!=typ: continue
                    n=((obj.get(key) or {}).get("name") or "").strip()
                    if n: names.add(n)
                cursor=data.get("cursor")
                if not cursor: break
        return jsonify({"ok":True,"names":sorted(names)})
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)})

# ── PACK-MODIFIER INTEGRITY GUARD (12 Sep 2026) ──────────────────────────────────────────────────
# The ITEMS-panel switch-off/on of a side that lives in several pack lists could drop copies from some
# lists (see [[packmod-loss-incident]]). This baseline+heal makes the menu self-repairing: capture the
# known-good membership of the pack modifier lists once, then every hour recreate any side that has gone
# missing (from the stored definition, with its image). It NEVER deletes — only re-adds — so it can't
# fight a genuine addition; re-capture the baseline whenever the menu legitimately changes.
_PACKMOD_DEFAULT_LISTS=["M6FFCUKR5YMJNVME22CFLJ7I","ZAVVMFJZ3TA6SOFT2MBSTONX",
                        "EZI6F7YJUXPX7ERYGSYYPBY6","YNR3M7BUT2IW6CJVW5G73WI5"]
def _packmod_guard_lists():
    ls=db.get("packmod_lists")
    return list(ls) if isinstance(ls,list) and ls else list(_PACKMOD_DEFAULT_LISTS)
def _packmod_list_members(list_id,hdr):
    """{NAME_UPPER: modifier_data (+ "_id")} for the non-deleted modifiers in a list (live from Square, read at
    the beta version so child_modifier_list_ids — the nested dressings — are included)."""
    out={}
    try:
        u=SQUARE_BASE+"/v2/catalog/object/"+urllib.parse.quote(list_id)
        with urllib.request.urlopen(urllib.request.Request(u,headers=_sq_beta_hdr(hdr)),timeout=20,context=SSL_CTX) as r:
            o=(json.loads(r.read().decode()) or {}).get("object") or {}
    except Exception:
        return None
    for m in ((o.get("modifier_list_data") or {}).get("modifiers") or []):
        if m.get("is_deleted"): continue
        md=m.get("modifier_data") or {}
        nm=(md.get("name") or "").strip().upper()
        if nm: out[nm]=dict(md,_id=m.get("id"))
    return out
def _packmod_capture_baseline():
    """Snapshot the current (assumed-good) membership of the guarded lists into db['packmod_baseline']."""
    hdr=_sq_headers()
    if not hdr: return {"ok":False,"error":"Square not configured"}
    base={}
    for lid in _packmod_guard_lists():
        mem=_packmod_list_members(lid,hdr)
        if mem is None: continue
        base[lid]={nm:{"price_money":md.get("price_money"),"image_id":md.get("image_id"),
                       "ordinal":md.get("ordinal"),"children":list(md.get("child_modifier_list_ids") or [])}
                   for nm,md in mem.items()}
    with data_lock:
        db["packmod_baseline"]=base; db["packmod_baseline_at"]=int(time.time()*1000); save_data(db)
    return {"ok":True,"lists":len(base),"sides":{lid:len(v) for lid,v in base.items()}}
def _packmod_integrity(fix=True):
    """Compare each guarded list to the baseline; recreate any missing side from the stored def."""
    base=db.get("packmod_baseline") or {}
    hdr=_sq_headers()
    if not base or not hdr: return {"ok":True,"checked":0,"restored":[],"note":"no baseline yet"}
    import uuid as _uuid
    restored=[]; failed=[]; checked=0
    # A side that is in mod_86_bin was switched off ON PURPOSE from the ITEMS panel — it is missing
    # because staff 86'd it, not because it got lost. Re-adding it is what made switched-off add-ons
    # "turn themselves back on" within 15 min (20 Oct audit). Turn-on recreates it from the bin.
    benched={_norm_name(b.get("name")) for b in (db.get("mod_86_bin") or {}).values()}
    for lid,expect in base.items():
        checked+=1
        live=_packmod_list_members(lid,hdr)
        if live is None: continue
        missing=[nm for nm in expect if nm not in live and _norm_name(nm) not in benched]
        # present but stripped of its nested dressings (an older recreate dropped them) → put them back
        for nm,d in expect.items():
            want=d.get("children") or []
            if not want or nm not in live or set(live[nm].get("child_modifier_list_ids") or [])>=set(want): continue
            if not fix: failed.append({"list":lid,"name":nm,"note":"lost nested lists"}); continue
            ok,err=_sq_set_mod_children(live[nm].get("_id"),want,hdr)
            if ok: restored.append({"list":lid,"name":nm,"renested":True})
            else: failed.append({"list":lid,"name":nm,"err":"re-nest: "+(err or "")[:80]})
        if not missing: continue
        if not fix:
            failed+=[{"list":lid,"name":nm,"note":"missing"} for nm in missing]; continue
        for nm in missing:
            d=expect[nm]
            md={"name":nm,"modifier_list_id":lid}
            if d.get("price_money"): md["price_money"]=d["price_money"]
            if d.get("image_id"): md["image_id"]=d["image_id"]
            if d.get("ordinal") is not None: md["ordinal"]=d["ordinal"]
            obj={"type":"MODIFIER","id":"#pmheal","modifier_data":md}
            try:
                res=_sq_create_modifier(obj,hdr,d.get("children"))
                if res.get("errors"):                       # retry once without the image (stale image_id)
                    md.pop("image_id",None)
                    res=_sq_create_modifier({"type":"MODIFIER","id":"#pmheal","modifier_data":md},hdr,d.get("children"))
                    if res.get("errors"): failed.append({"list":lid,"name":nm}); continue
                restored.append({"list":lid,"name":nm})
            except Exception as e:
                failed.append({"list":lid,"name":nm,"err":str(e)[:80]})
    if restored:
        try: _psrch_stale()                            # menu changed → rebuild the ITEMS search index
        except Exception: pass
        try:
            note="Auto-restored %d pack side(s) (missing, or lost their dressings): %s"%(len(restored),
                 ", ".join(sorted({x["name"].title() for x in restored})))
            with data_lock:
                notes=db.setdefault("handover_notes",[])
                notes.append({"id":"pmheal_%d"%int(time.time()*1000),"text":note,
                              "who":"Menu guard","time":datetime.now().astimezone().isoformat()})
                db["handover_notes"]=notes[-50:]
                db["packmod_last_heal"]={"at":int(time.time()*1000),"restored":restored}; save_data(db)
        except Exception: pass
    return {"ok":True,"checked":checked,"restored":restored,"failed":failed}
@app.route("/api/packmod_baseline",methods=["POST","GET"])
def api_packmod_baseline():
    if request.method=="POST": return jsonify(_packmod_capture_baseline())
    b=db.get("packmod_baseline") or {}
    return jsonify({"ok":True,"at":db.get("packmod_baseline_at"),"lists":{k:sorted(v.keys()) for k,v in b.items()}})
@app.route("/api/packmod_check",methods=["POST"])
def api_packmod_check():
    return jsonify(_packmod_integrity(fix=bool((request.get_json(silent=True) or {}).get("fix",True))))

_PACKMOD_LAST_RUN=0
# ── Pack-copy sync (13 Nov 2026) ──────────────────────────────────────────────────────────────────────
# Since the small packs became Square COMBOS, every side lives as separate catalog items with the SAME name:
# the normal item (SML/MED/LRG/FAM), a catering copy, and single "Regular" copies that only the combo slots
# use (1/4, 1/2, fried 1/2-side packs; Tender Box). Staff 86 the normal item on the POS or the dash, but the
# pack copies aren't POS tiles, so online orders kept getting the side inside a pack (Marcel 13 Nov).
# Rule: when EVERY size of the normal item is sold out, switch its pack copies off too; when any size is back
# on, switch back on only the copies this sync switched off (a pack copy switched off by hand stays off).
# Catering and Christmas copies are left alone. db['pack_copy_sync']=False turns it off.
def _pack_copy_sync():
    if db.get("pack_copy_sync") is False: return
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not _sq_headers() or not loc: return
    objs=_sq_catalog_list("ITEM,CATEGORY")
    if not objs: return
    catering_ids={o.get("id") for o in objs if o.get("type")=="CATEGORY"
                  and (o.get("category_data") or {}).get("name") in _CATERING_CATS}
    items=[o for o in objs if o.get("type")=="ITEM" and not (o.get("item_data") or {}).get("is_archived")]
    v2i={}; in_combo=set()
    for o in items:
        for v in (o.get("item_data") or {}).get("variations") or []: v2i[v.get("id")]=o.get("id")
    for o in items:
        for s in ((o.get("item_data") or {}).get("combo_type_details") or {}).get("slots") or []:
            for i in s.get("item_ids") or []: in_combo.add(i)
            for v in s.get("item_variation_ids") or []: in_combo.add(v2i.get(v,v))
    def _off(v):
        return any(x.get("location_id")==loc and x.get("sold_out")
                   for x in ((v.get("item_variation_data") or {}).get("location_overrides") or []))
    mains={}; copies={}
    for o in items:
        idt=o.get("item_data") or {}; nm=idt.get("name") or ""
        if idt.get("product_type")=="COMBO" or idt.get("combo_type_details"): continue
        if re.match(r"\s*christmas",nm,re.I): continue
        if any(c.get("id") in catering_ids for c in (idt.get("categories") or [])): continue
        vs=idt.get("variations") or []; key=_norm_name(nm)
        if not key or not vs: continue
        if len(vs)>1: mains.setdefault(key,[]).append(o)
        elif o.get("id") in in_combo: copies.setdefault(key,[]).append((o,vs[0]))
    rec=dict(db.get("pack_copy_auto_off") or {}); changed=False
    for key,cl in copies.items():
        ml=mains.get(key) or []
        if len(ml)!=1: continue                                  # no single normal item to follow - leave it
        mv=(ml[0].get("item_data") or {}).get("variations") or []
        all_off=all(_off(v) for v in mv)
        for o,v in cl:
            vid=v.get("id"); nm=(o.get("item_data") or {}).get("name") or "?"
            if all_off and not _off(v):
                if vid in rec and time.time()*1000-rec[vid].get("at",0)<180000: continue   # still landing (PENDING)
                ok,err=_sq_disable_variation(vid)
                print("pack-copy sync OFF:",nm,vid,"ok" if ok else err)
                if ok or str(err or "").startswith("PENDING"): rec[vid]={"name":nm,"at":int(time.time()*1000)}; changed=True
            elif not all_off and vid in rec:
                if _off(v):
                    ok,err,_w=_product_enable_one(vid)
                    print("pack-copy sync ON:",nm,vid,"ok" if ok else err)
                    if not ok: continue
                rec.pop(vid,None); changed=True
    for vid in [k for k in rec if k not in v2i]: rec.pop(vid,None); changed=True   # copy deleted/archived
    if changed:
        with data_lock: db["pack_copy_auto_off"]=rec; save_data(db)
        _psrch_stale(); _offl_stale()
    # A combo whose slot has NO option left (e.g. all 4 tender sizes off) can't be built, but Uber/DoorDash may
    # still list it. Switch the combo itself off, and back on when an option returns (Square Menu chat, 13 Nov).
    # Only combos this sync switched off are switched back on. Uses this scan's state (next pass sees new 86s).
    byid={o.get("id"):o for o in items}; vby={}
    for o in items:
        for v in (o.get("item_data") or {}).get("variations") or []: vby[v.get("id")]=v
    crec=dict(db.get("combo_auto_off") or {}); cchg=False
    for o in items:
        d=o.get("item_data") or {}
        slots=(d.get("combo_type_details") or {}).get("slots") or []
        if not slots: continue
        def _avail(s):
            for i in s.get("item_ids") or []:
                it=byid.get(i)
                if it and any(not _off(v) for v in ((it.get("item_data") or {}).get("variations") or [])): return True
            for vid in s.get("item_variation_ids") or []:
                v=vby.get(vid)
                if v is not None and not _off(v): return True
            return not (s.get("item_ids") or s.get("item_variation_ids"))      # empty slot: don't judge it
        dead=[s.get("name") or "?" for s in slots if not _avail(s)]
        for v in d.get("variations") or []:
            vid=v.get("id")
            if dead and not _off(v):
                if vid in crec and time.time()*1000-crec[vid].get("at",0)<180000: continue
                ok,err=_sq_disable_variation(vid)
                print("combo sync OFF:",d.get("name"),"(nothing left in",dead,")","ok" if ok else err)
                if ok or str(err or "").startswith("PENDING"): crec[vid]={"name":d.get("name"),"at":int(time.time()*1000)}; cchg=True
            elif not dead and vid in crec:
                if _off(v):
                    ok,err,_w=_product_enable_one(vid)
                    print("combo sync ON:",d.get("name"),"ok" if ok else err)
                    if not ok: continue
                crec.pop(vid,None); cchg=True
    for vid in [k for k in crec if k not in vby]: crec.pop(vid,None); cchg=True
    if cchg:
        with data_lock: db["combo_auto_off"]=crec; save_data(db)
        _psrch_stale(); _offl_stale()
def prodoff_auto_loop():
    while True:
        try: _pack_copy_sync()
        except Exception as e: print("pack-copy sync:",str(e)[:160])
        try:
            if db.get("prodoff_auto_on") is not False:
                hhmm=str(db.get("prodoff_auto_time") or "09:45")
                try: h,m=[int(x) for x in hhmm.split(":")[:2]]
                except Exception: h,m=9,45
                now=datetime.now(); today=now.strftime("%Y-%m-%d")
                target=h*60+m; cur=now.hour*60+now.minute
                # only inside a 2-hour window after the target, so a late server start can never
                # silently switch everything back on in the middle of service
                if target<=cur<target+120 and (db.get("prodoff_auto_lastrun") or "")!=today:
                    _prodoff_auto_enable()
            # hourly self-heal of the pack modifier lists (12 Sep) — re-adds any side that went missing
            _pmnow=time.time()
            if _pmnow-globals().get("_PACKMOD_LAST_RUN",0)>900:
                globals()["_PACKMOD_LAST_RUN"]=_pmnow
                try:
                    r=_packmod_integrity(fix=True)
                    if r.get("restored"): print("pack-mod guard restored:",[x["name"] for x in r["restored"]])
                except Exception as e: print("pack-mod guard:",e)
        except Exception: pass
        time.sleep(45)
# ==================================================================================

# ── Google (Gmail + Drive) via OAuth refresh token, stored in db['google_config'] ──
#    {client_id, client_secret, refresh_token}. Read-only scopes (gmail.readonly, drive.readonly).
_g_tok={"access":None,"exp":0}
def _google_token():
    cfg=db.get("google_config",{}) or {}
    if not (cfg.get("client_id") and cfg.get("client_secret") and cfg.get("refresh_token")): return None
    now=time.time()
    if _g_tok["access"] and _g_tok["exp"]>now+60: return _g_tok["access"]
    data=urllib.parse.urlencode({"client_id":cfg["client_id"],"client_secret":cfg["client_secret"],
        "refresh_token":cfg["refresh_token"],"grant_type":"refresh_token"}).encode()
    req=urllib.request.Request("https://oauth2.googleapis.com/token",data=data,
        headers={"Content-Type":"application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req,timeout=15,context=SSL_CTX) as r: j=json.loads(r.read().decode())
    _g_tok["access"]=j.get("access_token"); _g_tok["exp"]=now+int(j.get("expires_in",3500))
    return _g_tok["access"]

def _g_get_json(url):
    tok=_google_token()
    if not tok: raise RuntimeError("Google not configured")
    req=urllib.request.Request(url,headers={"Authorization":"Bearer "+tok})
    with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: return json.loads(r.read().decode())

def _b64url(s):
    import base64
    s=s.replace('-','+').replace('_','/'); s+='='*(-len(s)%4)
    return base64.b64decode(s)

_GMAIL="https://gmail.googleapis.com/gmail/v1/users/me"
def _gmail_search(args):
    q=args.get("query",""); n=int(args.get("pageSize",20) or 20)
    j=_g_get_json(_GMAIL+"/threads?"+urllib.parse.urlencode({"q":q,"includeSpamTrash=true&maxResults":n}))
    threads=[]
    for th in (j.get("threads") or [])[:n]:
        try: meta=_g_get_json(_GMAIL+"/threads/"+th["id"]+"?format=metadata&metadataHeaders=Subject")
        except Exception: meta={}
        msgs=[]
        for mm in (meta.get("messages") or []):
            subj=""
            for h in (mm.get("payload",{}).get("headers") or []):
                if h.get("name","").lower()=="subject": subj=h.get("value",""); break
            msgs.append({"subject":subj,"snippet":mm.get("snippet","")})
        threads.append({"id":th["id"],"snippet":th.get("snippet",""),"messages":msgs})
    return {"threads":threads}

def _gmail_thread(args):
    tid=args.get("threadId") or args.get("thread_id")
    j=_g_get_json(_GMAIL+"/threads/"+str(tid)+"?format=full")
    out=[]
    for mm in (j.get("messages") or []):
        payload=mm.get("payload",{}); subj=""
        for h in (payload.get("headers") or []):
            if h.get("name","").lower()=="subject": subj=h.get("value","")
        acc={"html":"","plain":""}
        def walk(p):
            mt=p.get("mimeType",""); body=p.get("body",{})
            if body.get("data"):
                try:
                    txt=_b64url(body["data"]).decode("utf-8","replace")
                    if mt=="text/html": acc["html"]+=txt
                    elif mt=="text/plain": acc["plain"]+=txt
                except Exception: pass
            for sp in (p.get("parts") or []): walk(sp)
        walk(payload)
        out.append({"subject":subj,"snippet":mm.get("snippet",""),"htmlBody":acc["html"],"plaintext_body":acc["plain"]})
    return {"messages":out}

_DRIVE="https://www.googleapis.com/drive/v3"
def _drive_search(args):
    q=args.get("query","")
    m=re.search(r"parentId\s*=\s*'([^']+)'",q)
    gq=("'%s' in parents and trashed=false"%m.group(1)) if m else q
    params={"q":gq,"pageSize":int(args.get("pageSize",100) or 100),
        "fields":"nextPageToken,files(id,name,mimeType,createdTime,md5Checksum)",
        "supportsAllDrives":"true","includeItemsFromAllDrives":"true"}
    if args.get("pageToken"): params["pageToken"]=args["pageToken"]
    j=_g_get_json(_DRIVE+"/files?"+urllib.parse.urlencode(params))
    files=[{"id":f["id"],"title":f.get("name",""),"mimeType":f.get("mimeType",""),
            "createdTime":f.get("createdTime",""),"md5":f.get("md5Checksum","")} for f in (j.get("files") or [])]
    return {"files":files,"nextPageToken":j.get("nextPageToken")}

def _pdf_to_text(raw):
    try:
        import io
        from pypdf import PdfReader
        rd=PdfReader(io.BytesIO(raw))
        return "\n".join((pg.extract_text() or "") for pg in rd.pages)
    except Exception as e:
        return ""

def _drive_read(args):
    fid=args.get("fileId") or args.get("file_id")
    tok=_google_token()
    if not tok: raise RuntimeError("Google not configured")
    req=urllib.request.Request(_DRIVE+"/files/"+str(fid)+"?alt=media&supportsAllDrives=true",
        headers={"Authorization":"Bearer "+tok})
    with urllib.request.urlopen(req,timeout=45,context=SSL_CTX) as r: raw=r.read()
    text=_pdf_to_text(raw)
    if not text:
        try: text=raw.decode("utf-8","replace")
        except Exception: text=""
    return {"fileContent":text}

@app.route("/api/google_config",methods=["POST"])
def api_google_config():
    # allow the local token-helper (no session) to set it, but never expose it for reading
    d=request.get_json(silent=True) or {}
    g=db.get("google_config",{}) or {}
    for k in ("client_id","client_secret","refresh_token"):
        if k in d: g[k]=str(d[k]).strip()
    with data_lock: db["google_config"]=g; save_data(db)
    _g_tok["access"]=None; _g_tok["exp"]=0
    return jsonify({"ok":True,"configured":bool(g.get("client_id") and g.get("client_secret") and g.get("refresh_token"))})

@app.route("/api/google_test")
def api_google_test():
    # verify the saved Gmail/Drive OAuth actually works (refreshes a token + does a real read)
    g=db.get("google_config",{}) or {}
    if not (g.get("client_id") and g.get("client_secret") and g.get("refresh_token")):
        return jsonify({"ok":False,"error":"Fill in all 3 fields and Save first."})
    try:
        if not _google_token(): return jsonify({"ok":False,"error":"Token refresh failed — check the Client ID/Secret/Refresh token."})
        gm=_gmail_search({"query":"from:uber.com newer_than:60d","pageSize":1})
        subj=""
        for th in (gm.get("threads") or []):
            for m in (th.get("messages") or []):
                if m.get("subject"): subj=m["subject"]; break
            if subj: break
        nt=len(gm.get("threads") or [])
        dr=_drive_search({"query":""}); nf=len(dr.get("files") or [])
        # end-to-end: the exact queries Weekly Books runs — the bills folder + the Uber payout-summary search
        try: bf=len((_drive_search({"query":"parentId = '1TGv7vMgRPIp9zKSZO-63eX4xiEjgda_t'","pageSize":100}) or {}).get("files") or [])
        except Exception: bf=-1
        try: up=len((_gmail_search({"query":"from:uber.com subject:(payment summary) newer_than:40d","pageSize":5}) or {}).get("threads") or [])
        except Exception: up=-1
        return jsonify({"ok":True,"detail":"Gmail OK"+((" — found a recent Uber email: \""+subj[:60]+"\"") if subj else (" ("+str(nt)+" Uber thread(s) in 60d)"))+" · Drive OK ("+str(nf)+" files visible)","bills_folder":bf,"uber_payouts":up})
    except Exception as e:
        try: return jsonify({"ok":False,"error":e.read().decode()[:180]})
        except Exception: return jsonify({"ok":False,"error":str(e)[:180]})

@app.route("/api/books_tx",methods=["GET","POST"])
def api_books_tx():
    # Central server backup of the Weekly Books data (the TX array + recurring-delete exceptions),
    # so the books are shared across devices and never trapped in one browser's localStorage.
    if not _books_ok(): return Response('{"errors":[{"detail":"locked"}]}',status=401,mimetype="application/json")
    if request.method=="GET":
        b=db.get("books_store") or {}
        tx=b.get("tx") or []
        return jsonify({"tx":tx,"rskip":b.get("rskip") or {},"rev":b.get("rev") or 0,"ts":b.get("ts") or "","count":len(tx)})
    j=request.get_json(force=True,silent=True) or {}
    tx=j.get("tx")
    if not isinstance(tx,list): return jsonify({"ok":False,"error":"tx must be a list"})
    with data_lock:
        b=db.get("books_store") or {}
        b["tx"]=tx; b["rskip"]=j.get("rskip") or {}; b["rev"]=(b.get("rev") or 0)+1
        try: b["ts"]=datetime.now().astimezone().isoformat()
        except Exception: b["ts"]=""
        db["books_store"]=b; save_data(db)
    return jsonify({"ok":True,"rev":b["rev"],"count":len(tx)})

@app.route("/api/dev_tasks",methods=["GET","POST"])
def api_dev_tasks():
    # Dashboard-project to-do list (shared across devices), shown from the sidebar.
    if request.method=="GET":
        return jsonify({"tasks":db.get("dev_tasks") or []})
    j=request.get_json(force=True,silent=True) or {}
    tasks=j.get("tasks")
    if not isinstance(tasks,list): return jsonify({"ok":False,"error":"tasks must be a list"})
    with data_lock: db["dev_tasks"]=tasks; save_data(db)
    return jsonify({"ok":True,"count":len(tasks)})

# ── Weekly-books P&L summary (computed from the central books backup) — shown on the dashboard Sales tab ──
_BK_COGS=re.compile(r"poultry|baiada|united|russel|pfd|fruit|veg|produce|\bfood\b|packag|asahi|costco|woolworth|woolies|aldi|drink|beverage|meat|fresho|bakery|dairy|cfm|fiesta|\boil\b|chips|bread|coke|milk",re.I)
_BK_WAGE=re.compile(r"wage|super",re.I)
def _bk_bucket(t):
    if t.get("type")!="expense": return None
    if t.get("bucket"): return t.get("bucket")
    cat=t.get("cat") or ""
    if _BK_WAGE.search(cat): return "wage"
    return "cogs" if _BK_COGS.search(cat) else "other"
def _bk_weekly(t):
    try: amt=float(t.get("amt") or 0)
    except Exception: amt=0.0
    r=t.get("recur"); div=(52.0/12.0) if r=="monthly" else (2.0 if r=="fortnightly" else 1.0)
    return amt/div
def _bk_monday(ds):
    try:
        d=datetime.fromisoformat((ds or "")[:10]).date(); return (d-timedelta(days=d.weekday())).isoformat()
    except Exception: return None
@app.route("/api/books_summary")
def api_books_summary():
    b=db.get("books_store") or {}; tx=b.get("tx") or []
    today=datetime.now().astimezone().date()
    monday=(today-timedelta(days=today.weekday())).isoformat()
    wt=[t for t in tx if _bk_monday(t.get("date"))==monday]
    def s(pred): return sum(_bk_weekly(t) for t in wt if pred(t))
    sales=s(lambda t:t.get("type")=="income"); cogs=s(lambda t:_bk_bucket(t)=="cogs")
    wages=s(lambda t:_bk_bucket(t)=="wage"); other=s(lambda t:_bk_bucket(t)=="other")
    sup=sum((float(t.get("amt") or 0)*0.12) for t in wt if _bk_bucket(t)=="wage" and t.get("staffId"))
    wtot=wages+sup; net=sales-cogs-wtot-other
    # A week can have expenses posted daily while income is only entered later (income has always
    # come from hand-maintained lists, not a live feed). Net then reads as a huge loss that isn't
    # real, so flag it rather than presenting the number as fact.
    warn=""
    if wt and sales<=0 and (cogs or wtot or other):
        warn="No income entered for this week yet — net is not meaningful until sales are added."
    return jsonify({"week":monday,"has_data":bool(wt),"updated":b.get("ts") or "",
                    "sales":round(sales,2),"cogs":round(cogs,2),"wages":round(wtot,2),"other":round(other,2),"net":round(net,2),
                    "gross":round(sales-cogs,2),"warn":warn,"income_missing":bool(warn)})

@app.route("/api/rotcam_prompts",methods=["GET","POST"])
def api_rotcam_prompts():
    # Owner-editable AI instructions for the rotisserie camera. GET returns each prompt's current text +
    # its built-in default; POST saves one (blank text resets it to default).
    if request.method=="GET":
        cust=(_rotcam_cfg().get("prompts") or {})
        out=[{"key":k,"label":_ROT_PROMPT_LABELS.get(k,k),"text":_rot_prompt(k),
              "default":_ROT_PROMPT_DEFAULTS.get(k,""),"custom":bool(isinstance(cust.get(k),str) and cust.get(k).strip())}
             for k in ("doneness","occupancy","bench","whole","bench_count")]
        return jsonify({"prompts":out})
    j=request.get_json(force=True,silent=True) or {}
    key=str(j.get("key") or ""); text=j.get("text")
    if key not in _ROT_PROMPT_DEFAULTS: return jsonify({"ok":False,"error":"unknown prompt"})
    with data_lock:
        cfg=db.get("rotcam_config",{}) or {}; pr=dict(cfg.get("prompts") or {})
        if isinstance(text,str) and text.strip(): pr[key]=text.strip()
        else: pr.pop(key,None)   # blank → reset to the built-in default
        cfg["prompts"]=pr; db["rotcam_config"]=cfg; save_data(db)
    return jsonify({"ok":True,"custom":bool(text and text.strip())})


# ══════════════════════════════════════════════════════════════════════════════════════════════
# PROFIT REPORTS — daily / weekly / monthly P&L computed ON THE SERVER and emailed (9 Sep).
# A port of the Weekly Books page's sync + totals (syncWeek / regexCogs / parseInvDate /
# renderTotals) so the numbers exist with no browser open. Sources: Square payments (card net of
# fees + cash), Square orders (Uber/DoorDash gross → 70% estimate), the payout emails in Gmail
# (real Uber/DoorDash net, weekly), the Drive invoices folder (cost of goods, cached per file),
# Square timecards (wages + 12% super), books_fin.fixed_oh (weekly overheads, prorated) and
# books_fin.mark_weekly (owner draw). profit = sales - cogs - wages - super - owner - overheads.
# ══════════════════════════════════════════════════════════════════════════════════════════════
_PL_UBER_Q='in:anywhere from:uber.com subject:summary newer_than:200d'
_PL_UBER_AMT=re.compile(r'(?:Total Payment|Net Payout)[\s\S]{0,600}?\$([0-9,]+\.[0-9]{2})',re.I)
_PL_DD_Q='in:anywhere (from:accounts@doordash.com OR from:no-reply@doordash.com) "DoorDash payment" newer_than:200d'
_PL_BRAND=re.compile(r'bruno',re.I)
_PL_BILLS_FOLDER='1TGv7vMgRPIp9zKSZO-63eX4xiEjgda_t'
_PL_JUNK=re.compile(r'statement|strateg|resume|parking|certificate|balance|direct debit|\bddr\b|credit application|annual|signing|\bica\b|quote|booking|cashflow|my-receipt',re.I)
_PL_BILLCACHE_VER='s2'   # s2 (23 Nov): new suppliers + credit notes -> re-read every file not already booked
_PL_MON={'jan':1,'feb':2,'mar':3,'apr':4,'may':5,'jun':6,'jul':7,'aug':8,'sep':9,'oct':10,'nov':11,'dec':12}
_PL_DEFAULTS={"daily_enabled":True,"daily_time":"23:30","weekly_enabled":True,"weekly_day":"mon","weekly_time":"07:00",
              "monthly_enabled":True,"monthly_time":"07:00","to":""}
_pl_lock=threading.Lock()

def _pl_local_midnight(d):
    # date -> aware datetime at local 00:00. The server clock is Melbourne local, and .astimezone() on a
    # naive value attaches the OS offset for THAT date, so daylight saving is handled (no hard-coded +10).
    return datetime(d.year,d.month,d.day).astimezone()
def _pl_utc_z(a): return a.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
def _pl_parse_iso(sv):
    sv=str(sv or '').strip()
    if sv.endswith('Z'): sv=sv[:-1]+'+00:00'
    try: return datetime.fromisoformat(sv)
    except Exception: return None
def _pl_hhmm(v,dflt):
    m=re.match(r'^\s*(\d{1,2}):(\d{2})\s*$',str(v or ''))
    if not m: return dflt
    h,mi=int(m.group(1)),int(m.group(2))
    return '%02d:%02d'%(h,mi) if 0<=h<24 and 0<=mi<60 else dflt

def _pl_square_sales(d0,d1):
    # Card = COMPLETED CARD payments net of refunds, processing fees and app fees (what hits the bank);
    # gift cards excluded; EXTERNAL (delivery platforms) excluded. Cash separate. Mirrors square_week_test.
    hdr=_sq_headers()
    if not hdr: return {"ok":False,"error":"Square not configured"}
    loc=((db.get("square_config") or {}).get("location_id") or "").strip()
    begin=_pl_utc_z(_pl_local_midnight(d0)); end=_pl_utc_z(_pl_local_midnight(d1+timedelta(days=1)))
    dep=cash=0.0; ncard=ncash=0; cur=None; pages=0
    while True:
        params={"begin_time":begin,"end_time":end,"limit":100,"sort_order":"ASC"}
        if loc: params["location_id"]=loc
        if cur: params["cursor"]=cur
        req=urllib.request.Request(SQUARE_BASE+"/v2/payments?"+urllib.parse.urlencode(params),headers=hdr)
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        for p in data.get("payments") or []:
            amt=((p.get("amount_money") or {}).get("amount") or 0); rf=((p.get("refunded_money") or {}).get("amount") or 0)
            st=p.get("source_type")
            if st=="CASH": cash+=(amt-rf)/100.0; ncash+=1; continue
            if st!="CARD" or p.get("status")!="COMPLETED": continue
            if (((p.get("card_details") or {}).get("card") or {}).get("card_brand"))=="SQUARE_GIFT_CARD": continue
            fees=sum((((f or {}).get("amount_money") or {}).get("amount") or 0) for f in (p.get("processing_fee") or []))
            appf=((p.get("app_fee_money") or {}).get("amount") or 0)
            dep+=(amt-rf-fees-appf)/100.0; ncard+=1
        cur=data.get("cursor"); pages+=1
        if not cur or pages>=60: break
    return {"ok":True,"card":round(dep,2),"cash":round(cash,2),"card_count":ncard,"cash_count":ncash}

def _pl_delivery_gross(d0,d1):
    # Uber Eats / DoorDash GROSS from Square orders (source.name). Mirrors delivery_gross.
    hdr=_sq_headers(); loc=((db.get("square_config") or {}).get("location_id") or "").strip()
    if not hdr or not loc: return {"ok":False,"error":"Square token/location not set","uber":0.0,"doordash":0.0,"uber_orders":0,"doordash_orders":0}
    start=_pl_utc_z(_pl_local_midnight(d0)); end=_pl_utc_z(_pl_local_midnight(d1+timedelta(days=1)))
    out={"ok":True,"uber":0.0,"doordash":0.0,"uber_orders":0,"doordash_orders":0}; cur=None
    for _ in range(20):
        body={"location_ids":[loc],"query":{"filter":{"date_time_filter":{"created_at":{"start_at":start,"end_at":end}},
              "state_filter":{"states":["OPEN","COMPLETED"]}}},"limit":500}
        if cur: body["cursor"]=cur
        req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(body).encode(),headers=hdr,method="POST")
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        for od in data.get("orders") or []:
            src=(((od.get("source") or {}).get("name")) or "").lower(); amt=((od.get("total_money") or {}).get("amount") or 0)/100.0
            if "uber" in src: out["uber"]+=amt; out["uber_orders"]+=1
            elif "door" in src: out["doordash"]+=amt; out["doordash_orders"]+=1
        cur=data.get("cursor")
        if not cur: break
    out["uber"]=round(out["uber"],2); out["doordash"]=round(out["doordash"],2)
    return out

def _pl_week_payouts(mon):
    # REAL net payouts for the Mon-Sun week starting `mon`, from the payout emails (arrive Mon/Tue after).
    # None when no matching email yet. Same subject/body rules as the Books page.
    sun=mon+timedelta(days=6); res={"uber":None,"doordash":None}
    M3=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']
    us=lambda d:"%d/%d/%s"%(d.month,d.day,str(d.year)[2:])
    un=lambda d,pad:"%s %s, %d"%(M3[d.month-1],("%02d"%d.day) if pad else str(d.day),d.year)
    tags=[us(mon)+" - "+us(sun),un(mon,True)+" - "+un(sun,True),un(mon,False)+" - "+un(sun,False)]
    try:
        sr=_gmail_search({"query":_PL_UBER_Q,"pageSize":25}); tot=0.0; found=0
        for th in sr.get("threads") or []:
            subj=((th.get("messages") or [{}])[0].get("subject") or "")
            if not _PL_BRAND.search(subj) or not any(t in subj for t in tags): continue
            t=_gmail_thread({"threadId":th.get("id")})
            body=" ".join((m.get("htmlBody") or m.get("plaintext_body") or "") for m in (t.get("messages") or []))
            m=_PL_UBER_AMT.search(body)
            if m: tot+=float(m.group(1).replace(",","")); found+=1
        if found: res["uber"]=round(tot,2)
    except Exception as e: res["uber_err"]=str(e)[:120]
    try:
        ddstr="%02d/%02d/%d"%(mon.month,mon.day,mon.year)
        ds=_gmail_search({"query":_PL_DD_Q,"pageSize":20}); by={}
        for th in ds.get("threads") or []:
            subj0=((th.get("messages") or [{}])[0].get("subject") or "")
            if ddstr not in subj0 or not _PL_BRAND.search(subj0): continue
            t=_gmail_thread({"threadId":th.get("id")}); msgs=t.get("messages") or []
            subj=(msgs[0].get("subject") if msgs else subj0) or subj0
            mb=re.search(r'payment (?:to|for) (.+?)\s*\(?\d{2}/\d{2}/\d{4}',subj,re.I); brand=(mb.group(1) if mb else subj).strip()
            body=" ".join((m.get("htmlBody") or m.get("plaintext_body") or "") for m in msgs)
            mm=re.search(r'payment of \$([0-9,]+\.[0-9]{2})',body,re.I)
            if mm: by[brand]=float(mm.group(1).replace(",",""))
        if by: res["doordash"]=round(sum(by.values()),2)
    except Exception as e: res["dd_err"]=str(e)[:120]
    return res


def _pl_subj_period(subj):
    # ("2026-08-31","2026-09-06") from either Uber subject style; None if absent
    M3={'jan':1,'feb':2,'mar':3,'apr':4,'may':5,'jun':6,'jul':7,'aug':8,'sep':9,'oct':10,'nov':11,'dec':12}
    m=re.search(r'([A-Z][a-z]{2}) (\d{1,2}), (\d{4})\s*-\s*([A-Z][a-z]{2}) (\d{1,2}), (\d{4})',subj)
    if m:
        try: return (date(int(m.group(3)),M3[m.group(1).lower()],int(m.group(2))),date(int(m.group(6)),M3[m.group(4).lower()],int(m.group(5))))
        except Exception: return None
    m=re.search(r'(\d{1,2})/(\d{1,2})/(\d{2})\s*-\s*(\d{1,2})/(\d{1,2})/(\d{2})',subj)
    if m:
        try: return (date(2000+int(m.group(3)),int(m.group(1)),int(m.group(2))),date(2000+int(m.group(6)),int(m.group(4)),int(m.group(5))))
        except Exception: return None
    return None

def _pl_uber_month_statement(first):
    # Uber puts "Last month consolidated summary - <Month YYYY>" (earnings, fees, amendments) in the first
    # weekly payout email after the month ends. Exact calendar-month net, straight from Uber.
    last=(first.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1); label=first.strftime("%B %Y")
    try: sr=_gmail_search({"query":_PL_UBER_Q,"pageSize":30})
    except Exception: return None
    for th in sr.get("threads") or []:
        subj=((th.get("messages") or [{}])[0].get("subject") or "")
        if not _PL_BRAND.search(subj): continue
        per=_pl_subj_period(subj)
        if per and not (last<=per[1]<=last+timedelta(days=12)): continue
        try: t=_gmail_thread({"threadId":th.get("id")})
        except Exception: continue
        body=" ".join((m.get("plaintext_body") or re.sub(r'<[^>]+>',' ',m.get("htmlBody") or "")) for m in (t.get("messages") or []))
        body=re.sub(r'\s+',' ',body)
        mm=re.search(r'Last month consolidated summary\s*[–—\-]\s*'+re.escape(label),body,re.I)
        if not mm: continue
        seg=body[mm.end():mm.end()+3000]
        def grab(lbl):
            g=re.search(re.escape(lbl)+r'\s*\|?\s*(-?)\s*\$\s*([\d,]+\.\d{2})',seg,re.I)
            return None if not g else (-1.0 if g.group(1)=='-' else 1.0)*float(g.group(2).replace(',',''))
        earn=grab("Total Earnings")
        if earn is None: continue
        fees=grab("Total Uber Fees") or 0.0; amend=grab("Total Amendments") or 0.0; mk=grab("Total Marketing Spends") or 0.0
        return {"net":round(earn+fees+amend+mk,2),"earnings":earn,"fees":fees,"amendments":amend,"marketing":mk,"subject":subj}
    return None

def _pl_delivery_weeks(d0,d1):
    # Every Mon-Sun week overlapping d0..d1: real payout from the email when it exists, else 70% of that
    # week's Square gross; prorated by the days that fall inside the period (edge weeks of a month).
    rows=[]; ut=dt=0.0; ureal=dreal=0; n=0
    m=d0-timedelta(days=d0.weekday())
    while m<=d1:
        we=m+timedelta(days=6); n+=1
        inside=(min(we,d1)-max(m,d0)).days+1; share=max(0.0,min(1.0,inside/7.0))
        po=_pl_week_payouts(m); ur=po.get("uber"); dr=po.get("doordash"); g=None
        if ur is None or dr is None:
            try: g=_pl_delivery_gross(m,we)
            except Exception: g={"uber":0.0,"doordash":0.0}
        uv=ur if ur is not None else round((g or {}).get("uber",0.0)*0.70,2)
        dv=dr if dr is not None else round((g or {}).get("doordash",0.0)*0.70,2)
        ut+=uv*share; dt+=dv*share; ureal+=(ur is not None); dreal+=(dr is not None)
        rows.append({"week":m.strftime("%d %b")+"-"+we.strftime("%d %b"),"uber":uv,"uber_real":ur is not None,"dd":dv,"dd_real":dr is not None,"share":round(share,2)})
        m+=timedelta(days=7)
    return {"uber":round(ut,2),"dd":round(dt,2),"rows":rows,"weeks":n,"uber_real":ureal,"dd_real":dreal}

def _pl_manual(d0,d1,days,kind):
    # Rows Marcel typed straight into the Books page (no src) that fall in the period; recurring ones are
    # normalised to a weekly value and prorated. Keeps the emails in step with what he keyed by hand.
    out={"income":0.0,"cogs":0.0,"wage":0.0,"other":0.0,"rows":[]}
    try:
        for t in ((db.get("books_store") or {}).get("tx") or []):
            if t.get("src"): continue
            d=str(t.get("date") or "")
            if not (d0.isoformat()<=d<=d1.isoformat()): continue
            try: amt=float(t.get("amt") or 0)
            except Exception: continue
            rec=(t.get("recur") or "")
            wk=amt/(52/12.0) if rec=="monthly" else (amt/2.0 if rec=="fortnightly" else amt)
            v=(wk*days/7.0) if rec else amt
            if t.get("type")=="income": b="income"
            else:
                try: b=_bk_bucket(t) or "other"
                except Exception: b="other"
            out[b]=out.get(b,0.0)+v
            out["rows"].append({"cat":str(t.get("cat") or "")[:40],"amt":round(v,2),"bucket":b})
    except Exception: pass
    for k in ("income","cogs","wage","other"): out[k]=round(out[k],2)
    return out

def _pl_staff_names(hdr):
    names={}
    try:
        req=urllib.request.Request(SQUARE_BASE+"/v2/team-members/search",data=json.dumps({"query":{"filter":{"status":"ACTIVE"}},"limit":200}).encode(),headers=hdr,method="POST")
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        for mb in data.get("team_members") or []:
            names[mb.get("id")]=((mb.get("given_name") or "")+" "+(mb.get("family_name") or "")).strip() or mb.get("id")
    except Exception: pass
    return names

def _pl_wages(d0,d1):
    # Square timecards for the local dates d0..d1: (hours - unpaid breaks) x hourly rate, per staff member.
    # Rate: the timecard's own wage -> team-member-wages map -> the dashboard staff list. Super = 12%.
    hdr=_sq_headers()
    if not hdr: return {"ok":False,"error":"Square not configured","wages":0.0,"super":0.0,"rows":[],"open_shifts":0}
    lo=_pl_local_midnight(d0); hi=_pl_local_midnight(d1+timedelta(days=1))
    by={}; hrs={}; seen=set(); cur=None; pages=0; wmap=None; open_shifts=0
    while True:
        req={"query":{"filter":{"workday":{"date_range":{"start_date":d0.isoformat(),"end_date":d1.isoformat()},
             "match_timecards_by":"START_AT","default_timezone":"Australia/Melbourne"}}},"limit":200}
        if cur: req["cursor"]=cur
        rq=urllib.request.Request(SQUARE_BASE+"/v2/labor/timecards/search",data=json.dumps(req).encode(),headers=hdr,method="POST")
        with urllib.request.urlopen(rq,timeout=25,context=SSL_CTX) as rr: data=json.loads(rr.read().decode())
        for tc in data.get("timecards") or []:
            tid=tc.get("id")
            if tid in seen: continue
            seen.add(tid)
            sa=tc.get("start_at"); ea=tc.get("end_at")
            if sa and not ea: open_shifts+=1; continue
            sd=_pl_parse_iso(sa); ed=_pl_parse_iso(ea)
            if not sd or not ed or sd<lo or sd>=hi: continue
            secs=(ed-sd).total_seconds()
            for b in tc.get("breaks") or []:
                if b.get("is_paid") is False and b.get("start_at") and b.get("end_at"):
                    bs=_pl_parse_iso(b["start_at"]); be=_pl_parse_iso(b["end_at"])
                    if bs and be: secs-=(be-bs).total_seconds()
            rate=(((tc.get("wage") or {}).get("hourly_rate") or {}).get("amount") or 0)/100.0
            mid=tc.get("team_member_id") or "?"
            if rate<=0:
                if wmap is None:
                    try: wmap=_sq_team_wage_map(hdr) or {}
                    except Exception: wmap={}
                try: rate=float(wmap.get(mid) or 0)
                except Exception: rate=0.0
            if rate<=0:
                for st_ in (db.get("staff") or []):
                    if mid in (st_.get("square_id"),st_.get("sq_id"),st_.get("team_member_id")):
                        try: rate=float(st_.get("hourly_rate") or 0)
                        except Exception: rate=0.0
                        break
            if secs>0 and rate>0:
                by[mid]=by.get(mid,0.0)+secs/3600.0*rate; hrs[mid]=hrs.get(mid,0.0)+secs/3600.0
        cur=data.get("cursor"); pages+=1
        if not cur or pages>=40: break
    names=_pl_staff_names(hdr) if by else {}
    rows=sorted([{"name":names.get(k) or str(k)[:10],"hours":round(hrs.get(k,0),2),"amt":round(v,2)} for k,v in by.items()],key=lambda x:-x["amt"])
    wages=round(sum(by.values()),2)
    return {"ok":True,"wages":wages,"super":round(wages*0.12,2),"rows":rows,"open_shifts":open_shifts}

def _pl_inv_date(T):
    # Best-labelled date in the invoice text (scores 'Invoice Date' up, 'Due Date' down) — port of parseInvDate.
    def mk(d,mo,y):
        d=int(d);mo=int(mo);y=int(y)
        if y<100: y+=2000
        return "%04d-%02d-%02d"%(y,mo,d) if (1<=mo<=12 and 1<=d<=31) else ""
    def to_iso(x):
        m=re.match(r'(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})',x)
        if m: return mk(m.group(1),m.group(2),m.group(3))
        m=re.match(r'(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?,?\s+(\d{4})',x,re.I)
        if m: return mk(m.group(1),_PL_MON[m.group(2).lower()[:3]],m.group(3))
        return ""
    best=("",-99)
    for m in re.finditer(r'(\d{1,2}[/.]\d{1,2}[/.]\d{2,4}|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?,?\s+\d{4})',T or "",re.I):
        iso=to_iso(m.group(1))
        if not iso: continue
        before=re.sub(r'\s+',' ',(T[max(0,m.start()-40):m.start()]).lower())
        sc=0
        if re.search(r'(invoice|document|issued?|tax invoice)\s*date\s*[:\-]?\s*$',before): sc+=5
        elif re.search(r'date of issue\s*[:\-]?\s*$',before): sc+=5
        elif re.search(r'(^|[^a-z])date\s*[:\-]\s*$',before): sc+=2
        if re.search(r'due\s*(date)?\s*[:\-]?\s*$',before): sc-=6
        if re.search(r'payment advice|amount due|remittance',before): sc-=3
        if sc>best[1]: best=(iso,sc)
    return best[0]

def _pl_regex_cogs(text,title):
    # Deterministic supplier invoice parse — port of regexCogs (known vendor + real total, traps avoided).
    T=(text or "")+" "+(title or "")
    if re.search(r'customer statement|account summary|balance brought forward|opening balance|\baged\b|credit application|direct debit request|\bstatement from\b|statement for|amount enclosed|this is not an invoice|indicative total',T,re.I): return None
    if re.search(r'remittance advice',T,re.I) and not re.search(r'tax invoice',T,re.I): return None   # Feel Good invoices carry a remittance slip
    credit=bool(re.search(r'credit note|cradj|\(credit\)|credit no\.',T,re.I))
    vendor=None
    for pat,name in ((r'baiada','Baiada Poultry'),(r'melbourne meat|meat merchant','Triple M (Melbourne Meat Merchant)'),
                     (r"chef.?s pantr|prepfresh","Chef's Pantry"),(r'maddens lane|joe tea','Maddens Lane drinks'),(r'fruit talk|fruittalk','Fruit Talk produce'),(r'fresho','Fresho produce'),
                     (r'asahi','Asahi drinks'),(r'united food|unitedfoodservice|zoghaib','United Foodservice'),
                     (r'g\s*&\s*w|gnwpackaging','G & W Packaging'),(r'cfm','CFM cooking oil'),
                     (r'feel good foods','Feel Good Foods'),(r'melbourne chilli|hot honey','Melbourne Chilli'),(r'russel',"Russel's Poultry")):
        if re.search(pat,T,re.I): vendor=name; break
    if not vendor: return None
    amt=0.0
    um=re.search(r'Total\s+AUD\s+Incl\.?\s*GST\s*([\d,]+\.\d{2})\s*([\d,]+\.\d{2})\s*([\d,]+\.\d{2})',T,re.I)
    if um: amt=float(um.group(3).replace(",",""))
    rm=re.search(r'Invoice\s+total\s*([\d,]+\.\d{2})',T,re.I)
    if rm: amt=float(rm.group(1).replace(",",""))
    am=re.search(r'AUD\s+Total\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})',T,re.I)
    if am: amt=float(am.group(5).replace(",",""))
    if not amt>0:
        for pat in (r'GST Inclusive Total\s*\$?\s*([\d,]+\.\d{2})',r'Total\s+Amount Due\s*[\d,.]+\s+[\d,.]+\s+[\d,.]+\s+([\d,]+\.\d{2})',
                    r'Total\s*\(\s*incl\.?\s*GST\s*\)\s*-?\$?\s*([\d,]+\.\d{2})',r'Remaining Credit\s*([\d,]+\.\d{2})',r'TAX INVOICE TOTAL\s*\(AUD\)\s*\$?\s*([\d,]+\.\d{2})',r'Total\s*\(\s*incl\.?\s*GST\s*\)\s*\$?\s*([\d,]+\.\d{2})',
                    r'Total\s*incl\.?\s*GST\s*\$?\s*([\d,]+\.\d{2})',r'Invoice Total\s*\$?\s*([\d,]+\.\d{2})',r'Total Amount Due\s*\$?\s*([\d,]+\.\d{2})',
                    r'Amount Due\s*(?:AUD)?\s*\$?\s*([\d,]+\.\d{2})',r'Balance Due\s*\$?\s*([\d,]+\.\d{2})',r'TOTAL\s*\(AUD\)\s*\$?\s*([\d,]+\.\d{2})',
                    r'TOTAL\s*AUD\s*\$?\s*([\d,]+\.\d{2})',r'\bTotal\s*\$([\d,]+\.\d{2})'):
            m=re.search(pat,T,re.I)
            if m: amt=float(m.group(1).replace(",","")); break
    if not amt>0: return None
    im=re.search(r'(?<![0-9A-Za-z])(U\d{6}|SI\d{6}|SC\d{5,6}|CN-\d+|F\d{6,8}|INV-\d+|BC\d{6}|BCS\d+|90(?:18|19)\d{6}|7[2-9]\d{4})(?![0-9])',T)
    inv=im.group(1) if im else ""
    if vendor=="Feel Good Foods" and not inv:
        fm=re.search(r'Invoice #\s*(\d{4,})',T)
        if fm: inv="FGF"+fm.group(1)
    if vendor=="Chef's Pantry":
        cm=re.search(r'Invoice No\.\s*(\d{5})\b',T) or re.search(r'BRUCHISH\s+(\d{5})\b',T)
        if cm: inv=cm.group(1)
    if credit: amt=-abs(amt); inv=("CR-"+inv) if inv else ""
    return {"type":"cogs","vendor":vendor,"amt":round(amt,2),"invoiceNo":inv,"invoiceDate":_pl_inv_date(text or ""),"credit":credit}

_PL_INV_RE=re.compile(r'(?<![0-9A-Za-z])(U\d{6}|SI\d{6}|F\d{6,8}|INV-\d+|BCS\d+|90(?:18|19)\d{6}|7[2-9]\d{4})(?![0-9])')
def _pl_scan_bills(max_seconds=420):
    # Every PDF in the Drive invoices folder -> verdict cached by fileId in db['books_billcache'] (a file's
    # content never changes, so each file is read ONCE; skips are cached too, read errors are not).
    cache=dict(db.get("books_billcache") or {})
    if cache.get("ver")!=_PL_BILLCACHE_VER:
        # keep confident supplier hits, re-read everything else (skips, and Fresho invoices that may be Triple M)
        keep={k:v for k,v in (cache.get("v") or {}).items() if isinstance(v,dict) and v.get("type")=="cogs" and v.get("vendor")!="Fresho produce"}
        cache={"ver":_PL_BILLCACHE_VER,"v":keep}
    verdicts=dict(cache.get("v") or {})
    files=[]; tok=None
    for _ in range(15):
        a={"query":"parentId = '%s'"%_PL_BILLS_FOLDER,"pageSize":100}
        if tok: a["pageToken"]=tok
        r=_drive_search(a); files+=(r.get("files") or []); tok=r.get("nextPageToken")
        if not tok: break
    pdfs=[f for f in files if "pdf" in (f.get("mimeType") or "").lower() or re.search(r'\.pdf$',f.get("title") or "",re.I)]
    todo=[f for f in pdfs if f.get("id") and f.get("id") not in verdicts and not _PL_JUNK.search(f.get("title") or "")]
    stats={"files":len(files),"pdfs":len(pdfs),"cached":len(pdfs)-len(todo),"read":0,"unreadable":0,"errors":0,"skipped_time":0}
    t0=time.time(); lk=threading.Lock()
    def work(f):
        if time.time()-t0>max_seconds:
            with lk: stats["skipped_time"]+=1
            return
        try:
            txt=(_drive_read({"fileId":f["id"]}) or {}).get("fileContent") or ""
            v=_pl_regex_cogs(txt,f.get("title") or "")
            if not txt.strip(): v={"type":"unreadable"}
            with lk:
                verdicts[f["id"]]=v or {"type":"skip"}; stats["read"]+=1
                if v and v.get("type")=="unreadable": stats["unreadable"]+=1
        except Exception:
            with lk: stats["errors"]+=1
    if todo:
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex: list(ex.map(work,todo))
        cache["v"]=verdicts
        try:
            with data_lock: db["books_billcache"]=cache; save_data(db)
        except Exception: pass
    stats["skipped_files"]=[{"title":f.get("title",""),"date":(f.get("createdTime") or "")[:10],"why":(verdicts.get(f.get("id")) or {}).get("type","skip")}
                            for f in pdfs if (verdicts.get(f.get("id")) or {}).get("type") in ("skip","unreadable")
                            and not re.search(r'^PO#|X3PRD|^FreshoCredit|^Sales CRAdj',f.get("title") or "")]   # order copies / Baiada statements = noise
    booked=[]; seen=set(); stats["dupes"]=0
    for f in sorted(pdfs,key=lambda f:f.get("createdTime") or ""):   # oldest first: the original copy wins
        v=verdicts.get(f.get("id"))
        if not v or v.get("type")!="cogs": continue
        # the same invoice can sit in the folder twice under different names (10 Oct: ~40 re-uploaded copies),
        # so de-dupe on file content and on supplier + invoice no. + amount, not just the Drive file id
        keys=[("md5",f["md5"])] if f.get("md5") else []
        inv=v.get("invoiceNo") or ""
        if not inv:   # older cached verdicts (e.g. Russel's 73xxxx) have no number: take it from the file name
            m=_PL_INV_RE.search(f.get("title") or ""); inv=m.group(1) if m else ""
        if inv: keys.append(("inv",_pl_loose(v.get("vendor")),inv.upper(),round(float(v["amt"]),2)))
        if any(k in seen for k in keys): stats["dupes"]+=1; continue
        seen.update(keys)
        booked.append({"date":(v.get("invoiceDate") or (f.get("createdTime") or "")[:10]),"vendor":v["vendor"],"amt":float(v["amt"]),
                       "inv":inv,"title":f.get("title",""),"dated":bool(v.get("invoiceDate"))})
    stats["booked"]=len(booked)
    return booked,stats


# ── COST OF GOODS SOLD FROM RECIPES (11 Sep). Per-item unit costs (ex GST) from Marcel's Food Cost Calc
#    sheet (square_unit_costs.json + Menu Change Calculator) live in db["item_costs"] as
#    {"ITEM|VARIATION": {"cost","recipe","cat"}}. A report pulls the ACTUAL Square line items sold in the
#    period and costs them: sum(qty x unit cost) + costed modifiers (sauces / pack sides). Items with no
#    cost are listed so gaps are visible, and coverage (% of item sales that were costed) is reported.
def _pl_norm(x): return re.sub(r'\s+',' ',str(x or '').strip().upper())
def _pl_loose(x): return re.sub(r'[^A-Z0-9]+','',_pl_norm(x))
_PL_SIZES=("MINI","SML","MED","LRG","FAM")
def _pl_cost_lookup(costs,name,var):
    n=_pl_norm(name); v=_pl_norm(var)
    if not costs or not n: return None,None
    for k in (n+"|"+v, n+"|REGULAR", n+"|"):
        if k in costs: return costs[k],k
    if v in _PL_SIZES:
        for k in (n+" ("+v+")|REGULAR", n+" "+v+"|REGULAR", n+" ("+v+")|"):
            if k in costs: return costs[k],k
    ln=_pl_loose(n); lv=_pl_loose(v)
    idx=costs.get("__loose__")
    if idx is None:
        idx={}
        for k in costs:
            if k.startswith("__"): continue
            kn,_,kv=k.partition("|"); idx.setdefault(_pl_loose(kn)+"|"+_pl_loose(kv),k)
        costs["__loose__"]=idx
    for k in (ln+"|"+lv, ln+"|REGULAR", ln+"|", ln+lv+"|REGULAR", ln+lv+"|"):
        if k in idx: return costs[idx[k]],idx[k]
    cands=[k for k in costs if not k.startswith("__") and k.split("|")[0]==n]
    if len(cands)==1: return costs[cands[0]],cands[0]
    return None,None

def _pl_item_sales(d0,d1):
    hdr=_sq_headers(); loc=((db.get("square_config") or {}).get("location_id") or "").strip()
    if not hdr or not loc: return {"ok":False,"error":"Square token/location not set","items":{},"mods":{},"orders":0}
    start=_pl_utc_z(_pl_local_midnight(d0)); end=_pl_utc_z(_pl_local_midnight(d1+timedelta(days=1)))
    items={}; mods={}; cur=None; orders=0; tax=0.0; notax={}
    for _ in range(60):
        body={"location_ids":[loc],"query":{"filter":{"date_time_filter":{"created_at":{"start_at":start,"end_at":end}},
              "state_filter":{"states":["OPEN","COMPLETED"]}}},"limit":500}
        if cur: body["cursor"]=cur
        req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(body).encode(),headers=hdr,method="POST")
        with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        for od in data.get("orders") or []:
            orders+=1
            t_=((od.get("total_tax_money") or {}).get("amount") or 0)/100.0; tot_=((od.get("total_money") or {}).get("amount") or 0)/100.0
            tax+=t_
            if t_<=0 and tot_>0:
                src_=((od.get("source") or {}).get("name") or "Other"); notax[src_]=notax.get(src_,0.0)+tot_
            for li in od.get("line_items") or []:
                nm=(li.get("name") or "").strip(); var=(li.get("variation_name") or "").strip()
                if not nm: continue
                try: q=float(li.get("quantity") or 0)
                except Exception: q=0.0
                gross=((li.get("total_money") or {}).get("amount") or 0)/100.0
                e=items.setdefault(nm+"|"+var,{"name":nm,"var":var,"qty":0.0,"sales":0.0}); e["qty"]+=q; e["sales"]+=gross
                for m in li.get("modifiers") or []:
                    mn=(m.get("name") or "").strip()
                    if not mn: continue
                    try: mq=float(m.get("quantity") or 1)*q
                    except Exception: mq=q
                    me=mods.setdefault(mn,{"name":mn,"qty":0.0,"sales":0.0}); me["qty"]+=mq
                    me["sales"]+=((m.get("total_price_money") or {}).get("amount") or 0)/100.0
        cur=data.get("cursor")
        if not cur: break
    return {"ok":True,"items":items,"mods":mods,"orders":orders,"tax":round(tax,2),"notax":{k:round(v,2) for k,v in notax.items()}}

def _pl_recipe_cogs(d0,d1):
    costs=dict(db.get("item_costs") or {})
    if not costs: return {"ok":False,"error":"No recipe costs loaded yet (POST /api/item_costs)"}
    s=_pl_item_sales(d0,d1)
    if not s.get("ok"): return {"ok":False,"error":s.get("error")}
    rows=[]; total=0.0; costed_sales=0.0; all_sales=0.0; un=[]
    for k,e in s["items"].items():
        all_sales+=e["sales"]
        disp=e["name"]+((" "+e["var"]) if e["var"] and e["var"].upper()!="REGULAR" else "")
        if re.search(r'gift\s*card|voucher|surcharge|delivery fee|tip\b',e["name"],re.I): continue   # not goods
        c,ck=_pl_cost_lookup(costs,e["name"],e["var"])
        if c is None: un.append({"item":disp,"qty":e["qty"],"sales":round(e["sales"],2)}); continue
        uc=float(c.get("cost") or 0); line=round(uc*e["qty"],2); total+=line; costed_sales+=e["sales"]
        rows.append({"item":disp,"qty":e["qty"],"unit":uc,"cost":line,"sales":round(e["sales"],2)})
    small=[float(v.get("cost") or 0) for k,v in costs.items() if not k.startswith("__") and k.endswith("|SML") and float(v.get("cost") or 0)>0]
    avg_small=(sum(small)/len(small)) if small else 0.0
    mrows=[]; mtotal=0.0; mun=[]
    for mn,e in s["mods"].items():
        c,ck=_pl_cost_lookup(costs,mn,"")
        if c is None:
            base=re.sub(r'^[+\-]\s*|\s*\(.*?\)\s*$','',mn).strip()
            c,ck=_pl_cost_lookup(costs,base,"SML")
        uc=float(c.get("cost") or 0) if c else 0.0
        if c is None and re.search(r'\bSIDE\b|\bCHIPS\b|\bSLAW\b|\bSALAD\b|\bPOTATO\b|\bMAC\b|\bRINGS\b|\bCORN\b|\bGRAVY\b',mn.upper()) and avg_small>0:
            uc=avg_small; ck="avg small side"
        if uc<=0: mun.append({"item":mn,"qty":e["qty"],"sales":round(e["sales"],2)}); continue
        line=round(uc*e["qty"],2); mtotal+=line; mrows.append({"item":mn,"qty":e["qty"],"unit":round(uc,4),"cost":line,"sales":round(e["sales"],2)})
    cov=(costed_sales/all_sales) if all_sales>0 else 0.0
    return {"ok":True,"total":round(total+mtotal,2),"items_total":round(total,2),"mods_total":round(mtotal,2),
            "rows":sorted(rows,key=lambda r:-r["cost"]),"mods":sorted(mrows,key=lambda r:-r["cost"]),
            "unmatched":sorted(un,key=lambda r:-r["sales"]),"unmatched_mods":sorted(mun,key=lambda r:-r["qty"]),
            "coverage":cov,"orders":s["orders"],"sales_seen":round(all_sales,2),"costed_sales":round(costed_sales,2),
            "tax":s.get("tax",0.0),"notax":s.get("notax") or {}}

@app.route("/api/item_costs",methods=["GET","POST"])
def api_item_costs():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}; inc=d.get("costs") or {}; n=0
        with data_lock:
            cur={} if d.get("replace") else {k:v for k,v in (db.get("item_costs") or {}).items() if not k.startswith("__")}
            for k,v in inc.items():
                nm,_,var=str(k).partition("|")
                try: c=float((v.get("cost") if isinstance(v,dict) else v) or 0)
                except Exception: continue
                cur[_pl_norm(nm)+"|"+(_pl_norm(var) or "REGULAR")]={"cost":round(c,4),"recipe":((v.get("recipe") if isinstance(v,dict) else "") or "")[:80],"cat":((v.get("cat") if isinstance(v,dict) else "") or "")[:40]}; n+=1
            db["item_costs"]=cur
            db["item_costs_meta"]={"updated":datetime.now().strftime("%Y-%m-%d %H:%M"),"count":len(cur),"source":str(d.get("source") or "")[:120]}
            save_data(db)
        return jsonify({"ok":True,"loaded":n,"total":len(cur)})
    return jsonify({"costs":{k:v for k,v in (db.get("item_costs") or {}).items() if not k.startswith("__")},"meta":db.get("item_costs_meta") or {}})


# ── UTILITIES FROM THE REAL BILLS (25 Oct). Electricity and gas used to be flat guesses ($600 / $235 a week).
#    Now: read AGL's bill emails in info@ (period, days, new charges), and charge each report the average
#    daily cost of the latest bills (3 monthly electricity bills, 2 bi-monthly gas bills) x days in the period.
#    Cached 12 h. If no bills can be read, the flat amount in Settings is used, as before. ──
_PL_UTIL={"ts":0,"data":None}
def _pl_utilities():
    if _PL_UTIL["data"] is not None and time.time()-_PL_UTIL["ts"]<12*3600: return _PL_UTIL["data"]
    bills=[]
    try:
        th=(_gmail_search({"query":'from:agl.com.au subject:"Your AGL" bill newer_than:200d',"pageSize":15}) or {}).get("threads") or []
        for t in th:
            subj=((t.get("messages") or [{}])[0].get("subject") or "")
            kind=("gas" if re.search(r'\bgas\b',subj,re.I) else "elec" if re.search(r'electricity',subj,re.I) else None)
            if not kind: continue
            msgs=(_gmail_thread({"threadId":t["id"]}) or {}).get("messages") or []
            txt=" ".join((m.get("plaintext_body") or "")+" "+re.sub(r'<[^>]+>',' ',m.get("htmlBody") or "") for m in msgs)
            txt=re.sub(r'\s+',' ',txt.replace("&nbsp;"," "))
            pm=re.search(r'Bill period (\d{1,2} \w{3} \d{4}) to (\d{1,2} \w{3} \d{4}) \((\d+) days\)',txt)
            cm=(re.search(r'New charges:? \$([\d,]+\.\d\d)',txt) or re.search(r'Direct Debit amount \$([\d,]+\.\d\d)',txt)
                or re.search(r'(?:Total|Amount) due:? \$([\d,]+\.\d\d)',txt))
            if not pm or not cm: continue
            bills.append({"kind":kind,"start":pm.group(1),"end":pm.group(2),"days":int(pm.group(3)),"amt":float(cm.group(1).replace(",","")),
                          "end_d":datetime.strptime(pm.group(2),"%d %b %Y").date().isoformat()})
    except Exception as e:
        print("pl utilities:",e)
    out={}
    for kind,n in (("elec",3),("gas",2)):
        b=sorted({x["end_d"]:x for x in bills if x["kind"]==kind}.values(),key=lambda x:x["end_d"])[-n:]   # one per bill period, newest n
        dd=sum(x["days"] for x in b)
        if dd>0: out[kind]={"daily":round(sum(x["amt"] for x in b)/dd,4),"bills":b,"days":dd,"from":b[0]["start"],"to":b[-1]["end"]}
    _PL_UTIL["data"]=out; _PL_UTIL["ts"]=time.time()
    return out

# ── REAL BANK FEED (23 Nov, Marcel: "no guesses, real numbers") ──
# PocketSmith holds the CommBank business account + both Amex cards, sorted into "Biz – ..." categories
# (C:\Users\User\BrunosServer\pocketsmith-sort, re-sorted every Monday 6am). The weekly/monthly report takes from it:
#   purchases with no PDF invoice (Aldi, Costco, Fiesta, Brayco, Chef's Hat, Woolworths...) = what was actually paid
#   variable bills (EatClub debit, Rays Cleaning, repairs & equipment) = what was actually paid that week
#   rubbish (JJ Richards) and rates/water = the actual bills of the last 26 weeks, spread per week
# Key: db["pocketsmith_key"] or the Desktop file Marcel created. No key / feed down -> error shown, nothing guessed.
_PS_KEYFILE=r"C:\Users\User\Desktop\pocketsmith_key.txt"; _PS_USER=957978; _PS_CACHE={}
_PS_BIZ_ACCTS=("Business Transaction Account","American Express Qantas Business Rewards Card","American Express Platinum Business Card")
# suppliers whose invoices are read from Drive -> never also counted from the bank (no double counting)
_PS_INV_SUPPLIERS=re.compile(r"ZOGHAIB|UNITED FOOD|BAIADA|RUSSEL|FRUIT TALK|FRESHO|MELBOURNE MEAT|CHEF.?S PANTRY|PREPFRESH|\bCFM\b|ASAHI|MADDENS|FEEL ?GOOD|MELBOURNE CHILLI|G AND W|G & W|GNW",re.I)
def _ps_key():
    k=(db.get("pocketsmith_key") or "").strip()
    if not k:
        try: k=open(_PS_KEYFILE,encoding="utf-8-sig").read().strip()
        except Exception: k=""
    return k
def _ps_tx(d0,d1):
    ck=(d0.isoformat(),d1.isoformat()); hit=_PS_CACHE.get(ck)
    if hit and time.time()-hit[0]<600: return hit[1]
    k=_ps_key()
    if not k: raise RuntimeError("no PocketSmith key")
    out=[]; page=1
    while page<40:
        u="https://api.pocketsmith.com/v2/users/%d/transactions?start_date=%s&end_date=%s&per_page=100&page=%d"%(_PS_USER,d0.isoformat(),d1.isoformat(),page)
        req=urllib.request.Request(u,headers={"X-Developer-Key":k,"Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=40,context=SSL_CTX) as r:
            d=json.loads(r.read().decode()); link=r.headers.get("Link","") or ""
        out+=d
        if 'rel="next"' not in link or not d: break
        page+=1
    out=[t for t in out if ((t.get("transaction_account") or {}).get("name") in _PS_BIZ_ACCTS)]
    _PS_CACHE[ck]=(time.time(),out)
    return out
def _ps_short(p):
    p=re.sub(r",.*|\s{2,}.*|\*.*$","",str(p or "")).strip()
    return re.sub(r"^(Direct Debit \d+ |Transfer To |Transfer to )","",p)[:42] or "?"
def _pl_bank(d0,d1):
    # what was really paid from the business bank + Amex between d0 and d1
    tx=_ps_tx(d0,d1)
    pur={}; bills={}
    for t in tx:
        amt=-float(t.get("amount") or 0)            # spending positive
        cat=((t.get("category") or {}).get("title") or ""); pay=str(t.get("payee") or ""); P=pay.upper()
        if re.search(r"RAYS CLEAN",P): bills.setdefault("Rays Cleaning",[]).append(amt); continue
        if re.search(r"EATCLUB",P) and amt>0: bills.setdefault("EatClub (weekly debit)",[]).append(amt); continue
        if cat=="Biz – Equipment & Repairs": bills.setdefault("Repairs & equipment: "+_ps_short(pay),[]).append(amt); continue
        if cat in ("Biz – Food & Produce","Biz – Drinks","Biz – Packaging & Cleaning"):
            if _PS_INV_SUPPLIERS.search(P) or re.search(r"RICHARDS",P): continue
            pur.setdefault(_ps_short(pay),[]).append(amt)
    f=lambda m:sorted([{"vendor":k,"amt":round(sum(v),2),"n":len(v)} for k,v in m.items() if abs(sum(v))>=0.005],key=lambda x:-x["amt"])
    return {"purchases":f(pur),"bills":f(bills)}
def _pl_bank_fixed(ref_end,days):
    # rubbish + rates/water: the ACTUAL bills paid in the 26 weeks before the period, spread per day
    d1=ref_end; d0=d1-timedelta(days=182); tx=_ps_tx(d0,d1); rub=rat=0.0
    for t in tx:
        a=-float(t.get("amount") or 0); P=str(t.get("payee") or "").upper()
        if a<=0: continue
        if re.search(r"J\.?\s?J\.? RICHARDS",P): rub+=a
        elif re.search(r"KINGSTON C|SE WATER|SOUTH EAST WATER",P) or (re.search(r"EST8",P) and re.search(r"RATES|WATER|SEW",P)): rat+=a
    return [{"name":"Rubbish - JJ Richards (actual bills, last 26 wks: %s)"%_pl_money(rub),"amt":round(rub/182*days,2)},
            {"name":"Rates & water (actual bills, last 26 wks: %s)"%_pl_money(rat),"amt":round(rat/182*days,2)}]
_PL_OH_V2=[["Point of sale",74.31],["loans",419.23],["Rent",1829.31],["Acounting",177.69],["Electricty",600],["Gas",235],
           ["Phone",13.85],["xero",37.38],["internet",22.85],["insurance",344.41],["gst",2000]]
def _pl_compute(kind,ref=None):
    # kind: daily (that day; today so far if today) | weekly (last complete Mon-Sun) | monthly (last month).
    today=datetime.now().date()
    if kind=="weekly":
        mon=ref or (today-timedelta(days=today.weekday()+7)); d0=mon; d1=mon+timedelta(days=6)
        label="Week %s – %s"%(d0.strftime("%a %d %b"),d1.strftime("%a %d %b %Y"))
    elif kind=="monthly":
        first=ref or (today.replace(day=1)-timedelta(days=1)).replace(day=1); d0=first
        d1=(first.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1)
        label=d0.strftime("%B %Y")
    else:
        kind="daily"; d0=d1=(ref or today); label=d0.strftime("%A %d %B %Y")
        if d0==today: label+=" (so far, to %s)"%datetime.now().strftime("%H:%M")
    days=(d1-d0).days+1
    R={"kind":kind,"label":label,"start":d0.isoformat(),"end":d1.isoformat(),"days":days,
       "generated":datetime.now().strftime("%a %d %b %Y %H:%M"),"notes":[],"errors":[]}
    # ── SALES ──
    try: sq=_pl_square_sales(d0,d1)
    except Exception as e: sq={"ok":False,"error":str(e)[:150]}
    if not sq.get("ok"): R["errors"].append("Square sales: "+str(sq.get("error")))
    try: dg=_pl_delivery_gross(d0,d1)
    except Exception as e: dg={"ok":False,"error":str(e)[:150],"uber":0.0,"doordash":0.0,"uber_orders":0,"doordash_orders":0}
    if not dg.get("ok"): R["errors"].append("Delivery orders: "+str(dg.get("error")))
    uber_est=round(dg["uber"]*0.70,2); dd_est=round(dg["doordash"]*0.70,2)
    uber=uber_est; dd=dd_est; ulab="est. 70%% of $%s gross"%("{:,.0f}".format(dg["uber"])); dlab="est. 70%% of $%s gross"%("{:,.0f}".format(dg["doordash"]))
    ureal=dreal=False; audit=[]; stmt=None
    if kind=="weekly":
        po=_pl_week_payouts(d0)
        if po.get("uber") is not None: uber=po["uber"]; ureal=True; ulab="real payout email"
        else: R["notes"].append("No Uber Eats payout email found for this week (checked inbox, spam and trash) - using 70% of Square gross.")
        if po.get("doordash") is not None: dd=po["doordash"]; dreal=True; dlab="real payout email"
        else: R["notes"].append("No DoorDash payment email found for this week - using 70% of Square gross.")
        for k in ("uber_err","dd_err"):
            if po.get(k): R["errors"].append("Payout emails: "+po[k])
        audit=[{"week":d0.strftime("%d %b")+"-"+d1.strftime("%d %b"),"uber":uber,"uber_real":ureal,"dd":dd,"dd_real":dreal,"share":1.0}]
    elif kind=="monthly":
        wk=_pl_delivery_weeks(d0,d1); audit=wk["rows"]
        stmt=_pl_uber_month_statement(d0)
        if stmt:
            uber=stmt["net"]; ureal=True; ulab="Uber's own %s statement"%d0.strftime("%B")
            R["notes"].append("Uber Eats %s = Uber's consolidated monthly statement: sales %s, fees %s, chargebacks/adjustments %s%s -> net %s."%(d0.strftime("%B"),_pl_money(stmt["earnings"]),_pl_money(stmt["fees"]),_pl_money(stmt["amendments"]),(", marketing %s"%_pl_money(stmt["marketing"])) if stmt.get("marketing") else "",_pl_money(stmt["net"])))
        else:
            uber=wk["uber"]; ureal=(wk["uber_real"]==wk["weeks"]); ulab=("real payout emails, %d of %d weeks%s"%(wk["uber_real"],wk["weeks"],"" if ureal else " (rest estimated)"))
            if not ureal: R["notes"].append("Uber Eats: no monthly statement email yet and %d of %d weeks have no payout email - those weeks use 70%% of Square gross."%(wk["weeks"]-wk["uber_real"],wk["weeks"]))
        dd=wk["dd"]; dreal=(wk["dd_real"]==wk["weeks"]); dlab=("real payment emails, %d of %d weeks%s"%(wk["dd_real"],wk["weeks"],"" if dreal else " (rest estimated)"))
        if not dreal: R["notes"].append("DoorDash: %d of %d weeks have no payment email - those weeks use 70%% of Square gross."%(wk["weeks"]-wk["dd_real"],wk["weeks"]))
        R["notes"].append("Weeks that straddle the month edges are counted by the days inside the month.")
    else:
        R["notes"].append("Uber Eats / DoorDash are shown as 70% of gross (their payout emails are weekly, so a daily real figure doesn't exist).")
    R["sales"]={"card":sq.get("card",0.0),"card_count":sq.get("card_count",0),"cash":sq.get("cash",0.0),"cash_count":sq.get("cash_count",0),
                "uber":round(uber,2),"uber_real":ureal,"uber_label":ulab,"uber_gross":dg["uber"],"uber_orders":dg["uber_orders"],
                "doordash":round(dd,2),"doordash_real":dreal,"doordash_label":dlab,"doordash_gross":dg["doordash"],"doordash_orders":dg["doordash_orders"],
                "audit":audit,"statement":stmt}
    R["sales"]["total"]=round(R["sales"]["card"]+R["sales"]["cash"]+uber+dd,2)
    man=_pl_manual(d0,d1,days,kind); R["manual"]=man
    R["sales"]["manual"]=man["income"]; R["sales"]["total"]=round(R["sales"]["total"]+man["income"],2)
    # ── COST OF GOODS: (1) SOLD, from recipes x actual Square line items — the profit line;
    #                   (2) supplier invoices received in the period — shown as purchases, for reference ──
    booked=[]
    try:
        booked,bst=_pl_scan_bills()
        inp=[b for b in booked if R["start"]<=b["date"]<=R["end"]]
        byv={}
        for b in inp: byv[b["vendor"]]=byv.get(b["vendor"],0.0)+b["amt"]
        rows_c=sorted([{"vendor":k,"amt":round(v,2)} for k,v in byv.items()],key=lambda x:-x["amt"])
        if bst.get("unreadable"): R["notes"].append("%d invoice PDF(s) in Drive have no readable text (scanned photos) and can't be totalled."%bst["unreadable"])
        if bst.get("skipped_time"): R["notes"].append("Invoice scan ran out of time — %d new file(s) will be read next run."%bst["skipped_time"])
    except Exception as e:
        rows_c=[]; byv={}; inp=[]; bst={}; R["errors"].append("Invoices (Drive): "+str(e)[:150])
    if man["cogs"]: rows_c.append({"vendor":"Manual entries (Books page)","amt":man["cogs"]})
    R["purchases"]={"total":round(sum(byv.values())+man["cogs"],2),"rows":rows_c,"count":len(inp),"scan":bst}
    try: rc=_pl_recipe_cogs(d0,d1)
    except Exception as e: rc={"ok":False,"error":str(e)[:150]}
    if kind in ("weekly","monthly"):
        # 23 Nov (Marcel): weekly/monthly food cost = what was actually BOUGHT in the period (supplier invoices dated
        # in it) + an allowance for suppliers that never send a PDF invoice (supermarkets, cash-and-carry, G&W paper
        # invoices), from the bank/Amex averages. The recipe figure is kept underneath as a check, not the profit line.
        nrows=[]
        try:
            bk=_pl_bank(d0,d1); R["bank"]=bk
            for r in bk["purchases"]: nrows.append({"vendor":"%s (paid, no invoice%s)"%(r["vendor"],", x%d"%r["n"] if r["n"]>1 else ""),"amt":r["amt"],"bank":True})
        except Exception as e:
            R["bank"]=None; R["errors"].append("Bank feed (PocketSmith) unavailable - purchases without an invoice are NOT included: "+str(e)[:120])
        crow=list(rows_c)+nrows
        R["cogs"]={"total":round(R["purchases"]["total"]+sum(r["amt"] for r in nrows),2),"method":"purchases","count":len(inp),"scan":bst,"rows":crow}
        R["purchases"]["skipped"]=[x for x in (bst.get("skipped_files") or []) if R["start"]<=x["date"]<=R["end"]]
        R["notes"].append("Purchases = supplier invoices and credit notes dated in this period (Drive invoices folder) plus what was actually paid from the business bank/Amex to suppliers that don't send invoices (%s, from PocketSmith). G&W paper invoices that never reach Drive are not counted - ask G&W to email them."%_pl_money(sum(r["amt"] for r in nrows)))
    elif rc.get("ok") and rc.get("coverage",0)>=0.5:
        R["cogs"]={"total":rc["total"],"method":"recipes","recipe":rc,"count":len(rc["rows"]),"scan":bst,
                   "rows":[{"vendor":"%g x %s @ %s"%(r["qty"],r["item"],_pl_money(r["unit"])),"amt":r["cost"]} for r in rc["rows"][:14]]}
        if rc["mods_total"]: R["cogs"]["rows"].append({"vendor":"Sauces / pack sides / add-ons (%d kinds)"%len(rc["mods"]),"amt":rc["mods_total"]})
        R["notes"].append("Cost of goods sold = every item Square sold in the period x its recipe cost (ex GST, from your Food Cost Calc sheet): %d orders, %.0f%% of item sales costed.%s"%(rc["orders"],rc["coverage"]*100,(" %d item(s) have no recipe cost yet - see NOT COSTED."%len(rc["unmatched"])) if rc["unmatched"] else ""))
    else:
        why=rc.get("error") or ("only %.0f%% of item sales have a recipe cost"%(rc.get("coverage",0)*100))
        R["errors"].append("Recipe costing unavailable (%s) - cost of goods shown from supplier invoices instead."%why)
        if kind=="daily":
            w0=d0-timedelta(days=28); w1=d0-timedelta(days=1)
            inv28=sum(b["amt"] for b in booked if w0.isoformat()<=b["date"]<=w1.isoformat())
            sales28=0.0
            try:
                s28=_pl_square_sales(w0,w1); g28=_pl_delivery_gross(w0,w1)
                sales28=float(s28.get("card",0) or 0)+float(s28.get("cash",0) or 0)+0.70*(float(g28.get("uber",0) or 0)+float(g28.get("doordash",0) or 0))
            except Exception: pass
            ratio=(inv28/sales28) if (sales28>0 and inv28>0) else 0.0
            R["cogs"]={"total":round(ratio*R["sales"]["total"],2),"method":"ratio","count":len(inp),"scan":bst,"rows":[{"vendor":"Cost of goods sold - est. %.0f%% of today's sales (4-week invoice/sales ratio)"%(ratio*100),"amt":round(ratio*R["sales"]["total"],2)}]}
        else:
            R["cogs"]={"total":R["purchases"]["total"],"method":"invoices","count":len(inp),"scan":bst,"rows":rows_c}
    # ── LABOUR ──
    try: w=_pl_wages(d0,d1)
    except Exception as e: w={"ok":False,"error":str(e)[:150],"wages":0.0,"super":0.0,"rows":[],"open_shifts":0}
    if not w.get("ok"): R["errors"].append("Wages (Square timecards): "+str(w.get("error")))
    mark_w=float(((db.get("books_fin") or {}).get("mark_weekly") or 0) or 0); mark=round(mark_w*days/7.0,2)
    R["labour"]={"wages":w.get("wages",0.0),"super":w.get("super",0.0),"owner":mark,"manual":man["wage"],"rows":w.get("rows",[]),"open_shifts":w.get("open_shifts",0)}
    R["labour"]["total"]=round(R["labour"]["wages"]+R["labour"]["super"]+mark+man["wage"],2)
    if w.get("open_shifts"): R["notes"].append("%d shift(s) still clocked in (not counted until clocked out)."%w["open_shifts"])
    # ── OVERHEADS (weekly figures, prorated by days) ──
    bf=(db.get("books_fin") or {}); fo=(bf.get("fixed_oh") or [])
    if bf.get("oh_ver")!=2 and kind in ("weekly","monthly"): fo=_PL_OH_V2   # 23 Nov: consulting $0, rent $7,927/mo; rubbish/rates/EatClub/repairs/cleaning from the bank feed
    try: util=_pl_utilities()
    except Exception: util={}
    # GST: what Square recorded on this period's sales, less the credits you claim on purchases. The credit share is
    # taken from your last BAS (Jul-Sep 2026: 17,776.57 paid / 46,111.08 collected) - books_fin.gst_credit_ratio overrides.
    gst_ratio=float(bf.get("gst_credit_ratio") or (17776.57/46111.08))
    gst_real=bool(rc.get("ok")) and float(rc.get("tax") or 0)>0
    rows=[]
    for it in fo:
        try:
            nm=str(it[0]); amt=round(float(it[1])*days/7.0,2)
            if re.match(r'^\s*electric',nm,re.I) and util.get("elec"):
                u=util["elec"]; rows.append({"name":"Electricity (AGL bills %s - %s, avg %s/day)"%(u["from"],u["to"],_pl_money(u["daily"])),"amt":round(u["daily"]*days,2)}); continue
            if re.match(r'^\s*gas\s*$',nm,re.I) and util.get("gas"):
                u=util["gas"]; rows.append({"name":"Gas (AGL bills %s - %s, avg %s/day)"%(u["from"],u["to"],_pl_money(u["daily"])),"amt":round(u["daily"]*days,2)}); continue
            if re.match(r'^\s*gst\s*$',nm,re.I) and gst_real:
                col=float(rc["tax"]); net=round(col*(1-gst_ratio),2)
                rows.append({"name":"GST to pay ATO (Square GST on sales %s, less %.0f%% credits as per last BAS)"%(_pl_money(col),gst_ratio*100),"amt":net}); continue
            rows.append({"name":nm,"amt":amt})
        except Exception: pass
    if gst_real and rc.get("notax"):
        nt=sum(rc["notax"].values())
        if nt>0: R["notes"].append("Square recorded NO GST on %s of sales (%s). If those items are taxable, the GST owed is about %s more - worth checking with your accountant."%(_pl_money(nt),", ".join("%s %s"%(k,_pl_money(v)) for k,v in sorted(rc["notax"].items(),key=lambda x:-x[1])),_pl_money(nt/11.0)))
    if kind in ("weekly","monthly"):
        try:
            rows+=_pl_bank_fixed(d0-timedelta(days=1),days)
            for r in ((R.get("bank") or {}).get("bills") or []): rows.append({"name":r["vendor"]+(" (x%d)"%r["n"] if r["n"]>1 else "")+" - paid","amt":r["amt"]})
        except Exception as e: R["errors"].append("Bank feed (PocketSmith) - rubbish/rates not included: "+str(e)[:120])
    if man["other"]: rows.append({"name":"Manual entries (Books page)","amt":man["other"]})
    R["overheads"]={"total":round(sum(r["amt"] for r in rows),2),"rows":rows}
    # ── PROFIT ──
    S=R["sales"]["total"]; C=R["cogs"]["total"]; L=R["labour"]["total"]; O=R["overheads"]["total"]
    R["profit"]={"gross":round(S-C,2),"net":round(S-C-L-O,2),"margin":(round((S-C-L-O)/S*100,1) if S else 0.0)}
    return R

def _pl_money(v):
    try: v=float(v)
    except Exception: v=0.0
    return ("-$%s" if v<0 else "$%s")%("{:,.2f}".format(abs(v)))
def _pl_pct(v,S):
    try: return "%.0f%%"%(float(v)/float(S)*100) if S else ""
    except Exception: return ""

def _pl_html(R):
    S=R["sales"]; C=R["cogs"]; L=R["labour"]; O=R["overheads"]; P=R["profit"]; tot=S["total"]
    esc=lambda x:str(x).replace("&","&amp;").replace("<","&lt;")
    row=lambda a,b,c="",bold=False,ind=False: ('<tr><td style="padding:5px 8px;%s%s">%s</td><td style="padding:5px 8px;text-align:right;white-space:nowrap;%s">%s</td><td style="padding:5px 8px;text-align:right;color:#888;white-space:nowrap;">%s</td></tr>'
        %("font-weight:700;" if bold else "","padding-left:22px;color:#555;" if ind else "",esc(a),"font-weight:700;" if bold else "",esc(b),esc(c)))
    head=lambda t:'<tr><td colspan="3" style="padding:10px 8px 4px;font-size:12px;letter-spacing:.08em;color:#b45309;font-weight:800;border-bottom:2px solid #f59e0b;">%s</td></tr>'%esc(t)
    netcol="#15803d" if P["net"]>=0 else "#b91c1c"
    H=['<div style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;max-width:640px;margin:0 auto;color:#111;">',
       '<div style="background:#f59e0b;color:#111;padding:16px 18px;border-radius:10px 10px 0 0;"><div style="font-size:13px;letter-spacing:.1em;font-weight:800;">BRUNO\'S CHICKEN SHOP · %s PROFIT REPORT</div><div style="font-size:20px;font-weight:800;margin-top:4px;">%s</div></div>'%(R["kind"].upper(),esc(R["label"])),
       '<div style="border:1px solid #e5e7eb;border-top:0;padding:14px 18px;border-radius:0 0 10px 10px;background:#fff;">',
       '<div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:8px;">',
       '<div style="flex:1;min-width:140px;background:#fffbeb;border:1px solid #fde68a;border-radius:8px;padding:10px;"><div style="font-size:11px;color:#92400e;letter-spacing:.08em;">TOTAL SALES</div><div style="font-size:22px;font-weight:800;">%s</div></div>'%_pl_money(tot),
       '<div style="flex:1;min-width:140px;background:%s;border:1px solid %s;border-radius:8px;padding:10px;"><div style="font-size:11px;color:%s;letter-spacing:.08em;">NET PROFIT (what\'s left)</div><div style="font-size:22px;font-weight:800;color:%s;">%s</div><div style="font-size:11px;color:#666;">%s margin</div></div>'%("#f0fdf4" if P["net"]>=0 else "#fef2f2","#bbf7d0" if P["net"]>=0 else "#fecaca",netcol,netcol,_pl_money(P["net"]),("%.1f%%"%P["margin"])),
       '</div><table style="width:100%;border-collapse:collapse;font-size:14px;">',
       head("SALES"),
       row("Card (net in bank, after Square fees)",_pl_money(S["card"]),"%d txns"%S["card_count"],ind=True),
       row("Cash",_pl_money(S["cash"]),"%d txns"%S["cash_count"],ind=True),
       row("Uber Eats ("+S.get("uber_label","")+")",_pl_money(S["uber"]),"%d orders"%S["uber_orders"],ind=True),
       row("DoorDash ("+S.get("doordash_label","")+")",_pl_money(S["doordash"]),"%d orders"%S["doordash_orders"],ind=True)]
    if S.get("manual"): H.append(row("Manual income entries (Books page)",_pl_money(S["manual"]),"",ind=True))
    H+=[row("Total sales",_pl_money(tot),"",bold=True),
       head("PURCHASES (what you bought - supplier invoices)" if C.get("method")=="purchases" else "COST OF GOODS SOLD"+(" (from your recipes)" if C.get("method")=="recipes" else " (what you bought - supplier invoices)" if C.get("method")=="invoices" else " (estimate)"))]
    for r in C["rows"][:20]: H.append(row(r["vendor"],_pl_money(r["amt"]),"",ind=True))
    if not C["rows"]: H.append(row("Nothing sold / no costs in this period","$0.00","",ind=True))
    H.append(row("Total purchases" if C.get("method")=="purchases" else "Total cost of goods sold",_pl_money(C["total"]),_pl_pct(C["total"],tot)+" of sales",bold=True))
    sk=(R.get("purchases") or {}).get("skipped") or []
    if sk:
        H.append(head("NOT COUNTED - other PDFs in the invoices folder this period (bills, quotes, unknown suppliers) - check none are food/packaging"))
        for x in sk[:25]: H.append(row(x["title"]+(" (scanned - no text)" if x["why"]=="unreadable" else ""),x["date"],"",ind=True))
        if len(sk)>25: H.append(row("... and %d more"%(len(sk)-25),"","",ind=True))
    if C.get("recipe_total") is not None:
        H.append(row("Check: recipe cost of items sold (%.0f%% costed)"%((C.get("recipe_coverage") or 0)*100),_pl_money(C["recipe_total"]),_pl_pct(C["recipe_total"],tot)+" of sales",ind=True))
    rc=C.get("recipe") or {}
    if rc.get("unmatched"):
        H.append(head("NOT COSTED - sold but no recipe cost yet (add these to the cost list)"))
        for r in rc["unmatched"][:14]: H.append(row("%g x %s"%(r["qty"],r["item"]),_pl_money(r["sales"])+" sales","",ind=True))
        if len(rc["unmatched"])>14: H.append(row("... and %d more"%(len(rc["unmatched"])-14),"","",ind=True))
    if rc: H.append('<tr><td colspan="3" style="padding:4px 8px;font-size:11px;color:#888;">Recipe coverage: %.0f%% of item sales costed (%s of %s) - %d orders.</td></tr>'%(rc.get("coverage",0)*100,_pl_money(rc.get("costed_sales",0)),_pl_money(rc.get("sales_seen",0)),rc.get("orders",0)))
    P_=R.get("purchases") or {}
    if (P_.get("rows") or P_.get("total")) and C.get("method")!="purchases":
        H.append(head("SUPPLIER INVOICES RECEIVED (what you bought this period - reference, not the profit line)"))
        for r in (P_.get("rows") or [])[:12]: H.append(row(r["vendor"],_pl_money(r["amt"]),"",ind=True))
        H.append(row("Total invoices received",_pl_money(P_.get("total",0)),"",bold=True))
    H.append(head("WAGES & LABOUR"))
    for r in L["rows"][:14]: H.append(row(r["name"],_pl_money(r["amt"]),"%.1f h"%r["hours"],ind=True))
    H.append(row("Staff wages",_pl_money(L["wages"]),_pl_pct(L["wages"],tot),ind=True))
    H.append(row("Super (12%)",_pl_money(L["super"]),"",ind=True))
    if L["owner"]: H.append(row("Mark (subcontractor, no super)",_pl_money(L["owner"]),"",ind=True))
    if L.get("manual"): H.append(row("Manual wage entries (Books page)",_pl_money(L["manual"]),"",ind=True))
    H.append(row("Total labour",_pl_money(L["total"]),_pl_pct(L["total"],tot),bold=True))
    H.append(head("BILLS & OVERHEADS (prorated %d day%s)"%(R["days"],"" if R["days"]==1 else "s")))
    for r in O["rows"]: H.append(row(r["name"],_pl_money(r["amt"]),"",ind=True))
    H.append(row("Total bills & overheads",_pl_money(O["total"]),_pl_pct(O["total"],tot),bold=True))
    if S.get("audit"):
        H.append(head("PAYOUT EMAILS USED (Uber Eats / DoorDash)"))
        for r in S["audit"]:
            H.append(row("Week "+r["week"]+(" (%d%% in period)"%int(r["share"]*100) if r["share"]<1 else ""),
                         "Uber "+_pl_money(r["uber"])+(" real" if r["uber_real"] else " EST"),
                         "DoorDash "+_pl_money(r["dd"])+(" real" if r["dd_real"] else " EST"),ind=True))
        if S.get("statement"): H.append(row("Uber monthly statement used for the Uber total",_pl_money(S["statement"]["net"]),"",ind=True))
    H.append(head("PROFIT"))
    H.append(row("Gross profit (sales − purchases)" if C.get("method")=="purchases" else "Gross profit (sales − cost of goods)",_pl_money(P["gross"]),_pl_pct(P["gross"],tot)))
    H.append('<tr><td style="padding:8px;font-weight:800;font-size:16px;">NET PROFIT — what\'s left</td><td style="padding:8px;text-align:right;font-weight:800;font-size:16px;color:%s;">%s</td><td style="padding:8px;text-align:right;color:#888;">%.1f%%</td></tr>'%(netcol,_pl_money(P["net"]),P["margin"]))
    H.append('</table>')
    if R["notes"] or R["errors"]:
        H.append('<div style="margin-top:12px;font-size:12px;color:#555;line-height:1.5;">')
        for n in R["errors"]: H.append('<div style="color:#b91c1c;">⚠ %s</div>'%esc(n))
        for n in R["notes"]: H.append('<div>· %s</div>'%esc(n))
        H.append('</div>')
    sc=(C.get("scan") or {})
    if sc: H.append('<div style="margin-top:8px;font-size:11px;color:#999;">Invoice scan: %s PDFs in Drive, %s totalled, %s new read this run%s. Generated %s.</div>'%(sc.get("pdfs",0),sc.get("booked",0),sc.get("read",0),(", %d unreadable"%sc["unreadable"]) if sc.get("unreadable") else "",esc(R["generated"])))
    try:   # AI camera checks — how much Gemini this period cost + whether the key still works (Marcel asked for regular checks)
        hist=list(db.get("gem_daily") or []); n=max(1,int(R.get("days") or 1)); per=hist[-n:]
        calls=sum(int(h.get("calls") or 0) for h in per) if per else ROTCAM.get("calls_today",0)
        gh=_gem_ping(); gtxt=("key OK" if gh[0] else ("<b style=\"color:#b91c1c\">KEY PROBLEM: %s</b>"%esc(gh[1])))
        H.append('<div style="margin-top:8px;font-size:11px;color:#999;">AI camera checks (Gemini): %s calls &asymp; $%.2f this period &middot; %s &middot; <a href="%s">usage &amp; billing</a></div>'%(calls,calls*_GEM_COST_PER_CALL,gtxt,_GEM_BILLING_URL))
    except Exception: pass
    H.append('</div></div>')
    return "".join(H)

def _pl_text(R):
    S=R["sales"]; C=R["cogs"]; L=R["labour"]; O=R["overheads"]; P=R["profit"]
    Ls=["BRUNO'S — %s PROFIT REPORT — %s"%(R["kind"].upper(),R["label"]),"",
        "SALES            %s"%_pl_money(S["total"]),"  card %s · cash %s · uber %s%s · doordash %s%s"%(_pl_money(S["card"]),_pl_money(S["cash"]),_pl_money(S["uber"])," (real)" if S["uber_real"] else " (est)",_pl_money(S["doordash"])," (real)" if S["doordash_real"] else " (est)"),
        ("PURCHASES        %s  (%s)" if C.get("method")=="purchases" else "COST OF GOODS    %s  (%s)")%(_pl_money(C["total"]),{"recipes":"from recipes x items sold","invoices":"supplier invoices","purchases":"supplier invoices + no-invoice allowance","ratio":"4-week ratio estimate"}.get(C.get("method"),"")),
        "INVOICES RECV'D  %s"%_pl_money((R.get("purchases") or {}).get("total",0)),
        "LABOUR           %s  (wages %s + super %s + owner %s)"%(_pl_money(L["total"]),_pl_money(L["wages"]),_pl_money(L["super"]),_pl_money(L["owner"])),
        "BILLS/OVERHEADS  %s"%_pl_money(O["total"]),"",
        "GROSS PROFIT     %s"%_pl_money(P["gross"]),
        "NET PROFIT       %s  (%.1f%% margin)"%(_pl_money(P["net"]),P["margin"]),""]
    for r in (S.get("audit") or []): Ls.append("  week %s: uber %s%s | doordash %s%s"%(r["week"],_pl_money(r["uber"])," (real)" if r["uber_real"] else " (est)",_pl_money(r["dd"])," (real)" if r["dd_real"] else " (est)"))
    for n in R["errors"]: Ls.append("WARNING: "+n)
    for n in R["notes"]: Ls.append("- "+n)
    return "\n".join(Ls)

def send_email_html(to,subject,html,text=""):
    from email.mime.multipart import MIMEMultipart
    cfg=db.get("email_config",{}) or {}
    if not cfg.get("smtp_user"): raise Exception("Email not configured")
    sender=cfg.get("from_addr") or cfg["smtp_user"]
    tos=[t for t in re.split(r'[,;\s]+',(to or "")) if t] or [cfg["smtp_user"]]
    msg=MIMEMultipart("alternative"); msg["Subject"]=subject; msg["From"]=sender; msg["To"]=", ".join(tos)
    msg.attach(MIMEText(text or re.sub(r'<[^>]+>',' ',html),"plain","utf-8")); msg.attach(MIMEText(html,"html","utf-8"))
    with smtplib.SMTP(cfg.get("smtp_host","smtp.gmail.com"),cfg.get("smtp_port",587),timeout=30) as sm:
        sm.ehlo();sm.starttls(context=SSL_CTX);sm.login(cfg["smtp_user"],cfg["smtp_pass"]);sm.sendmail(sender,tos,msg.as_string())
    return tos

def _pl_send(kind,to=None,ref=None):
    with _pl_lock:
        try:
            R=_pl_compute(kind,ref)
        except Exception as e:
            return {"ok":False,"error":"compute failed: %s"%str(e)[:200]}
        subj="Bruno's — %s profit · %s · Net %s"%({"daily":"Daily","weekly":"Weekly","monthly":"Monthly"}[R["kind"]],R["label"].split(" (")[0],_pl_money(R["profit"]["net"]))
        try: tos=send_email_html(to or ((db.get("pl_config") or {}).get("to") or ""),subj,_pl_html(R),_pl_text(R))
        except Exception as e:
            return {"ok":False,"error":"email failed: %s"%str(e)[:200],"summary":_pl_text(R)[:300]}
        try:
            with data_lock:
                pr=dict(db.get("pl_reports") or {}); last=dict(pr.get("last") or {})
                last[R["kind"]]={"period":R["start"],"label":R["label"],"at":datetime.now().strftime("%d/%m %H:%M"),"to":", ".join(tos),"net":R["profit"]["net"]}
                hist=list(pr.get("history") or []); hist.append({"kind":R["kind"],"label":R["label"],"start":R["start"],"end":R["end"],"sales":R["sales"]["total"],"cogs":R["cogs"]["total"],"labour":R["labour"]["total"],"overheads":R["overheads"]["total"],"net":R["profit"]["net"],"at":datetime.now().strftime("%Y-%m-%d %H:%M")})
                pr["last"]=last; pr["history"]=hist[-120:]; db["pl_reports"]=pr; save_data(db)
        except Exception: pass
        summ="sales %s, cogs %s, labour %s, bills %s -> NET %s"%(_pl_money(R["sales"]["total"]),_pl_money(R["cogs"]["total"]),_pl_money(R["labour"]["total"]),_pl_money(R["overheads"]["total"]),_pl_money(R["profit"]["net"]))
        # ASCII only: the Windows console can't encode arrows and a print() UnicodeEncodeError here turned a
        # successfully sent report into an HTTP 500 (9 Sep, first live run)
        try: print("Profit report (%s) sent to %s - %s"%(R["kind"],tos,summ))
        except Exception: pass
        return {"ok":True,"to":", ".join(tos),"summary":summ,"net":R["profit"]["net"],"label":R["label"]}

def pl_report_loop():
    # Daily at daily_time (that day), weekly on weekly_day at weekly_time (last Mon-Sun), monthly on the 1st
    # (last month). A persisted per-kind 'period' marker means a restart can never double-send.
    while True:
        try:
            cfg=dict(_PL_DEFAULTS); cfg.update(db.get("pl_config") or {})
            if (db.get("email_config",{}) or {}).get("smtp_user"):
                now=datetime.now(); hhmm=now.strftime("%H:%M"); today=now.date()
                last=(db.get("pl_reports") or {}).get("last") or {}
                def due(t): return t<=hhmm<_add_min(t,3)
                if cfg.get("daily_enabled") and due(cfg.get("daily_time") or "23:30") and (last.get("daily") or {}).get("period")!=today.isoformat():
                    _pl_send("daily",cfg.get("to"))
                wd=["mon","tue","wed","thu","fri","sat","sun"]; wdi=wd.index(cfg.get("weekly_day")) if cfg.get("weekly_day") in wd else 0
                lastmon=(today-timedelta(days=today.weekday()+7)).isoformat()
                if cfg.get("weekly_enabled") and now.weekday()==wdi and due(cfg.get("weekly_time") or "07:00") and (last.get("weekly") or {}).get("period")!=lastmon:
                    _pl_send("weekly",cfg.get("to"))
                lastfirst=(today.replace(day=1)-timedelta(days=1)).replace(day=1).isoformat()
                if cfg.get("monthly_enabled") and now.day==1 and due(cfg.get("monthly_time") or "07:00") and (last.get("monthly") or {}).get("period")!=lastfirst:
                    _pl_send("monthly",cfg.get("to"))
        except Exception as e: print("pl_report_loop:",e)
        time.sleep(60)

@app.route("/api/pl_config",methods=["GET","POST"])
def api_pl_config():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        with data_lock:
            c=dict(db.get("pl_config") or {})
            for k in ("daily_enabled","weekly_enabled","monthly_enabled"):
                if k in d: c[k]=bool(d.get(k))
            for k,df in (("daily_time","23:30"),("weekly_time","07:00"),("monthly_time","07:00")):
                if k in d: c[k]=_pl_hhmm(d.get(k),df)
            if "weekly_day" in d: c["weekly_day"]=d.get("weekly_day") if d.get("weekly_day") in ("mon","tue","wed","thu","fri","sat","sun") else "mon"
            if "to" in d: c["to"]=re.sub(r'[^A-Za-z0-9@._+\-, ;]','',str(d.get("to") or ""))[:300].strip()
            db["pl_config"]=c; save_data(db)
    c=dict(_PL_DEFAULTS); c.update(db.get("pl_config") or {})
    last=(db.get("pl_reports") or {}).get("last") or {}
    bits=["%s → %s (%s)"%(k,v.get("at"),_pl_money(v.get("net",0))) for k,v in last.items()]
    c["last_note"]=("Last sent: "+" · ".join(bits)) if bits else "Nothing sent yet — use a Send button to try one now."
    return jsonify(c)

_PL_JSON_CACHE={}
@app.route("/api/pl_send",methods=["GET","POST"])
def api_pl_send():
    d=(request.get_json(silent=True) or {}) if request.method=="POST" else {}
    kind=(request.args.get("kind") if request.method=="GET" else d.get("kind")) or "daily"
    if kind not in ("daily","weekly","monthly"): kind="daily"
    # optional ?date=YYYY-MM-DD (or "date" in the POST body) re-runs a PAST period: that day, the Mon-Sun
    # week containing it, or that calendar month — for auditing an email after the fact
    ref=None; ds=(request.args.get("date") if request.method=="GET" else d.get("date")) or ""
    m=re.match(r'^(\d{4})-(\d{2})-(\d{2})$',str(ds).strip())
    if m:
        try:
            ref=date(int(m.group(1)),int(m.group(2)),int(m.group(3)))
            if kind=="weekly": ref=ref-timedelta(days=ref.weekday())
            elif kind=="monthly": ref=ref.replace(day=1)
        except Exception: ref=None
    if request.method=="GET":
        if not request.args.get("preview"): return jsonify({"ok":False,"error":"POST to send; add ?preview=1 to view"})
        if request.args.get("json"):
            # the Books page week cards show exactly the report's totals (24 Nov, Marcel: page must match the report)
            ck=(kind,str(ref)); hit=_PL_JSON_CACHE.get(ck)
            if hit and time.time()-hit[0]<900 and not request.args.get("fresh"): return jsonify(hit[1])
            with _pl_lock: R=_pl_compute(kind,ref)
            out={"ok":True,"label":R["label"],"start":R["start"],"end":R["end"],"sales":R["sales"]["total"],"purchases":R["cogs"]["total"],
                 "wages":round(R["labour"]["wages"]+R["labour"].get("manual",0),2),"super":R["labour"]["super"],"mark":R["labour"]["owner"],
                 "labour":R["labour"]["total"],"bills":R["overheads"]["total"],"gross":R["profit"]["gross"],"net":R["profit"]["net"],
                 "errors":list(R.get("errors") or [])}
            _PL_JSON_CACHE[ck]=(time.time(),out)
            return jsonify(out)
        with _pl_lock: R=_pl_compute(kind,ref)
        return Response(_pl_html(R),mimetype="text/html")
    return jsonify(_pl_send(kind,(d.get("to") or "").strip() or None,ref))

@app.route("/api/sq_autocomplete",methods=["GET","POST"])
def api_sq_autocomplete():
    """GET → config + status + recent log.  POST {enabled,minutes,sources,per_tick} saves config;
    POST {run:true, dry:true|false} runs one tick now on the board's current orders (dry = list only)."""
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        if d.get("run"):
            r=_autoc_tick(db.get("square_config") or {},force=True,dry=bool(d.get("dry",True)))
            return jsonify({"ok":True,"result":r})
        c=dict(db.get("sq_autocomplete") or {})
        if "enabled" in d: c["enabled"]=bool(d["enabled"])
        for k in ("minutes","per_tick"):
            if k in d:
                try: c[k]=int(d[k])
                except (TypeError,ValueError): pass
        if isinstance(d.get("sources"),list): c["sources"]=[str(x) for x in d["sources"]]
        with data_lock: db["sq_autocomplete"]=c; save_data(db)
    cfg=_autoc_cfg()
    pend=len(_autoc_candidates(_KDS_RAW.get("orders") or [],cfg))
    return jsonify({"ok":True,"config":cfg,"pending":pend,"done_since_start":_AUTOC["done"],"last_error":_AUTOC["err"],
                    "board_age_s":int(time.time()-(_KDS_RAW.get("ts") or 0)),"log":(db.get("sq_autocomplete_log") or [])[-40:]})

@app.route("/api/pl_last")
def api_pl_last():
    pr=db.get("pl_reports") or {}
    return jsonify({"last":pr.get("last") or {},"history":(pr.get("history") or [])[-30:]})

@app.route("/api/square_week_test")
def api_square_week_test():
    # Diagnostic: replicate Weekly Books' card+cash deposit tally for a week, server-side, to see what
    # Square ACTUALLY returns. Pass ?start=<ISO>&end=<ISO> as the precise UTC week bounds. (Open like
    # google_test — Tailscale-private, returns only weekly totals.)
    cfg=db.get("square_config",{}) or {}
    token=(cfg.get("access_token") or "").strip()
    if not token: return jsonify({"ok":False,"error":"no square token"})
    loc=(cfg.get("location_id") or "").strip()
    begin=request.args.get("start") or ""; end=request.args.get("end") or ""
    try:
        dep=0.0; cash=0.0; ncard=0; ncash=0; ntot=0; src={}; cursor=None; pages=0
        while pages<60:
            params={"begin_time":begin,"end_time":end,"limit":100,"sort_order":"ASC"}
            if loc: params["location_id"]=loc
            if cursor: params["cursor"]=cursor
            url=SQUARE_BASE+"/v2/payments?"+urllib.parse.urlencode(params)
            req=urllib.request.Request(url,headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r:
                data=json.loads(r.read().decode())
            for p in (data.get("payments") or []):
                ntot+=1; st=p.get("source_type") or "?"; src[st]=src.get(st,0)+1
                amt=((p.get("amount_money") or {}).get("amount") or 0); rf=((p.get("refunded_money") or {}).get("amount") or 0)
                if st=="CASH": cash+=(amt-rf)/100.0; ncash+=1; continue
                if st!="CARD" or p.get("status")!="COMPLETED": continue
                if (((p.get("card_details") or {}).get("card") or {}).get("card_brand"))=="SQUARE_GIFT_CARD": continue  # gift-card redemptions never hit the bank
                fees=sum(((f.get("amount_money") or {}).get("amount") or 0) for f in (p.get("processing_fee") or []))
                appf=((p.get("app_fee_money") or {}).get("amount") or 0)
                dep+=(amt-rf-fees-appf)/100.0; ncard+=1
            cursor=data.get("cursor"); pages+=1
            if not cursor: break
        return jsonify({"ok":True,"begin":begin,"end":end,"location":loc or "(all locations)","deposits_card_net":round(dep,2),"cash":round(cash,2),"card_count":ncard,"cash_count":ncash,"total_payments":ntot,"pages":pages,"by_source_type":src})
    except Exception as e:
        try: return jsonify({"ok":False,"error":e.read().decode()[:200]})
        except Exception: return jsonify({"ok":False,"error":str(e)[:200]})

@app.route("/api/bills_probe")
def api_bills_probe():
    # Diagnostic: where do specific suppliers' invoices actually live — Drive folder PDFs vs Xero emails?
    out={}
    try:
        files=[]; tok=None; pages=0
        while pages<15:
            q={"query":"parentId = '1TGv7vMgRPIp9zKSZO-63eX4xiEjgda_t'","pageSize":100}
            if tok: q["pageToken"]=tok
            r=_drive_search(q) or {}
            files+=(r.get("files") or [])
            tok=r.get("nextPageToken"); pages+=1
            if not tok: break
        titles=[(f.get("title") or f.get("name") or "") for f in files]
        low=[t.lower() for t in titles]
        out["drive_total"]=len(titles)
        out["united"]=[titles[i] for i,t in enumerate(low) if "united" in t or "zoghaib" in t]
        out["gw"]=[titles[i] for i,t in enumerate(low) if "g&w" in t or "g & w" in t or "gnw" in t or "packag" in t]
        out["baiada"]=[titles[i] for i,t in enumerate(low) if "baiada" in t]
        out["asahi"]=[titles[i] for i,t in enumerate(low) if "asahi" in t]
        out["russel"]=[titles[i] for i,t in enumerate(low) if "russel" in t]
        out["all_titles"]=titles   # full list so I can spot generically-named suppliers
        def read_sample(idx_list):
            if not idx_list: return None
            try:
                fid=files[idx_list[0]].get("id") or files[idx_list[0]].get("fileId")
                txt=(_drive_read({"fileId":fid}) or {}).get("fileContent","") or ""
                lw=txt.lower()
                hits=[k for k in ("russel","poultry","asahi","schweppes","meat merchant","baiada","total","amount due","balance") if k in lw]
                return {"name":titles[idx_list[0]],"head":txt[:700],"tail":txt[-700:],"hits":hits,"len":len(txt)}
            except Exception as e: return {"error":str(e)[:150]}
        out["asahi_sample"]=read_sample([i for i,t in enumerate(low) if "asahi" in t])
        # FULL text of one Asahi invoice to find its total label
        ai=[i for i,t in enumerate(low) if "asahi" in t]
        if ai:
            try:
                fid=files[ai[0]].get("id") or files[ai[0]].get("fileId")
                out["asahi_full"]=((_drive_read({"fileId":fid}) or {}).get("fileContent","") or "")[:3500]
            except Exception as e: out["asahi_full_err"]=str(e)[:150]
        out["invoice72_files"]=[titles[i] for i,t in enumerate(low) if "invoice_72" in t or "invoice 72" in t]
        out["russel72_sample"]=read_sample([i for i,t in enumerate(low) if "invoice_72" in t or "invoice 72" in t])
        out["si_files"]=[titles[i] for i,t in enumerate(low) if "sales invoice si" in t or "sales invoice" in t][:12]
        out["inv5_files"]=[titles[i] for i,t in enumerate(low) if "inv-50" in t or "inv-49" in t or "inv-5" in t][:12]
        out["sample"]=titles[:50]
        # read one "Sales Invoice SI" file to see which supplier it actually is
        si_idx=[i for i,t in enumerate(low) if "sales invoice si" in t]
        if si_idx:
            try:
                fid=files[si_idx[0]].get("id") or files[si_idx[0]].get("fileId")
                txt=(_drive_read({"fileId":fid}) or {}).get("fileContent","") or ""
                out["si_sample_name"]=titles[si_idx[0]]
                out["si_sample_tail"]=txt[-700:]   # the TOTAL lives at the bottom
                kws=[k for k in ("united","zoghaib","pfd","bidfood","fiesta","feel good","melbourne chilli") if k in txt.lower()]
                out["si_sample_vendor_hits"]=kws
            except Exception as e: out["si_read_error"]=str(e)[:150]
        gw_idx=[i for i,t in enumerate(low) if "inv-50" in t]
        if gw_idx:
            try:
                fid=files[gw_idx[0]].get("id") or files[gw_idx[0]].get("fileId")
                txt=(_drive_read({"fileId":fid}) or {}).get("fileContent","") or ""
                out["gw_sample_name"]=titles[gw_idx[0]]
                out["gw_sample_tail"]=txt[-700:]
                out["gw_sample_vendor_hits"]=[k for k in ("g & w","g&w","packaging","gnw") if k in txt.lower()]
            except Exception as e: out["gw_read_error"]=str(e)[:150]
        # PARSE every G&W file the way the books would: vendor hit, "Invoice Total", and the date (numeric + textual)
        import re as _re
        gwfiles=[i for i,t in enumerate(low) if "inv-50" in t or "inv-49" in t]
        out["gw_parsed"]=[]
        for i in gwfiles[:14]:
            try:
                fid=files[i].get("id") or files[i].get("fileId")
                txt=(_drive_read({"fileId":fid}) or {}).get("fileContent","") or ""
                vend = ("g&w" in txt.lower() or "g & w" in txt.lower())
                am=_re.search(r"Invoice Total\s*\$?\s*([\d,]+\.\d{2})", txt, _re.I) or _re.search(r"Amount Due\s*(?:AUD)?\s*\$?\s*([\d,]+\.\d{2})", txt, _re.I)
                amt=float(am.group(1).replace(",","")) if am else 0
                dnum=_re.search(r"(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})", txt)
                dtxt=_re.search(r"(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{4})", txt, _re.I)
                out["gw_parsed"].append({"file":titles[i],"gw_vendor":vend,"amount":amt,"date_numeric":(dnum.group(0) if dnum else None),"date_textual":(dtxt.group(0) if dtxt else None)})
            except Exception as e: out["gw_parsed"].append({"file":titles[i],"err":str(e)[:80]})
        # PRODUCE (Fresho / Fruit Talk) — parse vendor + date (full logic) + the WEEK it lands in, vs the upload-week fallback
        import datetime as _dt
        def _monday(ds):
            try: d=_dt.date.fromisoformat(ds); return (d-_dt.timedelta(days=d.weekday())).isoformat()
            except Exception: return None
        _MN={'jan':1,'feb':2,'mar':3,'apr':4,'may':5,'jun':6,'jul':7,'aug':8,'sep':9,'oct':10,'nov':11,'dec':12}
        def _pdate(txt):
            m=_re.search(r"(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})",txt) or _re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})",txt)
            if m:
                d,mo,y=int(m.group(1)),int(m.group(2)),int(m.group(3))
                if y<100:y+=2000
                if 1<=mo<=12 and 1<=d<=31: return "%04d-%02d-%02d"%(y,mo,d)
            m=_re.search(r"(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{4})",txt,_re.I)
            if m:
                d=int(m.group(1));mo=_MN[m.group(2).lower()[:3]];y=int(m.group(3))
                if 1<=d<=31: return "%04d-%02d-%02d"%(y,mo,d)
            return None
        prod=[i for i,t in enumerate(low) if "fresho" in t or "fruit" in t or "talk" in t]
        out["produce_parsed"]=[]
        for i in prod[:16]:
            try:
                f=files[i]; fid=f.get("id") or f.get("fileId")
                txt=(_drive_read({"fileId":fid}) or {}).get("fileContent","") or ""
                tl=txt.lower(); vend="Fruit Talk" if ("fruit talk" in tl or "fruittalk" in tl) else ("Fresho" if "fresho" in tl else "?")
                pd=_pdate(txt); ct=(f.get("createdTime") or "")[:10]
                out["produce_parsed"].append({"file":titles[i],"vendor":vend,"invoice_date":pd,"week_invoice":(_monday(pd) if pd else None),"createdTime":ct,"week_upload":_monday(ct)})
            except Exception as e: out["produce_parsed"].append({"file":titles[i],"err":str(e)[:80]})
        fr=[i for i,t in enumerate(low) if "fresho" in t and "credit" not in t]
        if fr:
            try:
                fid=files[fr[0]].get("id") or files[fr[0]].get("fileId")
                ft=(_drive_read({"fileId":fid}) or {}).get("fileContent","") or ""
                out["fresho_full"]={"name":titles[fr[0]],"text":ft[:2600]}
            except Exception as e: out["fresho_full"]={"err":str(e)[:120]}
        # ASAHI — vendor + 5-column "AUD Total" amount + date + week
        ai=[i for i,t in enumerate(low) if "asahi" in t]
        out["asahi_parsed"]=[]
        for i in ai[:8]:
            try:
                f=files[i]; fid=f.get("id") or f.get("fileId")
                txt=(_drive_read({"fileId":fid}) or {}).get("fileContent","") or ""
                vend="asahi" in txt.lower()
                am=_re.search(r"AUD\s+Total\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})",txt,_re.I)
                amt=float(am.group(5).replace(",","")) if am else 0
                pd=_pdate(txt)
                out["asahi_parsed"].append({"file":titles[i],"asahi":vend,"amount":amt,"date":pd,"week":(_monday(pd) if pd else None)})
            except Exception as e: out["asahi_parsed"].append({"file":titles[i],"err":str(e)[:80]})
    except Exception as e:
        out["drive_error"]=str(e)[:200]
    try:
        gw=_gmail_search({"query":'from:post.xero.com ("G & W" OR "G&W" OR Packaging OR CFM) newer_than:35d',"pageSize":12}) or {}
        subs=[]
        for th in (gw.get("threads") or []):
            for m in (th.get("messages") or []):
                if m.get("subject"): subs.append(m["subject"][:90]); break
        out["xero_emails"]=subs
    except Exception as e:
        out["gmail_error"]=str(e)[:200]
    return jsonify(out)

# ── Task-completion photos: grab a still from a Dahua IP camera instead of a PIN ──
PHOTOS_DIR=os.path.join(BASE_DIR,"task_photos")
try: os.makedirs(PHOTOS_DIR,exist_ok=True)
except Exception: pass

def _crop_jpeg(data,cr):
    # Zoom into a focused area of the frame. cr={zoom>1, cx, cy} where cx,cy are the focus CENTRE (0..1).
    try:
        z=max(1.0,min(8.0,float(cr.get("zoom",1) or 1)))
        if z<=1.01: return data
        from PIL import Image; import io
        cx=max(0.0,min(1.0,float(cr.get("cx",0.5)))); cy=max(0.0,min(1.0,float(cr.get("cy",0.5))))
        im=Image.open(io.BytesIO(data)); im.load()
        if im.mode!="RGB": im=im.convert("RGB")
        W,H=im.size; cw=W/z; chh=H/z
        x=min(max(0.0,cx*W-cw/2),W-cw); y=min(max(0.0,cy*H-chh/2),H-chh)
        im=im.crop((int(x),int(y),int(x+cw),int(y+chh)))
        out=io.BytesIO(); im.save(out,"JPEG",quality=88); return out.getvalue()
    except Exception: return data

def _camera_snapshot(cfg_key="camera_config",apply_crop=True):
    cfg=db.get(cfg_key,{}) or {}
    if not cfg.get("ip"): return None,"No camera configured"
    ip=str(cfg["ip"]).strip(); port=cfg.get("port") or 80; ch=cfg.get("channel") or 1
    user=cfg.get("user","") or ""; pw=cfg.get("pass","") or ""
    url=(cfg.get("url_override") or "").strip() or ("http://%s:%s/cgi-bin/snapshot.cgi?channel=%s"%(ip,port,ch))
    try:
        pm=urllib.request.HTTPPasswordMgrWithDefaultRealm(); pm.add_password(None,url,user,pw)
        # cameras use self-signed certs on a trusted local IP — verifying the cert is meaningless and just fails
        cam_ctx=ssl.create_default_context(); cam_ctx.check_hostname=False; cam_ctx.verify_mode=ssl.CERT_NONE
        opener=urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(pm),
            urllib.request.HTTPBasicAuthHandler(pm),urllib.request.HTTPSHandler(context=cam_ctx))
        with opener.open(urllib.request.Request(url),timeout=8) as r: data=r.read()
        if data[:2]==b"\xff\xd8":
            if apply_crop and (cfg.get("crop") or {}): data=_crop_jpeg(data,cfg["crop"])   # focus every photo on the chosen area
            return data,None
        return None,"Camera did not return a photo (%d bytes) — check the address/login."%len(data)
    except Exception as e:
        return None,str(e)

def _prune_photos(days=45):
    try:
        cutoff=time.time()-days*86400
        for fn in os.listdir(PHOTOS_DIR):
            if fn.startswith("prep_"): continue   # prep-item preset pictures are permanent, never prune them
            fp=os.path.join(PHOTOS_DIR,fn)
            if os.path.isfile(fp) and os.path.getmtime(fp)<cutoff: os.remove(fp)
    except Exception: pass

@app.route("/api/prep_image/<pid>",methods=["POST"])
def api_prep_image(pid):
    # upload the picture for a prep preset item; saved permanently in the photos folder
    if not re.match(r'^[A-Za-z0-9_-]{1,40}$',pid or ""): return jsonify({"ok":False,"error":"bad id"})
    f=request.files.get("file")
    if not f: return jsonify({"ok":False,"error":"no image"})
    raw=f.read()
    if not raw: return jsonify({"ok":False,"error":"empty image"})
    if len(raw)>5*1024*1024: return jsonify({"ok":False,"error":"image too big (max 5 MB)"})
    ext=(os.path.splitext(f.filename or "")[1] or "").lstrip(".").lower()
    if ext not in ("png","jpg","jpeg","webp","gif"): ext="jpg"
    # Downscale before saving — prep pictures show as small thumbnails, so a full-size
    # phone photo (several MB) just makes the tablet load slowly. Cap at 900px / JPEG q80.
    try:
        from PIL import Image; import io
        im=Image.open(io.BytesIO(raw)).convert("RGB")
        if im.width>900: im=im.resize((900,max(1,int(im.height*900/im.width))))
        buf=io.BytesIO(); im.save(buf,"JPEG",quality=80); raw=buf.getvalue(); ext="jpg"
    except Exception: pass   # if it isn't a decodable image, fall back to storing as-is
    try:
        for old in os.listdir(PHOTOS_DIR):
            if old.startswith("prep_"+pid+"."): os.remove(os.path.join(PHOTOS_DIR,old))
    except Exception: pass
    fn="prep_%s.%s"%(pid,ext)
    try:
        with open(os.path.join(PHOTOS_DIR,fn),"wb") as out: out.write(raw)
    except Exception as e: return jsonify({"ok":False,"error":str(e)})
    return jsonify({"ok":True,"img":fn})

@app.route("/api/capture",methods=["POST"])
def api_capture():
    which=(request.args.get("cam") or (request.get_json(silent=True) or {}).get("cam") or "").strip().lower()
    data,err=_camera_snapshot("camera_config_cl" if which=="cl" else "camera_config")   # 'cl' = the separate checklist camera
    if err: return jsonify({"ok":False,"error":err})
    name="t%d_%s.jpg"%(int(time.time()*1000),_secrets.token_hex(3))
    try:
        with open(os.path.join(PHOTOS_DIR,name),"wb") as f: f.write(data)
    except Exception as e: return jsonify({"ok":False,"error":str(e)})
    _prune_photos()
    return jsonify({"ok":True,"photo":name})

@app.route("/api/camera_config",methods=["POST"])
def api_camera_config():
    d=request.get_json(silent=True) or {}
    key="camera_config_cl" if str(d.get("which") or "").strip().lower()=="cl" else "camera_config"   # 'cl' = checklist camera
    cfg=db.get(key,{}) or {}
    if key=="camera_config_cl" and d.get("copy_from_main"):          # reuse the main camera's stored IP/login (server-side; no creds over the wire)
        main=db.get("camera_config",{}) or {}
        for k in ("ip","port","user","pass","url_override"):
            if main.get(k) not in (None,""): cfg[k]=main.get(k)
        try: _ch=int(d.get("channel"))
        except Exception: _ch=None
        if _ch is not None and cfg.get("url_override"):              # main URL hard-codes ITS channel — swap in the checklist channel so it isn't the same lens
            cfg["url_override"]=re.sub(r'channel=\d+','channel=%d'%_ch,cfg["url_override"])
    for k in ("ip","user","pass","url_override"):
        if k in d: cfg[k]=str(d[k]).strip()
    for k in ("channel","port"):
        if k in d:
            try: cfg[k]=int(d[k])
            except Exception: pass
    if "enabled" in d: cfg["enabled"]=bool(d["enabled"])
    if "crop" in d:                                                  # focus area / zoom for checklist photos
        cr=d.get("crop") or {}
        if not cr: cfg.pop("crop",None)
        else:
            try: cfg["crop"]={"zoom":max(1.0,min(8.0,float(cr.get("zoom",1) or 1))),
                              "cx":max(0.0,min(1.0,float(cr.get("cx",0.5)))),
                              "cy":max(0.0,min(1.0,float(cr.get("cy",0.5))))}
            except Exception: pass
    with data_lock: db[key]=cfg; save_data(db)
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled") and cfg.get("ip"))})

@app.route("/api/camera_test",methods=["POST"])
def api_camera_test():
    which=(request.args.get("cam") or (request.get_json(silent=True) or {}).get("cam") or "").strip().lower()
    full=request.args.get("full")=="1"     # uncropped frame for the focus-area setup overlay
    data,err=_camera_snapshot("camera_config_cl" if which=="cl" else "camera_config",apply_crop=not full)
    if err: return jsonify({"ok":False,"error":err})
    import base64
    return jsonify({"ok":True,"preview":"data:image/jpeg;base64,"+base64.b64encode(data).decode()})

# ===== STORE CAMERAS (multi-camera monitoring page) ================================
def _rtsp_frame(url):
    # grab one JPEG from an RTSP camera (TP-Link VIGI / Tapo / ONVIF) via ffmpeg
    import subprocess
    try:
        p=subprocess.run([_ffmpeg_bin(),"-nostdin","-rtsp_transport","tcp","-i",url,"-an","-frames:v","1","-q:v","4","-f","image2","-"],
                         capture_output=True,timeout=15)
        if p.returncode==0 and p.stdout[:2]==b"\xff\xd8": return p.stdout,None
        err=(p.stderr or b"")[-160:].decode("latin1","ignore").strip()
        return None,"ffmpeg could not grab a frame (check the RTSP URL / login)"+((" — "+err) if err else "")
    except FileNotFoundError:
        return None,"ffmpeg is not installed on the server"
    except Exception as e:
        return None,str(e)
_SNAP_OK={}   # camera id -> the snapshot URL that actually worked, so we go straight there next time
def _snap_from(cam,timeout=8):
    # fetch a single JPEG: RTSP cameras via ffmpeg, otherwise Dahua-style snapshot.cgi (HTTP digest)
    cam=cam or {}
    rtsp=(cam.get("rtsp_url") or "").strip()
    if rtsp: return _rtsp_frame(rtsp)
    base=db.get("camera_config",{}) or {}   # store cams on the same recorder can reuse the saved login
    ip=str(cam.get("ip","")).strip() or str(base.get("ip","")).strip()
    if not ip and not (cam.get("url_override") or "").strip(): return None,"No camera address"
    port=cam.get("port") or base.get("port") or 80; ch=cam.get("channel") or 1
    user=(cam.get("user","") or "") or (base.get("user","") or ""); pw=(cam.get("pass","") or "") or (base.get("pass","") or "")
    scheme="https" if str(port)=="443" else "http"
    over=(cam.get("url_override") or "").strip()
    cid=cam.get("id") or ip
    ctx=ssl.create_default_context(); ctx.check_hostname=False; ctx.verify_mode=ssl.CERT_NONE
    def _http(u,to):
        pm=urllib.request.HTTPPasswordMgrWithDefaultRealm(); pm.add_password(None,u,user,pw)
        opener=urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(pm),
            urllib.request.HTTPBasicAuthHandler(pm),urllib.request.HTTPSHandler(context=ctx))
        with opener.open(urllib.request.Request(u),timeout=to) as r: data=r.read()
        if data[:2]==b"\xff\xd8": return data,None
        return None,"Camera did not return a photo (%d bytes) — check address/login."%len(data)
    b="%s://%s:%s/cgi-bin/"%(scheme,ip,port)
    primary=over or _SNAP_OK.get(cid) or (b+"snapshot.cgi?channel=%s"%ch)
    last=None
    # rtsp_first: stream-only cameras whose snapshot.cgi is broken (the 6MP hot-bar cam burns ~8s on it every
    # grab) skip straight to RTSP below; the HTTP variants stay as a last resort if RTSP fails.
    if not (cam.get("rtsp_first") and ip and user and not over):
        try:
            d,e=_http(primary,timeout)
            if d:
                # Only remember a URL that names THIS channel. Never cache the no-channel/channel=0 default —
                # on a multi-channel NVR it returns channel 1's camera for every id, which silently pins the
                # wrong camera (the "cam 1 and cam 5 show the same feed" bug after an NVR reset).
                if over or ("channel=%s"%ch) in primary: _SNAP_OK[cid]=primary
                else: _SNAP_OK.pop(cid,None)
                return d,None
            last=e
        except Exception as e: last=str(e)
        if over: return None,last            # an explicit override is a deliberate choice — don't second-guess it
    # This camera's still endpoint failed. RTSP is the reliable route on models whose snapshot.cgi
    # answers 500/400 (the 6MP display camera does exactly that), so try it BEFORE grinding through
    # more HTTP variants — each of those can burn 20s+ on a slow camera and tie up the request.
    if ip and user:
        au=urllib.parse.quote(user,safe="")+":"+urllib.parse.quote(pw or "",safe="")+"@"
        # sub-stream first: far quicker, and ample for the AI to judge a tray — unless the camera is set to
        # substream=0 (HD main stream first, e.g. the 6MP hot-bar cam, ~3s per 3072x2048 frame)
        for sub in ((0,1) if str(cam.get("substream",1))=="0" else (1,0)):
            jpeg,rerr=_rtsp_frame("rtsp://%s%s:554/cam/realmonitor?channel=%s&subtype=%d"%(au,ip,ch,sub))
            if jpeg: return jpeg,None
            last=rerr or last
    for u in (b+"snapshot.cgi?channel=%s&subtype=1"%ch, b+"snapshot.cgi", b+"snapshot.cgi?channel=0"):
        if u==primary: continue
        try:
            d,e=_http(u,min(timeout,6))   # short — these are last-resort guesses, never worth a long wait
            if d:
                if ("channel=%s"%ch) in u: _SNAP_OK[cid]=u   # cache only channel-correct URLs, never the ch1 default
                return d,None
            last=e
        except Exception as e: last=str(e)
    return None,last or "no snapshot"
def _cam_by_id(cid):
    return next((c for c in (db.get("cameras") or []) if c.get("id")==cid),None)
@app.route("/api/cameras",methods=["POST"])
def api_cameras():
    d=request.get_json(silent=True) or {}; act=d.get("action","save")
    with data_lock:
        cams=list(db.get("cameras") or [])
        if act=="delete":
            cams=[c for c in cams if c.get("id")!=d.get("id")]
        else:
            cid=d.get("id") or _secrets.token_hex(4)
            existing=next((c for c in cams if c.get("id")==cid),None)
            pw=d.get("pass"); rtsp=d.get("rtsp_url"); ovr=d.get("url_override")
            cam={"id":cid,"name":str(d.get("name","Camera"))[:40],"ip":str(d.get("ip","")).strip(),
                 "port":int(d.get("port") or 80),"channel":int(d.get("channel") or 1),
                 "user":str(d.get("user","")).strip(),"enabled":bool(d.get("enabled",True)),
                 "pass":(pw if pw not in (None,"") else (existing or {}).get("pass","")),
                 "rtsp_url":(rtsp.strip() if isinstance(rtsp,str) and rtsp.strip() else (existing or {}).get("rtsp_url","")),
                 "url_override":(ovr.strip() if isinstance(ovr,str) and ovr.strip() else (existing or {}).get("url_override","")),
                 "substream":(0 if str(d.get("substream",(existing or {}).get("substream",1)))=="0" else 1),
                 "rtsp_first":bool(d.get("rtsp_first",(existing or {}).get("rtsp_first",False)))}
            if existing: cams=[cam if c.get("id")==cid else c for c in cams]
            else: cams.append(cam)
        db["cameras"]=cams; save_data(db)
    return jsonify({"ok":True,"count":len(db.get("cameras") or [])})
@app.route("/api/cam/<cid>.jpg")
def api_cam_snap(cid):
    cam=_cam_by_id(cid)
    if not cam: return Response("not found",status=404)
    data,err=_snap_from(cam)
    if err: return Response(err,status=503)
    return Response(data,mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
def _cam_rtsp_url(cam):
    # RTSP URL for a store camera so we can stream it LIVE: explicit rtsp_url wins, else build a Dahua-style URL
    # from the camera's ip/login/channel (reusing the saved recorder login). subtype=1 = lighter substream.
    cam=cam or {}
    rtsp=(cam.get("rtsp_url") or "").strip()
    if rtsp: return rtsp
    base=db.get("camera_config",{}) or {}
    ip=str(cam.get("ip","")).strip() or str(base.get("ip","")).strip()
    if not ip: return ""
    user=(cam.get("user","") or "") or (base.get("user","") or ""); pw=(cam.get("pass","") or "") or (base.get("pass","") or "")
    ch=int(cam.get("channel") or 1); sub=int(cam.get("substream",1))
    auth=("%s:%s@"%(urllib.parse.quote(user),urllib.parse.quote(pw))) if user else ""
    return "rtsp://%s%s:554/cam/realmonitor?channel=%d&subtype=%d"%(auth,ip,ch,sub)
@app.route("/api/cam_stream/<cid>")
def api_cam_stream(cid):
    # smooth live MJPEG (multipart/x-mixed-replace) for ONE store camera, on demand — ffmpeg runs only while the
    # browser holds this connection (closes → GeneratorExit → ffmpeg killed). Same proven path as the rotcam feed.
    cam=_cam_by_id(cid)
    if not cam: return Response("not found",status=404)
    url=_cam_rtsp_url(cam)
    if not url: return Response("camera has no RTSP/stream URL",status=404)
    # ?crop=x,y,w,h (fractions of the picture): cut that part out of the HD mainstream on the server and send only
    # it, scaled to 760 wide - sharp, small, live (probe popup's rotisserie view, owner 3 Dec 2026)
    vf=[]
    try:
        cx,cy,cw,chh=[float(v) for v in (request.args.get("crop") or "").split(",")]
        if 0<=cx<1 and 0<=cy<1 and 0<cw<=1.0001-cx and 0<chh<=1.0001-cy:
            vf=["-vf","crop=trunc(iw*%.4f/2)*2:trunc(ih*%.4f/2)*2:trunc(iw*%.4f):trunc(ih*%.4f),scale=760:-2"%(cw,chh,cx,cy)]
    except Exception: vf=[]
    sub="0" if (request.args.get("hd")=="1" or vf) else "1"   # enlarge / crop use the HD mainstream
    url=re.sub(r"subtype=\d+","subtype="+sub,url)
    import subprocess
    def gen():
        p=None
        try:
            p=subprocess.Popen([_ffmpeg_bin(),"-nostdin","-rtsp_transport","tcp","-i",url,
                                "-an"]+vf+["-r","8","-q:v","6","-f","mjpeg","-"],
                               stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=10**7)
            buf=b""; start=time.time(); got=False
            while True:
                chunk=p.stdout.read(65536)
                if not chunk: break
                buf+=chunk
                while True:
                    s=buf.find(b"\xff\xd8")
                    if s<0: break
                    e=buf.find(b"\xff\xd9",s+2)
                    if e<0: break
                    fr=buf[s:e+2]; buf=buf[e+2:]; got=True
                    yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "+str(len(fr)).encode()+b"\r\n\r\n"+fr+b"\r\n"
                if len(buf)>4*10**6: buf=buf[-10**6:]
                if not got and (time.time()-start)>12: break   # never produced a frame → give up
        except Exception: pass
        finally:
            if p:
                try: p.kill()
                except Exception: pass
    return Response(gen(),mimetype="multipart/x-mixed-replace; boundary=frame",
                    headers={"Cache-Control":"no-store","Connection":"close"})
@app.route("/api/cam_test",methods=["POST"])
def api_cam_test():
    d=request.get_json(silent=True) or {}
    if not (d.get("pass") or "") and d.get("id"):     # editing existing & pass left blank → use stored pass
        ex=_cam_by_id(d["id"]);
        if ex: d["pass"]=ex.get("pass","")
    data,err=_snap_from(d)
    if err: return jsonify({"ok":False,"error":err})
    import base64 as _b
    return jsonify({"ok":True,"preview":"data:image/jpeg;base64,"+_b.b64encode(data).decode()})
# ==================================================================================

@app.route("/api/features",methods=["POST"])
def api_features():
    d=request.get_json(silent=True) or {}
    with data_lock:
        for k in ("stock_alarm_enabled","probe_alarm_enabled","stock_prompt_enabled","products_off_enabled","fried_enabled"):
            if k in d: db[k]=bool(d[k])
        if "stock_prompt_hours" in d:
            try: db["stock_prompt_hours"]=max(1,min(8,int(d["stock_prompt_hours"])))
            except Exception: pass
        save_data(db)
    return jsonify({"ok":True})

# ===== REMOTE RESTART (apply downloaded backend updates without touching the PC) =====
PENDING_FILE=os.path.join(BASE_DIR,"BACKEND-UPDATE-PENDING.txt")
@app.route("/api/restart",methods=["POST"])
def api_restart():
    try:
        if os.path.exists(PENDING_FILE): os.remove(PENDING_FILE)
    except Exception: pass
    def _do():
        import subprocess
        time.sleep(0.8)                       # let the HTTP response flush first
        # If launched by the watchdog batch (start_dashboard.bat sets KDASH_WATCHDOG=1), just exit
        # cleanly — the loop relaunches us with fresh code. Bulletproof, also recovers from crashes.
        if os.environ.get("KDASH_WATCHDOG")=="1":
            os._exit(0)
        # Otherwise (plain single-run launch) fall back to a detached self-relauncher.
        try:
            script=os.path.join(BASE_DIR,"dashboard_app.py")
            if os.name=="nt":
                DETACHED=0x00000008|0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                subprocess.Popen('ping -n 3 127.0.0.1 >nul & "%s" "%s"'%(sys.executable,script),
                                 cwd=BASE_DIR,shell=True,creationflags=DETACHED,close_fds=True)
                time.sleep(0.4); os._exit(0)
            else:
                os.execv(sys.executable,[sys.executable,script])
        except Exception:
            os._exit(0)
    threading.Thread(target=_do,daemon=True).start()
    return jsonify({"ok":True})

# ===== ALARM CENTER — per-alarm settings + uploadable custom sounds =====
ALARM_SOUNDS_DIR=os.path.join(BASE_DIR,"alarm_sounds")
try: os.makedirs(ALARM_SOUNDS_DIR,exist_ok=True)
except Exception: pass
_ALARM_KEYS={"probecharge","probeoffline","probe","probeAlmost","probeReady","probeOverdone","stock","prodoff","timer","ktimer","rotstopped","service","walkin","prepcarry","checklist","preptasks","prepimportant","display","tables","intables","frontdoor","ovenstep","packev","orderdue","catering"}   # MUST match the UI's _ALARM_DEF — a key missing here is SILENTLY dropped on save (the "my probe tones never stick" bug, 3 Aug 2026)
_SND_OK=("mp3","wav","ogg","webm","m4a","aac")
_SND_EXT={"audio/mpeg":"mp3","audio/mp3":"mp3","audio/wav":"wav","audio/x-wav":"wav","audio/wave":"wav","audio/ogg":"ogg","audio/webm":"webm","audio/mp4":"m4a","audio/x-m4a":"m4a","audio/aac":"aac"}

@app.route("/api/alarm_settings",methods=["POST"])
def api_alarm_settings():
    d=request.get_json(silent=True) or {}
    cfg=d.get("alarm_cfg") if isinstance(d.get("alarm_cfg"),dict) else d
    with data_lock:
        store=db.get("alarm_cfg",{}) or {}
        for k,v in (cfg or {}).items():
            if k not in _ALARM_KEYS or not isinstance(v,dict): continue
            cur=store.get(k,{}) or {}
            for b in ("enabled","flash","vibrate","popup"):
                if b in v: cur[b]=bool(v[b])
            if isinstance(v.get("color"),str): cur["color"]=v["color"][:9]
            if "sound_preset" in v: cur["sound_preset"]=str(v.get("sound_preset") or "")[:32]
            if "volume" in v:
                try: cur["volume"]=max(0.0,min(1.0,float(v["volume"])))
                except Exception: pass
            if "interval" in v:
                try: cur["interval"]=max(400,min(60000,int(v["interval"])))
                except Exception: pass
            if "autostop" in v:
                try: cur["autostop"]=max(0,min(120,int(v["autostop"])))
                except Exception: pass
            store[k]=cur
        db["alarm_cfg"]=store
        # keep the legacy on/off flags in sync so the existing alarm gates honour these toggles
        # (prodoff is NOT synced: products_off_enabled shows/hides the whole ITEMS button, while
        #  alarm_cfg.prodoff.enabled is only its SOUND - syncing hid ITEMS on every Alarm Center save)
        for k,legacy in (("probe","probe_alarm_enabled"),("stock","stock_alarm_enabled")):
            if k in store and "enabled" in store[k]: db[legacy]=store[k]["enabled"]
        save_data(db)
    return jsonify({"ok":True,"alarm_cfg":db.get("alarm_cfg",{})})

@app.route("/api/alarm_sound/<key>",methods=["GET"])
def api_alarm_sound_get(key):
    if key not in _ALARM_KEYS: return ("bad key",404)
    fn=((db.get("alarm_cfg",{}) or {}).get(key,{}) or {}).get("sound_file")
    if not fn:
        # Alarms that ship with their own sound in the repo (static/sounds/<key>.mp3) play it until
        # someone uploads a replacement in the Alarm Center. Owner's pick for probecharge, 15 Oct 2026.
        bp=os.path.join(BASE_DIR,"static","sounds",key+".mp3")
        if os.path.exists(bp): return send_file(bp,mimetype="audio/mpeg")
        return ("no custom sound",404)
    p=os.path.join(ALARM_SOUNDS_DIR,fn)
    if not os.path.exists(p): return ("missing",404)
    import mimetypes
    return send_file(p,mimetype=(mimetypes.guess_type(p)[0] or "application/octet-stream"))

@app.route("/api/alarm_sound/<key>",methods=["POST"])
def api_alarm_sound_set(key):
    if key not in _ALARM_KEYS: return jsonify({"ok":False,"error":"bad key"})
    f=request.files.get("file")
    if not f: return jsonify({"ok":False,"error":"no file"})
    raw=f.read()
    if not raw: return jsonify({"ok":False,"error":"empty file"})
    if len(raw)>3*1024*1024: return jsonify({"ok":False,"error":"file too big (max 3 MB)"})
    ext=_SND_EXT.get((f.mimetype or "").lower())
    if not ext:
        ext=(os.path.splitext(f.filename or "")[1] or "").lstrip(".").lower()
        if ext not in _SND_OK: ext="mp3"
    try:
        for old in os.listdir(ALARM_SOUNDS_DIR):
            if old.startswith(key+"."): os.remove(os.path.join(ALARM_SOUNDS_DIR,old))
    except Exception: pass
    fn=key+"."+ext
    try:
        with open(os.path.join(ALARM_SOUNDS_DIR,fn),"wb") as out: out.write(raw)
    except Exception as e: return jsonify({"ok":False,"error":str(e)})
    with data_lock:
        store=db.get("alarm_cfg",{}) or {}; cur=store.get(key,{}) or {}
        cur["sound_file"]=fn; cur["sound_v"]=int(time.time()); cur["has_custom"]=True
        store[key]=cur; db["alarm_cfg"]=store; save_data(db)
    return jsonify({"ok":True,"sound_v":db["alarm_cfg"][key]["sound_v"]})

@app.route("/api/alarm_sound/<key>",methods=["DELETE"])
def api_alarm_sound_del(key):
    if key not in _ALARM_KEYS: return jsonify({"ok":False,"error":"bad key"})
    try:
        for old in os.listdir(ALARM_SOUNDS_DIR):
            if old.startswith(key+"."): os.remove(os.path.join(ALARM_SOUNDS_DIR,old))
    except Exception: pass
    with data_lock:
        store=db.get("alarm_cfg",{}) or {}; cur=store.get(key,{}) or {}
        cur.pop("sound_file",None); cur["has_custom"]=False; cur["sound_v"]=int(time.time())
        store[key]=cur; db["alarm_cfg"]=store; save_data(db)
    return jsonify({"ok":True})

@app.route("/photos/<name>")
def serve_photo(name):
    if not re.match(r'^[A-Za-z0-9_.-]+$',name or ""): return Response("bad name",status=400)
    p=os.path.join(PHOTOS_DIR,name)
    if not os.path.exists(p): return Response("not found",status=404)
    resp=send_file(p,mimetype="image/jpeg")
    # Let the tablet cache these instead of re-downloading every render. Task photos have
    # unique names so they can be cached hard; prep presets reuse a name, so cache 1 day.
    resp.headers["Cache-Control"]=("public, max-age=86400" if name.startswith("prep_") else "public, max-age=31536000, immutable")
    return resp

# ── Rotisserie auto-count: grab a frame from the Tapo camera (RTSP) and count rows of chickens with Gemini ──
ROTCAM={"cooking":0,"hist":[],"last_count":None,"last_ts":0,"error":""}
# restore per-shelf cook timers from a recent save so a quick restart doesn't reset crediting progress.
# only if the save is fresh (<30 min) — stale timers from a long downtime would mis-credit, so let those rebuild.
try:
    _rls=db.get("rot_live") or {}
    if _rls.get("shelf_saved_at") and (time.time()-float(_rls["shelf_saved_at"]))<1800:
        _la=_rls.get("shelf_loaded_at"); _oa=_rls.get("shelf_off_at"); _ck=_rls.get("shelf_cooked"); _mr=_rls.get("shelf_max_rank")
        if isinstance(_la,list) and len(_la)==6: ROTCAM["shelf_loaded_at"]=[float(x) for x in _la]
        if isinstance(_oa,list) and len(_oa)==6: ROTCAM["shelf_off_at"]=[float(x) for x in _oa]
        if isinstance(_ck,list) and len(_ck)==6: ROTCAM["shelf_cooked"]=[bool(x) for x in _ck]
        if isinstance(_mr,list) and len(_mr)==6: ROTCAM["shelf_max_rank"]=[int(x) for x in _mr]
except Exception: pass
# --- Gemini usage tracking (rough estimate; Google's Spend page is the source of truth) ---
_GEM_COST_PER_CALL=0.0002   # ~one downscaled image + prompt on gemini-2.5-flash (estimate, USD)
_gem_u=db.get("rotcam_usage") or {}
ROTCAM["calls_today"]=_gem_u.get("calls_today",0); ROTCAM["calls_day"]=_gem_u.get("calls_day","")
ROTCAM["calls_total"]=_gem_u.get("calls_total",0)
def _gem_count_call():
    with _gem_lock:                   # parallel reads call this concurrently — keep the meter exact
        today=datetime.now().astimezone().date().isoformat()
        if ROTCAM.get("calls_day")!=today:
            if ROTCAM.get("calls_day") and ROTCAM.get("calls_today"):   # keep a 60-day history for the health check + reports
                try:
                    hist=[h for h in (db.get("gem_daily") or []) if h.get("day")!=ROTCAM["calls_day"]]
                    hist.append({"day":ROTCAM["calls_day"],"calls":int(ROTCAM["calls_today"])}); db["gem_daily"]=hist[-60:]
                except Exception: pass
            ROTCAM["calls_day"]=today; ROTCAM["calls_today"]=0
        ROTCAM["calls_today"]=ROTCAM.get("calls_today",0)+1
        ROTCAM["calls_total"]=ROTCAM.get("calls_total",0)+1
        persist=(ROTCAM["calls_total"]%10==0)
    if persist:   # persist occasionally so the meter survives restarts
        try:
            with data_lock:
                db["rotcam_usage"]={"calls_today":ROTCAM["calls_today"],"calls_day":ROTCAM["calls_day"],"calls_total":ROTCAM["calls_total"]}
                save_data(db)
        except Exception: pass
# ── GEMINI HEALTH (Marcel, 22 Sep 2026: "link me to billing and check regularly so I know if we run low") ──
# The Gemini API is pay-as-you-go on a Google Cloud card, so there is no credit balance to run down; the failure
# mode is the card/billing/key going bad → every call returns 403/429 and all the camera watches go quiet at once.
# So: a tiny text-only ping every few hours (+ on demand), a call-count history, an email the moment the key
# stops working (once per failure, once on recovery), and a usage line in the profit reports.
GEMH={"ok":None,"err":"","checked":0,"alerted":False,"last_err_at":0}
_GEM_BILLING_URL="https://aistudio.google.com/usage"; _GEM_CLOUD_URL="https://console.cloud.google.com/billing"
def _gem_classify(err):
    e=(err or "").lower()
    if "429" in e or "resource_exhausted" in e or "quota" in e or "rate" in e: return "quota or rate limit hit"
    if "403" in e or "permission_denied" in e or "billing" in e or "suspended" in e: return "key blocked or billing problem"
    if "400" in e and ("api key" in e or "api_key" in e or "invalid" in e): return "API key invalid"
    if "401" in e or "unauthenticated" in e: return "API key not accepted"
    return (err or "unknown error")[:100]
def _gem_ping(force=False):
    """Text-only 'reply OK' call — proves the key + billing work. Cached 10 min unless forced."""
    if not force and time.time()-GEMH.get("checked",0)<600 and GEMH.get("ok") is not None: return GEMH["ok"],GEMH["err"]
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key: GEMH.update(ok=False,err="no Gemini key configured",checked=time.time()); return False,GEMH["err"]
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    body={"contents":[{"parts":[{"text":"Reply with the single word OK."}]}],"generationConfig":{"temperature":0,"maxOutputTokens":32}}   # 4 now ends MAX_TOKENS with an EMPTY reply (Google change, 2 Dec 2026) = false "AI down" banner
    if "2.5" in model: body["generationConfig"]["thinkingConfig"]={"thinkingBudget":0}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    def _try():
        try:
            req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
            c0=(data.get("candidates") or [{}])[0]; ok=bool(c0.get("content")) or c0.get("finishReason")=="MAX_TOKENS"; return ok,("" if ok else "empty reply")   # a reply that was cut short still proves key + billing work
        except urllib.error.HTTPError as e:
            try: detail=e.read().decode()[:300]
            except Exception: detail=""
            return False,"HTTP %s %s"%(e.code,detail)
        except Exception as e: return False,str(e)[:200]
    ok,err=_try()
    if not ok and not err.startswith(("HTTP 401","HTTP 402","HTTP 403")):   # a one-off blip (Google busy, network hiccup) is not "AI down" — retry once before flagging it
        print("gem ping blip (retrying):",err[:200]); time.sleep(8); ok,err=_try()
    if not ok:   # keep the last few failures so we can see WHAT tripped the red banner
        print("gem ping FAILED:",err[:200]); GEMH["fails"]=(GEMH.get("fails") or [])[-9:]+[{"at":int(time.time()),"err":err[:300]}]
    GEMH.update(ok=ok,err=("" if ok else _gem_classify(err)),raw=("" if ok else err[:300]),checked=time.time())
    if not ok: GEMH["last_err_at"]=time.time()
    return ok,GEMH["err"]
def _gem_health(force=False):
    ok,err=_gem_ping(force)
    hist=list(db.get("gem_daily") or []); last7=[h.get("calls",0) for h in hist[-7:]]
    today=ROTCAM.get("calls_today",0)
    # watches whose LAST read failed for a key/billing reason (their own state dicts hold the raw error)
    werr=[]
    for name,txt in (("outside tables",TABLESW.get("raw","")),("inside tables",INTABLESW.get("raw","")),("walk-in",WALKIN.get("err","")),("pack evidence",PACKEV.get("err",""))):
        t=str(txt or "")
        if t.lower().startswith("error") and any(k in t for k in ("429","403","quota","RESOURCE_EXHAUSTED","PERMISSION_DENIED","API key")): werr.append(name+": "+_gem_classify(t))
    return {"ok":ok,"err":err,"raw":GEMH.get("raw",""),"checked":int(GEMH.get("checked",0)),"calls_today":today,
            "cost_today":round(today*_GEM_COST_PER_CALL,2),"yesterday":(hist[-1].get("calls") if hist else None),
            "avg7":(round(sum(last7)/len(last7)) if last7 else None),"cost_month_est":round((sum(last7)/len(last7) if last7 else today)*30*_GEM_COST_PER_CALL,2),
            "history":hist[-14:],"watch_errors":werr,"recent_fails":GEMH.get("fails") or [],"billing_url":_GEM_BILLING_URL,"cloud_url":_GEM_CLOUD_URL,"per_call":_GEM_COST_PER_CALL}
def _gem_health_notify(h):
    # email once when the key stops working, once when it recovers — never every check
    to=((db.get("report_config") or {}).get("to") or (db.get("email_config") or {}).get("smtp_user") or "").strip()
    if not to: return
    try:
        if not h["ok"] and not GEMH.get("alerted"):
            send_email(to,"Dashboard AI (Gemini) has STOPPED working","The dashboard's Gemini key failed its check: %s\n\nEvery camera watch (rotisserie, tables, walk-in, pack evidence, display) is blind until this is fixed.\nCheck usage/billing: %s\nGoogle Cloud billing: %s\n\nRaw: %s"%(h["err"],_GEM_BILLING_URL,_GEM_CLOUD_URL,h.get("raw","")))
            GEMH["alerted"]=True
        elif h["ok"] and GEMH.get("alerted"):
            send_email(to,"Dashboard AI (Gemini) is working again","The Gemini key passed its check again. Calls today: %s."%h["calls_today"]); GEMH["alerted"]=False
    except Exception as e: print("gem notify:",str(e)[:100])
def gem_health_loop():
    time.sleep(90)
    while True:
        try: _gem_health_notify(_gem_health(force=True))
        except Exception as e: print("gem_health_loop:",str(e)[:100])
        time.sleep(6*3600)
@app.route("/api/gemini_health")
def api_gemini_health():
    h=_gem_health(force=bool(request.args.get("force")))
    if request.args.get("force"): _gem_health_notify(h)
    return jsonify(dict(h,ok_flag=True))
def _downscale_jpeg(jpeg,maxw=640):
    # shrink the frame before sending to Gemini — rows are easily countable at low-res, and it cuts cost a lot
    try:
        from PIL import Image; import io
        im=Image.open(io.BytesIO(jpeg)); im.load()
        if im.mode!="RGB": im=im.convert("RGB")
        if im.width>maxw: im=im.resize((maxw,int(im.height*maxw/im.width)))
        out=io.BytesIO(); im.save(out,"JPEG",quality=72); return out.getvalue()
    except Exception:
        return jpeg   # Pillow missing/error → send original (still works, just costs a little more)
def _rotcam_cfg(): return db.get("rotcam_config",{}) or {}
def _rotcam_rtsp():
    cfg=_rotcam_cfg()
    if (cfg.get("rtsp_url") or "").strip(): return cfg["rtsp_url"].strip()
    ip=(cfg.get("ip") or "").strip()
    if not ip: return ""
    user=(cfg.get("user") or "").strip(); pw=(cfg.get("pass") or "").strip()
    stream=(cfg.get("stream") or "stream1").strip()
    auth=(urllib.parse.quote(user)+":"+urllib.parse.quote(pw)+"@") if user else ""
    return "rtsp://%s%s:554/%s"%(auth,ip,stream)
def _rotcam_grab():
    import subprocess
    url=_rotcam_rtsp()
    if not url: return None,"No rotisserie camera configured"
    try:
        p=subprocess.run([_ffmpeg_bin(),"-rtsp_transport","tcp","-i",url,"-an","-frames:v","1","-q:v","4","-f","image2","-"],
                         capture_output=True,timeout=25)
        if p.returncode!=0 or not p.stdout:
            return None,"Couldn't read the camera stream (check the RTSP/camera-account login, or ffmpeg)."
        return p.stdout,None
    except FileNotFoundError:
        return None,"ffmpeg is not installed on this machine."
    except Exception as e:
        return None,str(e)
_ROT_PROMPT=("This is a vertical rotisserie chicken oven seen at a downward angle through a glass door. It has 6 horizontal "
             "spit levels stacked top to bottom (level 1 = top, level 6 = bottom, just above a stainless-steel bench). "
             "Examine EACH level one at a time, from level 1 down to level 6, and decide whether that level currently has any "
             "chickens on it. Notes for THIS oven: a bright glare/reflection strip along the very top is NOT a level; the two "
             "black door-stop bars near the top-centre are NOT chickens; bare metal spit rods with no chickens are empty; do NOT "
             "treat the stainless bench at the bottom as a level; the top level may be partly cut off at the top edge — if "
             "chickens are visible there it still counts as loaded. Reply with EXACTLY 6 characters and nothing else: one digit "
             "per level from top (level 1) to bottom (level 6), '1' if that level has chickens or '0' if it is empty. "
             "Write the 6 characters JOINED TOGETHER with NO spaces, commas or separators. "
             "Example: 111100 means levels 1-4 have chickens and levels 5-6 are empty.")
# --- LOCKED box positions for THIS camera (fractions of frame H; x = 21%..81% of W). Boxes get
#     shorter toward the bottom because of the downward angle. Set 2026-06-13 with the owner. ---
_ROT_BOXES=[(0.005,0.155),(0.165,0.300),(0.328,0.453),(0.465,0.580),(0.590,0.695),(0.705,0.795)]
_ROT_BOX_X=(0.21,0.81)
_ROT_BOX_PROMPT=("This image shows 6 horizontal strips stacked top to bottom, each numbered 1-6 (green number, top-left of "
                 "each strip). Every strip is a close-up of ONE shelf of a rotisserie chicken oven: strip 1 = top shelf, "
                 "strip 6 = bottom shelf. For EACH strip decide: does it contain chicken (whole roast chickens / chicken "
                 "meat) = 1, OR is it empty/bare (you see only metal spit rods, a wire grid, glass, empty dark space, or the "
                 "two ROUND BLACK KNOBS / handles of the oven — none of which are chicken) = 0. A bare metal spit with no chickens on it is EMPTY (0). If a strip shows only the bottoms/legs of chickens dangling from the shelf ABOVE while its own spit is bare, that is EMPTY (0) too. Reply with EXACTLY 6 digits and nothing else, one per strip from top (strip 1) to bottom "
                 "(strip 6), JOINED TOGETHER with NO spaces or separators. Example: 111110 means strips 1-5 have chicken and strip 6 is empty. "
                 "IMPORTANT: if a PERSON or large object is blocking the view of ANY strip so you cannot clearly see the "
                 "shelf behind them, reply with exactly the single word BLOCKED (instead of digits) — do not guess.")
# Combined occupancy + DONENESS read (one call). Each strip → one letter by the chickens' colour, allowing for the
# bright glare off the heating elements. Trained-eye criteria from the owner's labelled on-spit photos.
_ROT_DONE_PROMPT=("This image shows 6 horizontal strips stacked top to bottom, numbered 1-6 (green number, top-left of each "
                  "strip). Each strip is a close-up of ONE shelf of a rotisserie chicken oven (strip 1 = top). There is a "
                  "bright white glare from the heating elements behind the chickens — judge the chickens themselves, not the "
                  "glare. For EACH strip output ONE character for its cooking state by colour:\n"
                  "0 = EMPTY (no chicken: only metal spit rods, wire grid, glass, dark/empty space, or the two ROUND BLACK KNOBS/handles of the oven)\n"
                  "N = NOT READY (raw/early: pale, white or pinkish, glossy skin, little or no browning)\n"
                  "A = ALMOST READY (partly cooked: patchy light-to-medium browning developing, still uneven)\n"
                  "R = READY (cooked: even golden-brown skin across the whole chicken)\n"
                  "O = OVERDONE (very dark brown / mahogany, with charred or blackened patches on the ridges)\n"
                  "IMPORTANT: the bright glare can make RAW chicken look golden. If a strip's chickens look pale, white or pink "
                  "ANYWHERE, it is NOT ready — use N or A, never R. Only answer R when the skin is clearly an EVEN golden-brown "
                  "all over with NO pale or pink areas. When unsure between two states, choose the LESS cooked one. "
                  "TOP-LIGHT NOTE: a lamp above the oven lights the TOP strips (1 and 2) more strongly, so their cooked "
                  "skin can look pale or washed-out — that paleness is from the bright LIGHT, not from being raw. Judge the "
                  "brown COLOUR through the brightness: golden-brown skin under strong light is still READY. The top shelf "
                  "is closest to the heat and cooks FASTEST, so it should rarely read LESS cooked than the strip directly "
                  "below it. Only call a TOP strip not-ready if it is genuinely PINK or WHITE with NO browning at all. "
                  "COOKING ORDER (very important): chickens are ALWAYS loaded from the TOP shelf downward and the top cooks "
                  "first, so doneness ALWAYS decreases from strip 1 (most cooked) down to strip 6 (least cooked). A lower "
                  "strip is NEVER more cooked than a strip above it. If a lower strip looks more browned than a higher one, "
                  "you have mis-read one of them — re-judge so the cooked order runs 1 >= 2 >= 3 >= 4 >= 5 >= 6 (empty shelves aside). "
                  "Judge ONLY chickens sitting on THIS strip's own spit: if a strip shows just the bottoms/legs of chickens "
                  "hanging DOWN from the shelf above while its own spit rod is bare, that strip is EMPTY = 0. "
                  "Reply with EXACTLY 6 characters, one per strip from top (strip 1) to bottom (strip 6), each being one of "
                  "0 N A R O, JOINED TOGETHER with NO spaces, commas or separators, and NOTHING else. Example: RRANO0 (strip1 ready, strip2 ready, strip3 almost, strip4 not-ready, "
                  "strip5 overdone, strip6 empty). Someone may be standing in front of the oven, but the LEFT and RIGHT "
                  "ends of every shelf almost always stay visible past them — judge each strip from whatever part you CAN "
                  "see (the visible ends alone clearly show whether that shelf is EMPTY or has chickens on it). Do NOT reply "
                  "BLOCKED just because a person, hand or arm is partly in the way. ONLY reply with the single word BLOCKED "
                  "if the ENTIRE image is so completely obscured that you cannot see ANY part of ANY shelf.")
_DONE_LABELS={"N":"not_ready","A":"almost_ready","R":"ready","O":"overdone"}
def _rotcam_save_crops(jpeg,donepat):
    # auto-build the on-spit training set: save each loaded row's strip into rotcam_dataset/<class>/, throttled per
    # class so the rare-but-important READY/OVERDONE shots get collected without drowning in NOT_READY frames.
    if not jpeg or not donepat or len(donepat)!=6: return
    try:
        from PIL import Image; import io
        now=time.time(); seen=ROTCAM.setdefault("crop_ts",{})
        im=None; cal=None
        for i in range(6):
            cls=_DONE_LABELS.get(donepat[i].upper())
            if not cls: continue
            gap=60 if cls in ("ready","overdone") else 240   # collect ready/overdone every 1 min, others every 4 min
            if now-seen.get(cls,0)<gap: continue
            if im is None:
                im=Image.open(io.BytesIO(jpeg)).convert("RGB"); W,H=im.size; cal=_rot_cal6()
            x1,y1,x2,y2=_rot_rect_px(cal[i],W,H)
            if x2-x1<2 or y2-y1<2: continue
            seen[cls]=now
            d=os.path.join(BASE_DIR,"rotcam_dataset",cls); os.makedirs(d,exist_ok=True)
            im.crop((x1,y1,x2,y2)).save(os.path.join(d,"row%d_%d.jpg"%(i+1,int(now))),"JPEG",quality=82)
    except Exception: pass
def _clamp01(v):
    try: return max(0.0,min(1.0,float(v)))
    except Exception: return 0.0
def _rot_cal():
    # the owner's box calibration: per-row [top,bottom] bands, shared [x1,x2], a uniform vertical offset, and a
    # diagonal skew (each row nudged sideways to follow the camera angle). Falls back to the locked defaults.
    rc=db.get("rotcam_config") or {}
    boxes=rc.get("boxes")
    if not (isinstance(boxes,list) and len(boxes)==6 and all(isinstance(p,(list,tuple)) and len(p)==2 for p in boxes)):
        boxes=[list(b) for b in _ROT_BOXES]
    bx=rc.get("box_x")
    if not (isinstance(bx,list) and len(bx)==2): bx=list(_ROT_BOX_X)
    try: off=max(-0.3,min(0.3,float(rc.get("box_offset") or 0)))
    except Exception: off=0.0
    try: skew=max(-0.3,min(0.3,float(rc.get("box_skew") or 0)))
    except Exception: skew=0.0
    return boxes,bx,off,skew
def _rot_box_px(i,W,H,boxes,bx,off,skew):
    a=_clamp01(boxes[i][0]+off); b=_clamp01(boxes[i][1]+off)
    if b<a: a,b=b,a
    sh=skew*(i-2.5)                       # rows above centre lean one way, below the other
    x1=_clamp01(bx[0]+sh); x2=_clamp01(bx[1]+sh)
    if x2<x1: x1,x2=x2,x1
    return int(W*x1),int(H*a),int(W*x2),int(H*b)
def _rot_cal6():
    # 6 fully-independent shelf rectangles [x1,y1,x2,y2] in fractions. If the owner has dragged/resized them
    # (rotcam_config.boxes6) use those; otherwise derive them from the legacy per-row/offset/skew calibration.
    rc=db.get("rotcam_config") or {}
    b6=rc.get("boxes6")
    if isinstance(b6,list) and len(b6)==6 and all(isinstance(r,(list,tuple)) and len(r)==4 for r in b6):
        return [[_clamp01(r[0]),_clamp01(r[1]),_clamp01(r[2]),_clamp01(r[3])] for r in b6]
    boxes,bx,off,skew=_rot_cal(); out=[]
    for i in range(6):
        a=_clamp01(boxes[i][0]+off); b=_clamp01(boxes[i][1]+off)
        if b<a: a,b=b,a
        sh=skew*(i-2.5)
        x1=_clamp01(bx[0]+sh); x2=_clamp01(bx[1]+sh)
        if x2<x1: x1,x2=x2,x1
        out.append([x1,a,x2,b])
    return out
def _rot_rect_px(r,W,H):
    x1=_clamp01(r[0]); y1=_clamp01(r[1]); x2=_clamp01(r[2]); y2=_clamp01(r[3])
    if x2<x1: x1,x2=x2,x1
    if y2<y1: y1,y2=y2,y1
    return int(W*x1),int(H*y1),int(W*x2),int(H*y2)
def _rotcam_boxes_composite(jpeg):
    # crop the 6 calibrated shelf boxes and stack them into one labelled image so the AI judges each shelf alone.
    try:
        from PIL import Image, ImageDraw; import io
        im=Image.open(io.BytesIO(jpeg)).convert("RGB"); W,H=im.size
        cal=_rot_cal6(); cw=640; gap=6; strips=[]
        for i in range(6):
            x1,y1,x2,y2=_rot_rect_px(cal[i],W,H)
            c=im.crop((x1,y1,x2,y2))
            if c.width<2 or c.height<2: c=Image.new("RGB",(cw,8),(15,15,15))
            c=c.resize((cw,max(1,int(c.height*cw/max(1,c.width)))))
            strips.append(c)
        # Even out the top-light wash-out: a lamp above makes the TOP shelves brighter, so cooked chicken up
        # there looks pale/raw to the camera while the dimmer bottom shelves look more done. Normalise each
        # strip's brightness toward the median so the AI compares cook COLOUR fairly, not lighting.
        if (db.get("rotcam_config") or {}).get("even_lighting",True) and len(strips)>=2:
            try:
                from PIL import ImageEnhance, ImageStat
                means=[max(1.0,ImageStat.Stat(s.convert("L")).mean[0]) for s in strips]
                tgt=sorted(means)[len(means)//2]                       # median brightness across the shelves
                for i,s in enumerate(strips):
                    f=max(0.7,min(1.4,tgt/means[i]))                   # clamp so we never over-correct
                    if abs(f-1.0)>0.05: strips[i]=ImageEnhance.Brightness(s).enhance(f)
            except Exception: pass
        comp=Image.new("RGB",(cw,sum(s.height for s in strips)+gap*(len(strips)+1)),(15,15,15))
        dr=ImageDraw.Draw(comp); y=gap
        for i,s in enumerate(strips,1):
            comp.paste(s,(0,y)); dr.rectangle([0,y,cw-1,y+s.height-1],outline=(0,255,0),width=2)
            dr.text((5,y+3),str(i),fill=(0,255,0)); y+=s.height+gap
        out=io.BytesIO(); comp.save(out,"JPEG",quality=78); return out.getvalue()
    except Exception:
        return None
_DONE_PCT={"0":0,"N":10,"A":50,"R":90,"O":100}
def _rotcam_corr_guidance():
    # Turn the owner's saved ground-truth corrections into a short instruction the model reads on every call —
    # this is how the saved labels actually get USED: systematic bias + a couple of recent worked examples.
    try:
        cors=(db.get("rotcam_corrections",[]) or [])[-12:]
        if not cors: return ""
        derr=[]; focc=0; ftot=0
        for c in cors:
            sh=c.get("shelves") or []; aidn=(c.get("ai_done") or ""); ailv=(c.get("ai_levels") or "")
            for i,s in enumerate(sh):
                tocc=1 if (s or {}).get("occ")=="loaded" else 0
                aocc=1 if (i<len(ailv) and ailv[i]=="1") else 0
                if tocc!=aocc: focc+=1
                ftot+=1
                if tocc and i<len(aidn) and aidn[i] in _DONE_PCT:
                    derr.append(_DONE_PCT[aidn[i]]-int((s or {}).get("cooked_pct",0)))   # +ve = AI over-stated doneness
        lines=["OPERATOR FEEDBACK — the human has corrected your past reads %d times; do not repeat these mistakes:"%len(cors)]
        if derr:
            avg=sum(derr)/len(derr)
            if avg>=12: lines.append("- You tend to OVER-state how cooked rows are. Read doneness LOWER / more conservatively.")
            elif avg<=-12: lines.append("- You tend to UNDER-state how cooked rows are. Read doneness HIGHER.")
        if ftot and focc/ftot>=0.2: lines.append("- You sometimes misjudge whether a shelf is loaded. Look at the spit ends past any person; only call a shelf empty when the rod is clearly bare.")
        ex=[]
        for c in reversed(cors):
            a=(c.get("activity") or "").strip(); n=(c.get("notes") or "").strip()
            if c.get("rows_off"): ex.append("truth: %d row(s) came OFF that time%s"%(c.get("rows_off"),(" ("+a+")" if a else "")))
            elif n: ex.append("note: "+n[:90])
            if len(ex)>=2: break
        for e in ex: lines.append("- "+e)
        return "\n".join(lines) if len(lines)>1 else ""
    except Exception: return ""

def _rotcam_gemini_read(jpeg):
    # PURE read — sends the frame to Gemini and parses it, WITHOUT touching shared ROTCAM counting state.
    # Safe to call from many threads at once (parallel auto-trace reads). Returns a result dict.
    out={"raw":"","levels":"","done":"","count":None,"blocked":False,"comp_b64":None,"err":None}
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key: out["err"]="No Gemini API key configured"; return out
    _gem_count_call()                 # track usage/cost (thread-safe)
    comp=_rotcam_boxes_composite(jpeg)
    done_mode=bool(cfg.get("doneness_enabled")) and comp is not None   # read colour/doneness per row in the same call
    if comp is not None:
        img=comp; prompt=(_rot_prompt("doneness") if done_mode else _rot_prompt("occupancy"))   # per-box strips (preferred) — owner-editable
        out["comp_b64"]="data:image/jpeg;base64,"+__import__("base64").b64encode(comp).decode()
    else:
        img=_downscale_jpeg(jpeg); prompt=_rot_prompt("whole")   # fallback: whole frame — owner-editable
    _gd=_rotcam_corr_guidance()
    if _gd: prompt=(prompt or "")+"\n\n"+_gd   # feed the owner's saved corrections back into every read
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":64}
    if "2.5" in model or "thinking" in model.lower():
        gencfg["thinkingConfig"]={"thinkingBudget":0}   # 2.5 is a "thinking" model — skip reasoning, just answer
    body={"contents":[{"parts":[{"text":prompt},
          {"inline_data":{"mime_type":"image/jpeg","data":__import__("base64").b64encode(img).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        cand=(data.get("candidates") or [{}])[0]
        parts=((cand.get("content") or {}).get("parts")) or []
        txt="".join(p.get("text","") for p in parts if isinstance(p,dict))
        out["raw"]=(txt or "").strip()
        if not txt: out["err"]="Gemini returned no answer (finish: %s)"%cand.get("finishReason","?"); return out
        txtc=re.sub(r"[\s,;/|.\-]+","",txt)          # collapse spaces/separators: the model sometimes replies "O R A N N N"
        if done_mode:                                # combined occupancy+doneness: 6 chars of 0/N/A/R/O
            dm=re.search(r"[0NAROnaro]{6}",txtc)
            if "block" in txt.lower() and not dm: out["blocked"]=True; out["err"]="view blocked — someone at the oven"; return out
            if dm:
                out["done"]=dm.group().upper()
                out["levels"]="".join("0" if c=="0" else "1" for c in out["done"])   # derive occupancy from doneness
                out["count"]=out["levels"].count("1"); return out
            # no doneness pattern parsed → fall through to plain occupancy parsing below
        mm=re.search(r"[01]{6}",txtc)                # per-level pattern e.g. 111100 → count the loaded levels
        if "block" in txt.lower() and not mm:        # someone standing in front → skip this read, don't touch stock
            out["blocked"]=True; out["err"]="view blocked — someone at the oven"; return out
        if mm: out["levels"]=mm.group(); out["count"]=mm.group().count("1"); return out
        m=re.search(r"\d+",txt)                       # fallback: a plain count
        if not m: out["err"]="Gemini reply had no count: "+txt[:40]; return out
        out["count"]=int(m.group()); return out
    except Exception as e:
        rd=getattr(e,"read",None)
        if rd:
            try: out["err"]="Gemini error: "+e.read().decode()[:140]; return out
            except Exception: pass
        out["err"]=str(e); return out

def _rotcam_count(jpeg):
    # Stateful wrapper for the MAIN counter: do a read, then apply it to shared ROTCAM state (as before).
    r=_rotcam_gemini_read(jpeg)
    if r.get("comp_b64") is not None: ROTCAM["last_comp"]=r["comp_b64"]
    ROTCAM["last_raw"]=r.get("raw","")   # always reflect the latest reply (even empty) — matches the old behaviour
    if r.get("blocked"): ROTCAM["last_blocked_ts"]=time.time()
    if r.get("err"): return None,r["err"]
    if r.get("done"):
        ROTCAM["done"]=r["done"]; ROTCAM["levels"]=r["levels"]
        _rotcam_save_crops(jpeg,r["done"])           # auto-collect on-spit training crops, labelled by doneness
        return r["count"],None
    if r.get("levels"): ROTCAM["levels"]=r["levels"]; return r["count"],None
    if r.get("count") is not None: return r["count"],None
    return None,"no read"
# ===== UNLOADING-BENCH WATCHER =====================================================
# Cooked rows are ALWAYS placed on the stainless bench (bottom of frame) before going to
# the warmer. Counting loaded shelves can't catch removals (staff slide rows up + stand in
# front), but the bench always shows the cooked row. So: watch the bench; when a fresh row
# of cooked chickens appears (confirmed over 2 reads) → +birds_per_row to available. The
# bench clearing (moved to warmer) is ignored — those birds are still available stock.
_BENCH_BOX=(0.0,1.0,0.78,1.0)   # FULL bottom strip — bench is on wheels & shifts left/right/partial; top kept just below the oven so the bottom shelf isn't counted
_BENCH_PROMPT=("This is the bottom strip of a rotisserie chicken shop, below the oven. It shows the stainless "
               "unloading bench, which is on WHEELS and may be shifted left, right, centre, or only partly in "
               "view. A 'row' is a group of roasted chickens (about 4) placed together when pulled off the spit. "
               "How many rows of cooked, GOLDEN/BROWN WHOLE CHICKENS are resting on the bench right now? "
               "IMPORTANT: ignore bare steel, floor tiles, metal spikes, wire frames/cages, tongs, trays, the "
               "fryer baskets (often on the right), and any PEOPLE (heads, bodies, arms, gloved hands) — count "
               "ONLY whole, intact, rounded roasted chickens sitting on the bench surface, wherever along the "
               "strip they are. Do NOT count BUTTERFLIED / flattened / spatchcocked / split-open / halved or "
               "quartered chickens — those are a different product and must be ignored; count only plump WHOLE "
               "birds. If the bench is rolled out of view or completely blocked, reply the single word BLOCKED. "
               "Otherwise reply ONLY one digit: 0, 1, 2 or 3.")
def _rotcam_bench_crop(jpeg):
    try:
        from PIL import Image; import io
        im=Image.open(io.BytesIO(jpeg)).convert("RGB"); W,H=im.size
        x1,x2,y1,y2=_BENCH_BOX
        c=im.crop((int(W*x1),int(H*y1),int(W*x2),int(H*y2)))
        if c.width>720: c=c.resize((720,max(1,int(c.height*720/c.width))))
        out=io.BytesIO(); c.save(out,"JPEG",quality=78); return out.getvalue()
    except Exception:
        return None
def _rotcam_bench_count(jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key: return None
    crop=_rotcam_bench_crop(jpeg)
    if crop is None: return None
    _gem_count_call()
    ROTCAM["bench_comp"]="data:image/jpeg;base64,"+__import__("base64").b64encode(crop).decode()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":32}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    body={"contents":[{"parts":[{"text":_BENCH_PROMPT},
          {"inline_data":{"mime_type":"image/jpeg","data":__import__("base64").b64encode(crop).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        cand=(data.get("candidates") or [{}])[0]
        parts=((cand.get("content") or {}).get("parts")) or []
        txt="".join(p.get("text","") for p in parts if isinstance(p,dict))
        if not txt: return None
        if "block" in txt.lower() and not re.search(r"\d",txt): return None   # bench fully hidden → skip
        m=re.search(r"\d",txt)
        if not m: return None
        return max(0,min(3,int(m.group())))
    except Exception:
        return None
# ===== WALK-IN WATCH — "a customer is waiting and nobody is serving" =========================
# Two cameras ARE the two zones (no zone-drawing needed): the CUSTOMER camera (dining/counter side)
# and the STAFF camera (behind the servery). Alert only when a person is seen on the customer cam AND
# nobody is on the staff cam, held for `delay_secs` — the delay is what stops it crying wolf as staff
# step in and out of frame during a rush. Reuses the rotisserie's Gemini key and call meter.
WALKIN={"person":False,"staff":False,"since":0.0,"alert":False,"last":0.0,"err":"","checks":0}
_WALKIN_PROMPT=("Is there at least one PERSON visible in this photo? "
                "Answer with one word only: YES or NO.")
def _walkin_cfg(): return db.get("walkin",{}) or {}
# Local motion gate. Asking the AI every 2s would cost ~20k calls/day; but a shop where NOTHING has
# changed since the last frame can't have changed answer either. So we grab frames fast and cheaply,
# and only spend an AI call when the picture actually moved (or the cached answer has gone stale).
_WALKIN_SIG={"cust":None,"staff":None}
_WALKIN_CACHE={"person":None,"staff":None,"at":0.0}
_WALKIN_RECHECK=30      # force a fresh AI look at least this often, even in a dead-still frame
_MOTION_THRESHOLD=6.0   # mean per-pixel difference on a 48x27 grey thumbnail
def _frame_sig(jpeg):
    try:
        from PIL import Image
        import io as _io
        im=Image.open(_io.BytesIO(jpeg)).convert("L").resize((48,27))
        return im.tobytes()          # not getdata(): deprecated in Pillow 14
    except Exception:
        return None
def _frame_moved(prev,cur):
    """True if the picture changed enough to be worth an AI call (or if we can't tell — fail toward asking)."""
    if prev is None or cur is None or len(prev)!=len(cur): return True
    diff=sum(abs(a-b) for a,b in zip(prev,cur))/float(len(cur))
    return diff>=_MOTION_THRESHOLD
def _walkin_ask(jpeg):
    """True/False if a person is visible, or None if we couldn't tell (never guesses)."""
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None
    try:
        from PIL import Image
        import io as _io
        im=Image.open(_io.BytesIO(jpeg)).convert("RGB")
        if im.width>720: im=im.resize((720,max(1,int(im.height*720/im.width))))
        buf=_io.BytesIO(); im.save(buf,"JPEG",quality=72); jpeg=buf.getvalue()
    except Exception: pass
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":8}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    body={"contents":[{"parts":[{"text":_WALKIN_PROMPT},
          {"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(jpeg).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt="".join(p.get("text","") for p in parts if isinstance(p,dict)).strip().upper()
        if txt.startswith("Y"): return True
        if txt.startswith("N"): return False
        return None
    except Exception as e:
        WALKIN["err"]=str(e)[:120]; return None
WALKIN_DIR=os.path.join(BASE_DIR,"walkin_log")
try: os.makedirs(WALKIN_DIR,exist_ok=True)
except Exception: pass
_WALKIN_KEEP=200   # entries (and their image pairs) to keep; oldest pruned
def _walkin_log_add(cust_jpeg,staff_jpeg,waited,outcome="alert"):
    """Record a detection WITH the two frames that caused it — the only way to judge, after the fact,
    whether a red light was a real walk-in or a false alarm.
    outcome: 'served' = staff arrived (waited = the FULL customer wait, arrival→served — the number the
    owner actually wants), 'left' = customer gave up, 'timeout' = episode never resolved."""
    ts=int(time.time()*1000)
    stamp=datetime.now().strftime("%Y%m%d_%H%M%S")
    ent={"ts":ts,"at":datetime.now().strftime("%a %d %b %H:%M:%S"),"waited":round(waited,1),
         "outcome":outcome,"cust_img":"","staff_img":""}
    for tag,jp in (("cust",cust_jpeg),("staff",staff_jpeg)):
        if not jp: continue
        fn="wi_%s_%s.jpg"%(stamp,tag)
        try:
            with open(os.path.join(WALKIN_DIR,fn),"wb") as f: f.write(jp)
            ent[tag+"_img"]=fn
        except Exception: pass
    with data_lock:
        log=list(db.get("walkin_log") or []); log.append(ent)
        drop=log[:-_WALKIN_KEEP]; log=log[-_WALKIN_KEEP:]
        db["walkin_log"]=log; save_data(db)
    for old in drop:            # delete the pruned entries' images so the folder can't grow forever
        for k in ("cust_img","staff_img"):
            try:
                if old.get(k): os.remove(os.path.join(WALKIN_DIR,old[k]))
            except Exception: pass
def _walkin_open_now(cfg):
    try:
        h=datetime.now().hour
        s=int(cfg.get("start_hour",10)); e=int(cfg.get("end_hour",21))
        return s<=h<e
    except Exception: return True
def walkin_loop():
    while True:
        cfg=_walkin_cfg(); iv=max(2,int(cfg.get("interval",5) or 5))
        try:
            if not (cfg.get("enabled") and cfg.get("customer_cam") and cfg.get("staff_cam")
                    and (_rotcam_cfg().get("gemini_key") or "").strip() and _walkin_open_now(cfg)):
                WALKIN.update({"alert":False,"since":0.0}); time.sleep(iv); continue
            ccam=_cam_by_id(cfg["customer_cam"]); scam=_cam_by_id(cfg["staff_cam"])
            cj,_=_snap_from(ccam) if ccam else (None,"no cam")
            WALKIN["checks"]=WALKIN.get("checks",0)+1
            now=time.time()
            sig=_frame_sig(cj)
            stale=(now-_WALKIN_CACHE["at"])>_WALKIN_RECHECK
            if _frame_moved(_WALKIN_SIG["cust"],sig) or stale or _WALKIN_CACHE["person"] is None:
                person=_walkin_ask(cj)
                _WALKIN_CACHE.update({"person":person,"at":now})
            else:
                person=_WALKIN_CACHE["person"]        # picture identical to last look → answer can't have changed
            _WALKIN_SIG["cust"]=sig
            if person is not True:                    # nobody waiting (or unreadable) → clear, and never
                if WALKIN.get("since") and WALKIN.get("ep_cust"):   # an open wait ends with the customer GONE
                    try: _walkin_log_add(WALKIN.pop("ep_cust",None),None,now-WALKIN["since"],outcome="left")
                    except Exception as le: print("walkin log:",le)
                WALKIN.pop("ep_cust",None)
                WALKIN.update({"person":False,"alert":False,"since":0.0})   # spend a call on the staff cam
                time.sleep(iv); continue
            sj,_=_snap_from(scam) if scam else (None,"no cam")
            ssig=_frame_sig(sj)
            if _frame_moved(_WALKIN_SIG["staff"],ssig) or stale or _WALKIN_CACHE["staff"] is None:
                staff=_walkin_ask(sj)
                _WALKIN_CACHE["staff"]=staff
            else:
                staff=_WALKIN_CACHE["staff"]
            _WALKIN_SIG["staff"]=ssig
            WALKIN.update({"person":True,"staff":bool(staff),"err":""})
            if staff is not False:                    # staff present (or unsure) → the wait (if any) is OVER
                if WALKIN.get("since") and WALKIN.get("ep_cust"):
                    # THE number the owner wants: customer arrived → staff appeared. Logged with the
                    # customer's arrival frame and the staff-arrival frame. (±interval seconds accuracy.)
                    try: _walkin_log_add(WALKIN.pop("ep_cust",None),sj,time.time()-WALKIN["since"],outcome="served")
                    except Exception as le: print("walkin log:",le)
                WALKIN.pop("ep_cust",None)
                WALKIN.update({"alert":False,"since":0.0}); time.sleep(iv); continue
            now=time.time()
            if not WALKIN["since"]:
                WALKIN["since"]=now
                WALKIN["ep_cust"]=cj                   # keep the ARRIVAL frame — the episode logs when it ends
            delay=max(0,int(cfg.get("delay_secs",10) if cfg.get("delay_secs") is not None else 10))
            if (now-WALKIN["since"])>=delay and not WALKIN["alert"]:
                WALKIN.update({"alert":True,"last":now})   # red light only — the log entry comes when the wait ENDS
            if (now-WALKIN["since"])>900 and WALKIN.get("ep_cust"):   # 15 min unresolved → log and reset (someone seated, not queuing)
                try: _walkin_log_add(WALKIN.pop("ep_cust",None),sj,now-WALKIN["since"],outcome="timeout")
                except Exception as le: print("walkin log:",le)
                WALKIN.update({"alert":False,"since":0.0})
        except Exception as e:
            WALKIN["err"]=str(e)[:120]
        time.sleep(iv)

# ===== DISPLAY FOOD WATCH — "which hot/cold display trays are running low" ====================
# Each tray is a named RECTANGLE (crop box) on one of the display cameras (192.168.0.153 / .78).
# Every `interval` seconds we grab each camera once, crop out each tray, and ask Gemini how full it
# is (FULL / LOW / EMPTY). Trust first, like the walk-in watch: every read is logged with the crop it
# judged, levels show on a dash tile, and it is VISUAL-ONLY until the owner opts into sound
# ([[alarm-preferences]]). A tray must read the SAME low/empty answer TWICE running before it flags,
# so a hand reaching in for one frame never cries wolf.
DISPLAYW={}   # tray id -> {level,raw,at,err,sig,pend,since,img}
_DISPLAY_RECHECK=600    # force a fresh AI look at least this often even if the crop looks unchanged (10 min)
_DISPLAY_PROMPT=("This photo is ONE food tray in a takeaway shop's hot/cold food display. "
                 "How full is the tray of food right now? Ignore the tray rim, labels and any tongs. "
                 "Answer with ONE word only: FULL, LOW, or EMPTY. "
                 "FULL = plenty left; LOW = running down, refill soon; EMPTY = little or nothing left.")
DISPLAY_DIR=os.path.join(BASE_DIR,"display_log")
try: os.makedirs(DISPLAY_DIR,exist_ok=True)
except Exception: pass
_DISPLAY_KEEP=300       # log entries (and their crop images) to keep; oldest pruned
def _display_cfg(): return db.get("display_watch",{}) or {}
def _display_trays():
    return [t for t in (_display_cfg().get("trays") or []) if t.get("id") and t.get("cam")]
def _display_open_now(cfg):
    try:
        h=datetime.now().hour
        return int(cfg.get("start_hour",10))<=h<int(cfg.get("end_hour",21))
    except Exception: return True
def _crop_box(data,box):
    """Crop a fractional rectangle box={x,y,w,h} (each 0..1) out of a JPEG. Returns the whole frame
    unchanged if there's no usable box (so an un-cropped tray still works)."""
    try:
        if not box: return data
        x=max(0.0,min(1.0,float(box.get("x",0)))); y=max(0.0,min(1.0,float(box.get("y",0))))
        w=max(0.0,min(1.0,float(box.get("w",1)))); h=max(0.0,min(1.0,float(box.get("h",1))))
        if w<=0.02 or h<=0.02: return data
        from PIL import Image; import io
        im=Image.open(io.BytesIO(data)); im.load()
        if im.mode!="RGB": im=im.convert("RGB")
        W,H=im.size
        l=int(x*W); t=int(y*H); r=int(min(W,(x+w)*W)); b=int(min(H,(y+h)*H))
        if r-l<4 or b-t<4: return data
        im=im.crop((l,t,r,b))
        out=io.BytesIO(); im.save(out,"JPEG",quality=88); return out.getvalue()
    except Exception:
        return data
def _display_ask(jpeg):
    """FULL/LOW/EMPTY for one tray crop -> ('ok'|'low'|'empty', raw), or (None, raw) if unreadable."""
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None,"no key/frame"
    img=_downscale_jpeg(jpeg)
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":8}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    prompt=(_display_cfg().get("prompt") or _DISPLAY_PROMPT)
    body={"contents":[{"parts":[{"text":prompt},
          {"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(img).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt="".join(p.get("text","") for p in parts if isinstance(p,dict)).strip().upper()
        if "EMPTY" in txt: return "empty",txt
        if "FULL" in txt: return "ok",txt
        if "LOW" in txt: return "low",txt
        return None,(txt or "empty reply")
    except Exception as e:
        return None,("error: "+str(e)[:100])
def _display_log_add(tray,crop_jpeg,level):
    """Record a confirmed level change WITH the crop that caused it — so the owner can audit the AI's
    judgement before ever turning on sound (the same trust path that made the walk-in watch reliable)."""
    stamp=datetime.now().strftime("%Y%m%d_%H%M%S")
    ent={"ts":int(time.time()*1000),"at":datetime.now().strftime("%a %d %b %H:%M:%S"),
         "tray":tray.get("name") or tray.get("id"),"tid":tray.get("id"),"level":level,"img":""}
    if crop_jpeg:
        fn="dw_%s_%s.jpg"%(stamp,re.sub(r'[^A-Za-z0-9]','',str(tray.get('id'))[:12]) or "t")
        try:
            with open(os.path.join(DISPLAY_DIR,fn),"wb") as f: f.write(crop_jpeg)
            ent["img"]=fn
        except Exception: pass
    with data_lock:
        log=list(db.get("display_log") or []); log.append(ent)
        drop=log[:-_DISPLAY_KEEP]; log=log[-_DISPLAY_KEEP:]
        db["display_log"]=log; save_data(db)
    for old in drop:
        try:
            if old.get("img"): os.remove(os.path.join(DISPLAY_DIR,old["img"]))
        except Exception: pass
def _display_check_once(force=False,save_preview=False):
    """Run one full sweep of every tray. Returns [{id,name,level,raw,err,preview?}]. `force` skips the
    motion/stale gate (used by the Test button); `save_preview` returns the crop as base64 for setup."""
    cfg=_display_cfg(); trays=_display_trays(); out=[]
    frames={}    # cam id -> (jpeg,err); each camera grabbed at most once per sweep
    for t in trays:
        cid=t["cam"]
        if cid not in frames:
            cam=_cam_by_id(cid); frames[cid]=(_snap_from(cam,timeout=25) if cam else (None,"camera not found"))
        jpeg,err=frames[cid]
        st=DISPLAYW.setdefault(t["id"],{"level":None,"raw":"","at":0.0,"err":"","sig":None,"pend":None,"since":0.0,"img":""})
        row={"id":t["id"],"name":t.get("name") or t["id"],"level":st.get("level"),"raw":"","err":""}
        if err or not jpeg:
            st["err"]=err or "no frame"; row["err"]=st["err"]; out.append(row); continue
        crop=_crop_box(jpeg,t.get("crop")) if t.get("crop") else jpeg
        sig=_frame_sig(crop)
        stale=(time.time()-st.get("at",0))>_DISPLAY_RECHECK
        if not force and not (_frame_moved(st.get("sig"),sig) or stale or st.get("level") is None):
            st["sig"]=sig; row["level"]=st.get("level"); row["raw"]=st.get("raw",""); out.append(row); continue
        level,raw=_display_ask(crop)
        st["sig"]=sig; st["raw"]=raw; st["at"]=time.time(); st["err"]=""
        row["raw"]=raw
        if level is None:
            row["level"]=st.get("level"); row["err"]="unreadable"
        else:
            # two equal reads must agree before a change is committed (debounce hands/blur/motion)
            if level!=st.get("level"):
                if st.get("pend")==level:
                    st["level"]=level; st["pend"]=None; st["since"]=time.time()
                    _display_log_add(t,crop,level)
                else:
                    st["pend"]=level   # first sighting of the new level → hold for confirmation
            else:
                st["pend"]=None
            row["level"]=st.get("level")
        if save_preview:
            try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(crop)).decode()
            except Exception: pass
        out.append(row)
    return out
def display_loop():
    while True:
        cfg=_display_cfg(); iv=max(15,int(cfg.get("interval",90) or 90))
        try:
            if not (cfg.get("enabled") and _display_trays() and (_rotcam_cfg().get("gemini_key") or "").strip()
                    and _display_open_now(cfg)):
                time.sleep(iv); continue
            _display_check_once()
        except Exception as e:
            print("display_loop:",str(e)[:120])
        time.sleep(iv)
def _display_low_trays():
    """Trays currently flagged low or empty (for the tile + alarm), most urgent first."""
    order={"empty":0,"low":1}
    hits=[]
    for t in _display_trays():
        st=DISPLAYW.get(t["id"]) or {}
        if st.get("level") in ("empty","low"):
            hits.append({"id":t["id"],"name":t.get("name") or t["id"],"level":st["level"]})
    hits.sort(key=lambda h:order.get(h["level"],9))
    return hits

# ===== FOOD WATCH (salad bar + hot bar, whole-display AI read) =====
# Shadow mode by design: it reads both displays on a timer and LOGS what it sees — nothing is shown on the
# dash and nothing alarms. Marcel reviews the log in his Claude chat until he trusts it (13 Oct 2026).
# Unlike display_watch (fixed per-tray crops) this sends the WHOLE display and asks the AI to find each dish
# by its look, because staff re-space trays, pull a salad, or park the container stack on top of one.
FOODW_DIR=os.path.join(BASE_DIR,"foodwatch_log")
try: os.makedirs(FOODW_DIR,exist_ok=True)
except Exception: pass
FOODW={"last_at":0.0,"last_err":"","checks_today":0,"day":"","displays":{}}   # display key -> {at,err,dishes:{name:{level,pend,since,note}}}
_FOODW_KEEP=150         # log entries kept (a few hours). Was 1500 = ~900 KB inside the main data file on every save; Marcel 15 Nov: delete it
_FOODW_PHOTO_EVERY=900  # also keep a photo at least this often per display (s), even with no change
_FOODW_CROP={"salad":{"x":0.22,"y":0.30,"w":0.64,"h":0.50},   # the cabinet only (fractions of the frame)
             "hot":{"x":0.15,"y":0.30,"w":0.62,"h":0.50}}
_FOODW_SALADS=[
    ("Ancient Grains Salad","red pomegranate seeds over a grain mix (farro/quinoa), parsley, almonds"),
    ("Pumpkin & Beetroot","orange roast pumpkin cubes beside white feta and pearl couscous, some beetroot"),
    ("Chinese Chicken Salad","green edamame and/or a strip of golden crispy noodles over shredded cabbage and carrot"),
    ("Slaw","purple (red) cabbage strip over pale shredded white cabbage"),
    ("Broccoli & Greens","dark green broccoli florets, kale, sugar snap peas, dark currants"),
    ("Greek Salad","yellow capsicum strips, white feta cubes, red onion, cucumber, olives"),
    ("Chicken Avocado","rows of sliced pale-green avocado over pulled chicken"),
]
_FOODW_HOT={
    "normal":[("BBQ chicken","whole/half roast chickens on the perforated rack, far left (slot 1)"),
              ("Butterflied chicken","flattened butterflied chicken pieces in sauce (slot 2)"),
              ("Gravy","small pan in the BACK of slot 3 (3A), often lidded — say 'covered' if lidded"),
              ("Fried chicken","golden crumbed fried chicken pieces, FRONT of slot 3 (3B)"),
              ("Roast potatoes & pumpkin","roast potato chunks and orange pumpkin filling all of slot 4"),
              ("Scallop potatoes","creamy pale-yellow layered potato bake (slot 5)"),
              ("Mac & cheese","orange-yellow baked macaroni and cheese (slot 6)")],
    "tuesday":[("BBQ chicken","whole/half roast chickens on the perforated rack, far left (slot 1)"),
               ("Butterflied chicken","flattened butterflied chicken pieces in sauce (slot 2)"),
               ("$1 wings","chicken wings in the BACK container of slot 3 (3A)"),
               ("Fried chicken","golden crumbed fried chicken pieces in the FRONT container of slot 3 (3B)"),
               ("Gravy","lidded pan in the BACK of slot 4 (4A) — say 'covered' if lidded"),
               ("Roast potatoes & pumpkin","roast potato chunks and orange pumpkin, FRONT of slot 4 (4B)"),
               ("Scallop potatoes","creamy pale-yellow layered potato bake (slot 5)"),
               ("Mac & cheese","orange-yellow baked macaroni and cheese (slot 6)")],
}
_FOODW_PIECE_LOW={"BBQ chicken":1,"Butterflied chicken":1,"Fried chicken":3,"$1 wings":4}   # pieces at/below = LOW
def _foodw_cfg():
    c=dict(db.get("foodwatch") or {})
    c.setdefault("enabled",False); c.setdefault("interval",60)
    c.setdefault("start","10:00"); c.setdefault("end","20:30")
    c.setdefault("salad_cam","4c571296"); c.setdefault("hot_cam","d9d97792")
    return c
def _foodw_open_now(c):
    try:
        now=datetime.now().strftime("%H:%M")
        return str(c.get("start","10:00"))<=now<str(c.get("end","20:30"))
    except Exception: return True
def _foodw_menu(which):
    c=_foodw_cfg()
    if which=="salad": return [tuple(x) for x in (c.get("salads") or _FOODW_SALADS)]
    key="tuesday" if datetime.now().weekday()==1 else "normal"
    return [tuple(x) for x in ((c.get("hot") or {}).get(key) or _FOODW_HOT[key])]
_FOODW_LEVELS=("Levels: \"full\" = looks about as full as it should (as in the reference if there is one); \"ok\" = clearly "
    "served from but more than about half left; \"low\" = roughly a third or less left, or a large patch of bare bowl/pan "
    "showing - time to refill soon; \"empty\" = almost nothing left; \"covered\" = lid on; \"missing\" = not on display at all; "
    "\"unclear\" = more than about a third of it is hidden (containers, people, packaging) - don't guess. For chicken "
    "dishes also count the pieces you can see (\"pieces\"). A small sauce or "
    "condiment tub sitting where a dish should be is not that dish - call the dish \"missing\".")
def _foodw_prompt(which):
    # 14 Oct 2026: level words instead of a pct-with-worked-example — the example ("back 5, front 80") was being parroted
    # for every salad. Tested on recorded frames with gemini-3.8-flash: matches a human read on both displays.
    menu=_foodw_menu(which)
    lines="\n".join("- %s: %s"%(n,d) for n,d in menu)
    if which=="salad":
        where=("Overhead camera over a takeaway shop's chilled SALAD display. Each salad is a strip of salad in a white bowl lined "
               "with cos lettuce leaves. The lettuce is GARNISH - ignore it; judge only the coloured salad strip. Staff serve from "
               "the BACK of the bowl (top of the photo), so bare white bowl or bare lettuce shows at the back (top) end first and "
               "the strip gets SHORTER from the top. A band of glass reflection/glare runs across the upper part of the photo - "
               "look through it; glare is not empty bowl. Trays may move, a salad may be missing, and a stack of plastic "
               "takeaway containers may sit on the glass over part of a tray.")
    else:
        where=("Angled overhead camera over a takeaway shop's HOT food display (bain-marie). The far-right strip is the cold "
               "display - ignore it. A stack of white chip boxes may sit on the glass over the left pans.")
    return (where+"\n\nDishes that should be on display:\n"+lines+"\n\n"+_FOODW_LEVELS+
            "\nAlso give \"pct\" (0-100, how full vs the reference / a freshly filled tray; null when covered/missing/unclear) and "
            "\"note\" = what fraction of the strip/pan still has food, max 8 words. Judge each dish independently - they empty at "
            "different rates. Reply ONLY with JSON: {\"dishes\":[{\"name\":\"<exact name from the list>\",\"level\":"
            "\"full|ok|low|empty|covered|missing|unclear\",\"pct\":<0-100 or null>,\"note\":\"<max 8 words>\","
            "\"pieces\":<chicken dishes only: pieces you can see, else null>}]}")
def _foodw_grab(which):
    c=_foodw_cfg(); cam=_cam_by_id(c.get("salad_cam" if which=="salad" else "hot_cam"))
    if not cam: return None,"camera not found"
    if which=="hot":
        # the hot-bar pans need the main stream to tell dishes apart; fall back to the normal grab
        url=_cam_rtsp_url(cam)
        if url:
            jpeg,err=_rtsp_frame(re.sub(r"subtype=\d+","subtype=0",url))
            if jpeg: return jpeg,None
    return _snap_from(cam,timeout=25)
def _foodw_ask(which,jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key: return None,"no Gemini key"
    box=(_foodw_cfg().get(which+"_crop") or _FOODW_CROP.get(which))
    img=_downscale_jpeg(_crop_box(jpeg,box) if box else jpeg,1600)
    ref=_foodw_ref(which)
    _gem_count_call()
    model=(_foodw_cfg().get("model") or cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":6000,"responseMimeType":"application/json"}
    if not model.startswith(("gemini-1","gemini-2.0")): gencfg["thinkingConfig"]={"thinkingBudget":int(_foodw_cfg().get("think",1024))}
    b64=lambda j:{"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(j).decode()}}
    if ref:
        # comparing against a photo of the same display freshly filled is far easier than judging fullness cold
        parts=[{"text":"IMAGE 1 = REFERENCE: this same display FRESHLY FILLED — every dish in it counts as 100%."},
               b64(_downscale_jpeg(_crop_box(ref,box) if box else ref,1600)),
               {"text":"IMAGE 2 = NOW (the photo to judge). Trays may be in slightly different spots than in IMAGE 1. For each "
                       "dish, compare how much food is left in IMAGE 2 with the same dish in IMAGE 1, and give pct relative to "
                       "IMAGE 1."},
               b64(img),{"text":_foodw_prompt(which)}]
    else:
        parts=[{"text":_foodw_prompt(which)},b64(img)]
    body={"contents":[{"parts":parts}],"generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=40,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt="".join(p.get("text","") for p in parts if isinstance(p,dict)).strip()
        txt=re.sub(r"^```(?:json)?|```$","",txt).strip()
        names={n for n,_ in _foodw_menu(which)}; out={}
        c=_foodw_cfg(); low=float(c.get("low_pct",55)); emp=float(c.get("empty_pct",15))
        for d in (json.loads(txt).get("dishes") or []):
            n=str(d.get("name","")).strip(); lv=str(d.get("level") or d.get("state") or "").strip().lower(); pct=d.get("pct")
            if n not in names: continue
            try: pct=max(0,min(100,int(round(float(pct)))))
            except Exception: pct=None
            if lv in ("covered","missing","unclear"): pct=None
            elif lv not in ("full","ok","low","empty"):
                if pct is None: continue
                lv="empty" if pct<=emp else ("low" if pct<=low else "full")   # model skipped the word: fall back to pct
            # chicken: the model counts pieces well but won't call a pan "low" while it's still spread out, so the count
            # decides (full pan = ~4 butterflied / ~8 fried, 15 Oct bench). pct capped so hysteresis lets it through.
            try: pcs=int(d.get("pieces")) if d.get("pieces") is not None else None
            except Exception: pcs=None
            plow=dict(_FOODW_PIECE_LOW,**(c.get("piece_low") or {})).get(n)
            if pcs is not None and plow is not None and lv in ("full","ok","low"):
                if pcs==0: lv="empty"; pct=0
                elif pcs<=int(plow): lv="low"; pct=min(pct if pct is not None else 25,25)
            out[n]={"level":lv,"pct":pct,"note":str(d.get("note",""))[:80]}
            if pcs is not None: out[n]["pieces"]=pcs
        return (out or None),("" if out else "no usable reply: "+txt[:120])
    except Exception as e:
        return None,"error: "+str(e)[:120]
def _foodw_ref_path(which): return os.path.join(FOODW_DIR,"ref_%s.jpg"%which)
def _foodw_ref(which):
    try:
        with open(_foodw_ref_path(which),"rb") as f: return f.read()
    except Exception: return None
def _foodw_save_photo(which,jpeg):
    fn="fw_%s_%s.jpg"%(which,datetime.now().strftime("%Y%m%d_%H%M%S"))
    try:
        with open(os.path.join(FOODW_DIR,fn),"wb") as f: f.write(_downscale_jpeg(jpeg,1280))
        return fn
    except Exception: return ""
_FOODW_RANK={"empty":0,"low":1,"ok":2,"full":3}
def _foodw_check(which,force=False):
    """One read of one display. A dish's level only changes after two reads in a row agree (hands, glare,
    a customer leaning over). Returns the display's state dict."""
    st=FOODW["displays"].setdefault(which,{"at":0.0,"err":"","dishes":{},"photo_at":0.0})
    jpeg,err=_foodw_grab(which)
    if not jpeg:
        st["err"]=err or "no frame"; st["at"]=time.time(); return st
    reads,err=_foodw_ask(which,jpeg)
    st["at"]=time.time(); st["err"]=err or ""
    if not reads: return st
    changes=[]
    for name,_ in _foodw_menu(which):
        r=reads.get(name);
        if not r: continue
        d=st["dishes"].setdefault(name,{"level":None,"pend":None,"since":0.0,"note":""})
        d["note"]=r["note"]; d["seen"]=r["level"]; d["pct"]=r.get("pct")
        # hysteresis (15 Oct review: half-full salads flipped ok<->low ~24x in 2 h): only go LOW once pct is clearly
        # down, and only leave LOW on a real refill — the 2-read debounce alone doesn't stop a dish sitting on the line
        c=_foodw_cfg(); p=r.get("pct")
        if p is not None and not force:
            if d["level"] in ("full","ok") and r["level"]=="low" and p>int(c.get("low_enter",30)): r=dict(r,level="ok")
            elif d["level"]=="low" and r["level"] in ("full","ok") and p<int(c.get("low_exit",50)): r=dict(r,level="low")
        # Ratchet (19 Oct: 314 changes in 48 h, e.g. Broccoli low>empty>low>empty in 16 min). Trays only run DOWN
        # by themselves; going back UP means staff refilled it, so it needs much stronger proof than going down.
        cur=d["level"]; new=r["level"]
        if new==cur: d["pend"]=None; d["pend_n"]=0; continue
        if new=="unclear" and not force: continue                  # can't see it -> keep what we last knew
        R=_FOODW_RANK; up=(cur in R and new in R and R[new]>R[cur])
        key="up" if up else new
        if d.get("pend")==key: d["pend_n"]=d.get("pend_n",0)+1
        else: d["pend"]=key; d["pend_n"]=1; d["pend_min"]=new
        if up and R[new]<R.get(d.get("pend_min"),9): d["pend_min"]=new
        if up: need=2 if R[new]-R[cur]>=2 else int(_foodw_cfg().get("up_reads",4))   # big jump = obvious refill
        elif new=="missing": need=3                                                     # pulled at close / swapped
        else: need=2
        if force or cur is None or d["pend_n"]>=need:
            to=(d.get("pend_min") or new) if up else new           # a refill commits the LOWEST level seen in the streak
            changes.append({"dish":name,"from":cur,"to":to,"note":r["note"]})
            d["level"]=to; d["pend"]=None; d["pend_n"]=0; d["since"]=time.time()
    photo=""
    if changes or (time.time()-st.get("photo_at",0))>_FOODW_PHOTO_EVERY:
        photo=_foodw_save_photo(which,jpeg); st["photo_at"]=time.time()
    if changes or photo:
        ent={"ts":int(time.time()*1000),"at":datetime.now().strftime("%a %d %b %H:%M:%S"),"display":which,
             "changes":changes,"levels":{n:v.get("level") for n,v in st["dishes"].items()},
             "pcts":{n:v.get("pct") for n,v in st["dishes"].items()},"img":photo}
        with data_lock:
            log=list(db.get("foodwatch_log") or []); log.append(ent)
            drop=log[:-_FOODW_KEEP]; db["foodwatch_log"]=log[-_FOODW_KEEP:]; save_data(db)
        for old in drop:
            try:
                if old.get("img"): os.remove(os.path.join(FOODW_DIR,old["img"]))
            except Exception: pass
    return st
FOODW_DS_DIR=os.path.join(BASE_DIR,"foodwatch_dataset")   # training photos: <day>/<display>_<HHMMSS>.jpg
FOODW_REC={"day":"","saved_today":0,"last_at":0.0,"last_err":""}
def _foodw_rec_open(c):
    try:
        now=datetime.now().strftime("%H:%M")
        return str(c.get("rec_start","06:00"))<=now<str(c.get("rec_end","21:30"))
    except Exception: return True
def _foodw_rec_prune(c):
    keep=max(1,int(c.get("rec_keep_days",7) or 7))
    try:
        days=sorted(d for d in os.listdir(FOODW_DS_DIR) if re.match(r"^\d{4}-\d{2}-\d{2}$",d))
        import shutil
        for d in days[:-keep]: shutil.rmtree(os.path.join(FOODW_DS_DIR,d),ignore_errors=True)
    except Exception: pass
def _foodw_record_once(c):
    """Save one full frame of each display for training — no AI, no log entry. Big enough to judge trays
    later (2048 px wide), small enough for days of history (~0.7 MB per display per minute, ~1.4 GB a day)."""
    day=datetime.now().strftime("%Y-%m-%d"); hms=datetime.now().strftime("%H%M%S")
    d=os.path.join(FOODW_DS_DIR,day); os.makedirs(d,exist_ok=True)
    if FOODW_REC["day"]!=day: FOODW_REC["day"]=day; FOODW_REC["saved_today"]=0; _foodw_rec_prune(c)
    errs=[]
    for which in ("salad","hot"):
        jpeg,err=_foodw_grab(which)
        if not jpeg: errs.append("%s: %s"%(which,err)); continue
        try:
            from PIL import Image; import io
            im=Image.open(io.BytesIO(jpeg)); im.load()
            if im.mode!="RGB": im=im.convert("RGB")
            if im.width>2048: im=im.resize((2048,int(im.height*2048/im.width)))
            im.save(os.path.join(d,"%s_%s.jpg"%(which,hms)),"JPEG",quality=85)
            FOODW_REC["saved_today"]+=1
        except Exception as e: errs.append("%s: %s"%(which,str(e)[:80]))
    FOODW_REC["last_at"]=time.time(); FOODW_REC["last_err"]="; ".join(errs)
def foodwatch_rec_loop():
    time.sleep(20)
    while True:
        c=_foodw_cfg(); iv=max(30,int(c.get("rec_interval",60) or 60)); t0=time.time()
        try:
            if c.get("record") and _foodw_rec_open(c): _foodw_record_once(c)
        except Exception as e:
            FOODW_REC["last_err"]=str(e)[:160]; print("foodwatch_rec_loop:",str(e)[:120])
        time.sleep(max(5,iv-(time.time()-t0)))
def foodwatch_loop():
    time.sleep(30)
    while True:
        c=_foodw_cfg(); iv=max(30,int(c.get("interval",60) or 60)); t0=time.time()
        try:
            if c.get("enabled") and _foodw_open_now(c) and (_rotcam_cfg().get("gemini_key") or "").strip():
                for which in ("salad","hot"):
                    _foodw_check(which)
                day=datetime.now().date().isoformat()
                if FOODW["day"]!=day: FOODW["day"]=day; FOODW["checks_today"]=0
                FOODW["checks_today"]+=1; FOODW["last_at"]=time.time(); FOODW["last_err"]=""
        except Exception as e:
            FOODW["last_err"]=str(e)[:160]; print("foodwatch_loop:",str(e)[:120])
        time.sleep(max(5,iv-(time.time()-t0)))
def _foodw_status():
    c=_foodw_cfg(); disp={}
    for which in ("salad","hot"):
        st=FOODW["displays"].get(which) or {}
        disp[which]={"at":st.get("at",0),"err":st.get("err",""),
                     "dishes":[{"name":n,"level":(st.get("dishes",{}).get(n) or {}).get("level"),
                                "seen":(st.get("dishes",{}).get(n) or {}).get("seen"),
                                "since":(st.get("dishes",{}).get(n) or {}).get("since",0),
                                "pct":(st.get("dishes",{}).get(n) or {}).get("pct"),
                                "note":(st.get("dishes",{}).get(n) or {}).get("note","")} for n,_ in _foodw_menu(which)]}
    return {"ok":True,"enabled":bool(c.get("enabled")),"open":_foodw_open_now(c),"interval":c.get("interval"),
            "start":c.get("start"),"end":c.get("end"),"tuesday":datetime.now().weekday()==1,
            "has_ref":{w:os.path.exists(_foodw_ref_path(w)) for w in ("salad","hot")},
            "record":{"on":bool(c.get("record")),"open":_foodw_rec_open(c),"start":c.get("rec_start","06:00"),
                      "end":c.get("rec_end","21:30"),"saved_today":FOODW_REC["saved_today"],"last_at":FOODW_REC["last_at"],
                      "last_err":FOODW_REC["last_err"]},
            "checks_today":FOODW.get("checks_today",0),"last_at":FOODW.get("last_at",0),"last_err":FOODW.get("last_err",""),
            "displays":disp}

@app.route("/api/foodwatch_status")
def api_foodwatch_status():
    return jsonify(_foodw_status())
@app.route("/api/foodwatch_config",methods=["GET","POST"])
def api_foodwatch_config():
    if request.method=="GET": return jsonify({"ok":True,"config":_foodw_cfg()})
    d=request.get_json(silent=True) or {}
    with data_lock:
        cur=dict(db.get("foodwatch") or {})
        if "enabled" in d: cur["enabled"]=bool(d["enabled"])
        if "interval" in d:
            try: cur["interval"]=max(30,min(900,int(d["interval"])))
            except Exception: pass
        for k in ("start","end"):
            if re.match(r"^\d{2}:\d{2}$",str(d.get(k,""))): cur[k]=d[k]
        if isinstance(d.get("piece_low"),dict):
            try: cur["piece_low"]={str(k):max(0,min(20,int(v))) for k,v in d["piece_low"].items()}
            except Exception: pass
        for k in ("low_pct","empty_pct","low_enter","low_exit"):
            if k in d:
                try: cur[k]=max(0,min(100,int(d[k])))
                except Exception: pass
        if "record" in d: cur["record"]=bool(d["record"])
        for k in ("rec_start","rec_end"):
            if re.match(r"^\d{2}:\d{2}$",str(d.get(k,""))): cur[k]=d[k]
        for k,lo,hi in (("rec_interval",30,900),("rec_keep_days",1,60)):
            if k in d:
                try: cur[k]=max(lo,min(hi,int(d[k])))
                except Exception: pass
        if "up_reads" in d:
            try: cur["up_reads"]=max(2,min(10,int(d["up_reads"])))
            except Exception: pass
        if "think" in d:
            try: cur["think"]=max(0,min(8192,int(d["think"])))
            except Exception: pass
        for k in ("salad_crop","hot_crop"):
            if isinstance(d.get(k),dict) or d.get(k) is None and k in d: cur[k]=d[k]
        for k in ("salad_cam","hot_cam","model"):
            if isinstance(d.get(k),str) and d[k].strip(): cur[k]=d[k].strip()
        if isinstance(d.get("salads"),list): cur["salads"]=d["salads"]
        if isinstance(d.get("hot"),dict): cur["hot"]=d["hot"]
        db["foodwatch"]=cur; save_data(db)
    return jsonify({"ok":True,"config":_foodw_cfg()})
@app.route("/api/foodwatch_test",methods=["POST"])
def api_foodwatch_test():
    """Run one read of one or both displays right now (ignores hours/enabled) and return what it saw + the photo."""
    d=request.get_json(silent=True) or {}; out={}
    for which in ([d["display"]] if d.get("display") in ("salad","hot") else ["salad","hot"]):
        frame=""; jpeg=None; err=""
        if d.get("file") and re.match(r"^fwt_(salad|hot)_\d{8}_\d{6}\.jpg$",str(d["file"])):
            try:
                with open(os.path.join(FOODW_DIR,d["file"]),"rb") as f: jpeg=f.read(); frame=d["file"]
            except Exception as e: err=str(e)
        elif d.get("img"):
            try: jpeg=base64.b64decode(str(d["img"]).split(",",1)[-1])
            except Exception: jpeg=None
        else:
            jpeg,err=_foodw_grab(which)
            if jpeg:   # keep the full frame so this exact moment can be re-judged after a prompt change
                frame="fwt_%s_%s.jpg"%(which,datetime.now().strftime("%Y%m%d_%H%M%S"))
                try:
                    with open(os.path.join(FOODW_DIR,frame),"wb") as f: f.write(jpeg)
                except Exception: frame=""
        if not jpeg: out[which]={"ok":False,"error":err or "no frame"}; continue
        reads,err=_foodw_ask(which,jpeg)
        out[which]={"ok":bool(reads),"error":err,"reads":reads or {},"file":frame,
                    "img":"data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,1280)).decode()}
    return jsonify({"ok":True,"tuesday":datetime.now().weekday()==1,"results":out})
@app.route("/api/foodwatch_ref",methods=["GET","POST","DELETE"])
def api_foodwatch_ref():
    """The 'freshly filled' reference photo per display. POST {display, img:<data-url or base64 jpeg>} sets it;
    POST {display, capture:true} uses the live frame right now; DELETE ?display= removes it; GET ?display= shows it."""
    d=request.get_json(silent=True) or {}
    which=(d.get("display") or request.args.get("display") or "").strip()
    if which not in ("salad","hot"): return jsonify({"ok":False,"error":"display must be salad or hot"})
    p=_foodw_ref_path(which)
    if request.method=="GET":
        if not os.path.exists(p): return Response("no reference",status=404)
        with open(p,"rb") as f: return Response(f.read(),mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
    if request.method=="DELETE":
        try: os.remove(p)
        except Exception: pass
        return jsonify({"ok":True,"removed":which})
    if d.get("capture"):
        jpeg,err=_foodw_grab(which)
        if not jpeg: return jsonify({"ok":False,"error":err})
    else:
        try: jpeg=base64.b64decode(str(d.get("img","")).split(",",1)[-1])
        except Exception: jpeg=b""
        if jpeg[:2]!=b"\xff\xd8": return jsonify({"ok":False,"error":"img must be a JPEG"})
    with open(p,"wb") as f: f.write(jpeg)
    return jsonify({"ok":True,"display":which,"bytes":len(jpeg)})
@app.route("/api/foodwatch_dataset")
def api_foodwatch_dataset():
    """Training photos: no args -> days with counts; ?day=YYYY-MM-DD -> file names; ?day=&file= -> the photo."""
    day=request.args.get("day",""); fn=request.args.get("file","")
    if not day:
        out=[]
        try:
            for d in sorted(os.listdir(FOODW_DS_DIR)):
                if re.match(r"^\d{4}-\d{2}-\d{2}$",d): out.append({"day":d,"count":len(os.listdir(os.path.join(FOODW_DS_DIR,d)))})
        except Exception: pass
        return jsonify({"ok":True,"days":out})
    if not re.match(r"^\d{4}-\d{2}-\d{2}$",day): return jsonify({"ok":False,"error":"bad day"})
    p=os.path.join(FOODW_DS_DIR,day)
    if not fn:
        try: files=sorted(os.listdir(p))
        except Exception: files=[]
        return jsonify({"ok":True,"day":day,"files":files})
    if not re.match(r"^(salad|hot)_\d{6}\.jpg$",fn): return Response("bad name",status=400)
    try:
        with open(os.path.join(p,fn),"rb") as f: return Response(f.read(),mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
    except Exception: return Response("not found",status=404)
@app.route("/api/foodwatch_log")
def api_foodwatch_log():
    try: since=int(request.args.get("since") or 0)
    except Exception: since=0
    log=[e for e in (db.get("foodwatch_log") or []) if e.get("ts",0)>since]
    if request.args.get("changes")=="1": log=[e for e in log if e.get("changes")]
    return jsonify({"ok":True,"count":len(log),"entries":log[-300:]})
@app.route("/api/foodwatch_photo/<fn>")
def api_foodwatch_photo(fn):
    if not re.match(r"^fw_(salad|hot)_\d{8}_\d{6}\.jpg$",fn): return Response("bad name",status=400)
    p=os.path.join(FOODW_DIR,fn)
    if not os.path.exists(p): return Response("not found",status=404)
    with open(p,"rb") as f: return Response(f.read(),mimetype="image/jpeg",headers={"Cache-Control":"no-store"})

@app.route("/api/display_status")
def api_display_status():
    cfg=_display_cfg(); rows=[]
    for t in _display_trays():
        st=DISPLAYW.get(t["id"]) or {}
        rows.append({"id":t["id"],"name":t.get("name") or t["id"],"cam":t.get("cam"),
                     "level":st.get("level"),"raw":st.get("raw",""),"err":st.get("err",""),
                     "at":st.get("at",0)})
    low=_display_low_trays()
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled")),"alarm":bool(cfg.get("alarm")),
                    "open":_display_open_now(cfg),"interval":int(cfg.get("interval",90) or 90),
                    "trays":rows,"low":low,"any_low":bool(low),
                    "any_empty":any(h["level"]=="empty" for h in low)})

@app.route("/api/display_config",methods=["POST"])
def api_display_config():
    d=request.get_json(silent=True) or {}
    cur=dict(_display_cfg())
    for k in ("enabled","alarm"):
        if k in d: cur[k]=bool(d[k])
    for k in ("interval","start_hour","end_hour"):
        if k in d:
            try: cur[k]=int(d[k])
            except Exception: pass
    if "prompt" in d: cur["prompt"]=str(d["prompt"] or "")
    if "trays" in d and isinstance(d["trays"],list):
        clean=[]
        for t in d["trays"]:
            if not isinstance(t,dict): continue
            tid=str(t.get("id") or "").strip() or ("t"+_secrets.token_hex(3))
            cam=str(t.get("cam") or "").strip()
            if not cam: continue
            row={"id":tid,"cam":cam,"name":str(t.get("name") or "").strip() or "Tray"}
            cr=t.get("crop") or {}
            if isinstance(cr,dict) and all(k in cr for k in ("x","y","w","h")):
                try: row["crop"]={k:round(float(cr[k]),4) for k in ("x","y","w","h")}
                except Exception: pass
            clean.append(row)
        cur["trays"]=clean
        live={r["id"] for r in clean}
        for k in list(DISPLAYW.keys()):
            if k not in live: DISPLAYW.pop(k,None)   # forget state for removed trays
    with data_lock:
        db["display_watch"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})

@app.route("/api/display_test",methods=["POST"])
def api_display_test():
    if not (_rotcam_cfg().get("gemini_key") or "").strip():
        return jsonify({"ok":False,"error":"No Gemini key configured (Rotisserie camera settings)"})
    try:
        rows=_display_check_once(force=True,save_preview=True)
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)[:160]})
    return jsonify({"ok":True,"trays":rows})

@app.route("/api/display_snap")
def api_display_snap():
    """A single full-frame snapshot (base64) from one store camera — powers the crop-drawing UI."""
    cid=(request.args.get("cam") or "").strip()
    cam=_cam_by_id(cid)
    if not cam: return jsonify({"ok":False,"error":"camera not found"})
    jpeg,err=_snap_from(cam,timeout=25)   # 6MP cameras are slow to render — worth the wait here
    if err or not jpeg:
        hint=" — the camera answered but took too long to send a picture. It is a 6MP camera; try again, or set a url_override using its low-res stream." if "timed out" in str(err) else ""
        return jsonify({"ok":False,"error":(err or "no frame")+hint})
    try: jpeg=_downscale_jpeg(jpeg,960)
    except Exception: pass
    return jsonify({"ok":True,"img":"data:image/jpeg;base64,"+base64.b64encode(jpeg).decode()})

@app.route("/api/display_log",methods=["GET","DELETE"])
def api_display_log():
    if request.method=="DELETE":
        with data_lock:
            for e in (db.get("display_log") or []):
                try:
                    if e.get("img"): os.remove(os.path.join(DISPLAY_DIR,e["img"]))
                except Exception: pass
            db["display_log"]=[]; save_data(db)
        return jsonify({"ok":True})
    log=list(db.get("display_log") or [])[::-1]   # newest first
    return jsonify({"ok":True,"count":len(log),"entries":log[:120]})

@app.route("/api/display_photo/<fn>")
def api_display_photo(fn):
    if not re.match(r'^dw_[A-Za-z0-9_]+\.jpg$',fn or ""): return ("bad name",404)
    p=os.path.join(DISPLAY_DIR,fn)
    if not os.path.exists(p): return ("not found",404)
    return send_file(p,mimetype="image/jpeg")

# -- OUTSIDE-TABLES "abandoned food" WATCH (12 Sep 2026) ------------------------------------------
# Watches the OUTSIDE FRONT camera (default cam 25d8d92d / channel 5) and, when a food tray/plate/cup
# or takeaway rubbish is left behind on a table with NOBODY seated there, raises an alert + pops the
# camera view on the dash. Same shape as the display-food watch: periodic Gemini look, two-read
# debounce so a customer mid-meal or a passing blur never fires it. The dash decides sound/popup via
# the Alarm Center "tables" key (so it behaves exactly like the probe alarms). See [[dash-status]].
TABLESW={"state":"clear","pend":None,"pendn":0,"clearn":0,"at":0.0,"err":"","note":"","since":0.0,"raw":"","img_at":0}
TABLES_DIR=os.path.join(BASE_DIR,"tables_watch")
_TABLES_LOG_DIR=os.path.join(TABLES_DIR,"log")
try: os.makedirs(_TABLES_LOG_DIR,exist_ok=True)
except Exception: pass
def _tbl_clear_track(W,jpeg,log_add):
    # "Table cleared" log (Marcel 31 Oct): after a LEFT was logged, 2 CLEAR reads in a row = the table was
    # cleared → log it with the photo and how many minutes the rubbish sat there. Runs on its own counters,
    # so it works even when the alert box was tapped away or never auto-clears. Waits over 4h are dropped.
    since=W.get("clr_from") or 0
    if not since: return
    if time.time()-since>4*3600: W["clr_from"]=0; return
    W["clr_n"]=W.get("clr_n",0)+1
    if W["clr_n"]<2: return
    mins=max(1,int(round((time.time()-since)/60.0)))
    W["clr_from"]=0; W["clr_n"]=0
    try: log_add(_downscale_jpeg(jpeg,960),"Cleared after %d min"%mins,kind="cleared",wait_min=mins)
    except Exception: pass
def _tables_log_add(frame_bytes,reason,**extra):
    # keep a small rolling record of every real detection (frame + reason + time) so Marcel can review
    # accuracy after the fact. Capped at 15; old frame files pruned to what's still in the list.
    ts=int(time.time()*1000)
    try:
        with open(os.path.join(_TABLES_LOG_DIR,"%d.jpg"%ts),"wb") as f: f.write(frame_bytes)
    except Exception: pass
    log=list(db.get("tables_log",[]) or [])
    log.insert(0,dict({"ts":ts,"desc":reason or "Food left on an outside table",
                  "at":datetime.now().strftime("%a %d %b %I:%M %p")},**extra))
    log=log[:40]   # left + cleared entries
    with data_lock: db["tables_log"]=log; save_data(db)
    try:
        keep={str(e.get("ts")) for e in log}
        for fn in os.listdir(_TABLES_LOG_DIR):
            if fn.endswith(".jpg") and fn[:-4] not in keep:
                try: os.remove(os.path.join(_TABLES_LOG_DIR,fn))
                except Exception: pass
    except Exception: pass
_TABLES_PROMPT=("This is the OUTDOOR dining area of a takeaway shop. There are a few SEPARATE tables. "
  "Judge EACH table on its own. Decide LEFT if ANY ONE table has ANYTHING left on it that a customer would "
  "leave behind - abandoned food, a food tray, plates, cups, bottles, cans, NAPKINS or serviettes, tissues, "
  "food wrappers or packaging, cutlery, straws, or any takeaway rubbish or mess - while NOBODY is seated at "
  "that same table, even if other tables are occupied or empty. Even a single napkin, cup or wrapper left on "
  "an unattended table counts as LEFT (the table needs clearing). Decide CLEAR only if EVERY table is either "
  "(a) genuinely empty and clean with nothing on it, or (b) has people currently seated at it. A table with "
  "people eating is CLEAR even if it is covered in food. Ignore the ground, bins, staff and passers-by. "
  "Answer on ONE line: the word LEFT or CLEAR, then ' - ' and a short plain-English reason of at most 8 "
  "words. Examples: 'LEFT - napkins and cup left on an empty table', 'CLEAR - people seated and eating', "
  "'CLEAR - all tables empty and clean'.")
def _tables_cfg():
    c=dict(db.get("tables_watch",{}) or {})
    c.setdefault("enabled",False); c.setdefault("cam","25d8d92d")
    c.setdefault("interval",90); c.setdefault("confirm",2); c.setdefault("clear_confirm",1)
    c.setdefault("start_hour",10); c.setdefault("end_hour",22)
    c.setdefault("popup_secs",0)   # 0 = keep the box up until the table is cleared; >0 = auto-dismiss after N seconds
    return c
def _tables_open_now(cfg):
    try:
        h=datetime.now().hour
        return int(cfg.get("start_hour",10))<=h<int(cfg.get("end_hour",22))
    except Exception: return True
def _tables_ask(jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None,"no key/frame",""
    img=_downscale_jpeg(jpeg,720)
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":40}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    prompt=(_tables_cfg().get("prompt") or _TABLES_PROMPT)
    body={"contents":[{"parts":[{"text":prompt},
          {"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(img).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt=" ".join("".join(pp.get("text","") for pp in parts if isinstance(pp,dict)).split()).strip()
        up=txt.upper()
        # pull a plain-English reason out of "LEFT - reason" / "CLEAR: reason" / etc.
        reason=""
        for sep in (" - "," -","- ",": ",":","—","-"):
            if sep in txt:
                reason=txt.split(sep,1)[1].strip(); break
        if not reason:
            reason=re.sub(r'^(LEFT|CLEAR)\b[\s:,.-]*','',txt,flags=re.I).strip()
        reason=reason.strip().strip('.').strip()
        if "LEFT" in up: return "left",txt,(reason or "food left on a table")
        if "CLEAR" in up: return "clear",txt,(reason or "tables clear or in use")
        return None,(txt or "empty reply"),""
    except Exception as e:
        return None,("error: "+str(e)[:100]),""
def _tables_check_once(force=False,save_preview=False):
    cfg=_tables_cfg(); cam=_cam_by_id(cfg.get("cam"))
    row={"state":TABLESW.get("state"),"raw":"","err":"","desc":""}
    if not cam:
        TABLESW["err"]="camera not found"; row["err"]=TABLESW["err"]; return row
    jpeg,err=_snap_from(cam,timeout=25)
    if err or not jpeg:
        TABLESW["err"]=err or "no frame"; row["err"]=TABLESW["err"]; return row
    verdict,raw,reason=_tables_ask(jpeg)
    TABLESW["at"]=time.time(); TABLESW["raw"]=raw; TABLESW["err"]=""; TABLESW["desc"]=reason
    row["raw"]=raw; row["desc"]=reason
    if verdict is None:
        row["err"]="unreadable"; row["state"]=TABLESW.get("state")
        if save_preview:
            try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
            except Exception: pass
        return row
    cur=TABLESW.get("state") or "clear"
    if verdict=="left":
        TABLESW["clearn"]=0; TABLESW["clr_n"]=0
        if cur!="left":
            TABLESW["pendn"]=TABLESW.get("pendn",0)+1
            if TABLESW["pendn"]>=int(cfg.get("confirm",2)):
                TABLESW["state"]="left"; TABLESW["since"]=time.time(); TABLESW["pendn"]=0
                TABLESW["note"]=reason or "Food or a tray left on an outside table"
                try:
                    frame=_downscale_jpeg(jpeg,960)
                    with open(os.path.join(TABLES_DIR,"tables_last.jpg"),"wb") as f: f.write(frame)
                    TABLESW["img_at"]=int(time.time()*1000)
                    _tables_log_add(frame,TABLESW["note"])
                    TABLESW["clr_from"]=time.time(); TABLESW["clr_n"]=0   # start timing how long until it's cleared
                except Exception: pass
                if cfg.get("push") and (cfg.get("ntfy_topic") or "").strip():   # owner 21 Oct: also ping his phone
                    try: fr=_downscale_jpeg(jpeg,720)
                    except Exception: fr=None
                    threading.Thread(target=_ntfy_push,args=(cfg["ntfy_topic"],"Check outside tables",
                                     TABLESW["note"],fr),daemon=True).start()
    else:
        TABLESW["pendn"]=0
        _tbl_clear_track(TABLESW,jpeg,_tables_log_add)
        if cur=="left":
            TABLESW["clearn"]=TABLESW.get("clearn",0)+1
            if TABLESW["clearn"]>=int(cfg.get("clear_confirm",1)):
                TABLESW["state"]="clear"; TABLESW["clearn"]=0; TABLESW["note"]=""
    row["state"]=TABLESW.get("state")
    if save_preview:
        try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
        except Exception: pass
    return row
def _ntfy_push(topic,title,msg,jpeg=None):
    """Phone push via ntfy.sh (owner's ntfy app). With a frame, the photo rides along as the attachment."""
    try:
        hdr={"Title":title,"Tags":"warning","Priority":"high"}
        if jpeg: hdr.update({"Filename":"tables.jpg","Message":msg}); body=jpeg
        else: body=msg.encode()
        hdr={k:v.encode("ascii","ignore").decode() for k,v in hdr.items()}
        req=urllib.request.Request("https://ntfy.sh/"+urllib.parse.quote(topic.strip()),data=body,headers=hdr,method="PUT")
        with urllib.request.urlopen(req,timeout=15,context=SSL_CTX) as r: r.read()
    except Exception as e:
        print("ntfy push:",str(e)[:120])
def _tables_payload():
    cfg=_tables_cfg()
    return {"on":bool(cfg.get("enabled")),"alert":TABLESW.get("state")=="left",
            "note":TABLESW.get("note",""),"desc":TABLESW.get("note",""),"at":int(TABLESW.get("img_at",0) or 0),
            "cam":cfg.get("cam",""),"popup_secs":int(cfg.get("popup_secs",0) or 0),
            "img":"/api/tables_frame.jpg?ts=%d"%int(TABLESW.get("img_at",0) or 0)}
def tables_loop():
    while True:
        cfg=_tables_cfg(); iv=max(10,int(cfg.get("interval",90) or 90))   # owner 24 Sep: wants 10s checks
        try:
            if not (cfg.get("enabled") and (_rotcam_cfg().get("gemini_key") or "").strip() and _tables_open_now(cfg)):
                time.sleep(iv); continue
            _tables_check_once()
        except Exception as e:
            print("tables_loop:",str(e)[:120])
        time.sleep(iv)
@app.route("/api/tables_frame.jpg")
def api_tables_frame():
    pth=os.path.join(TABLES_DIR,"tables_last.jpg")
    if not os.path.exists(pth): return ("no frame",404)
    return send_file(pth,mimetype="image/jpeg")
@app.route("/api/tables_status")
def api_tables_status():
    cfg=_tables_cfg()
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled")),"cam":cfg.get("cam"),
                    "open":_tables_open_now(cfg),"interval":int(cfg.get("interval",90) or 90),
                    "popup_secs":int(cfg.get("popup_secs",0) or 0),"confirm":int(cfg.get("confirm",2) or 2),
                    "start_hour":int(cfg.get("start_hour",10) or 10),"end_hour":int(cfg.get("end_hour",22) or 22),
                    "state":TABLESW.get("state"),"alert":TABLESW.get("state")=="left",
                    "note":TABLESW.get("note",""),"desc":TABLESW.get("desc",""),
                    "raw":TABLESW.get("raw",""),"err":TABLESW.get("err","")})
@app.route("/api/tables_config",methods=["POST"])
def api_tables_config():
    d=request.get_json(silent=True) or {}; cur=dict(_tables_cfg())
    if "enabled" in d: cur["enabled"]=bool(d["enabled"])
    if "cam" in d: cur["cam"]=str(d["cam"] or "").strip() or cur.get("cam")
    for k2 in ("interval","confirm","clear_confirm","start_hour","end_hour","popup_secs"):
        if k2 in d:
            try: cur[k2]=int(d[k2])
            except Exception: pass
    if "prompt" in d: cur["prompt"]=str(d["prompt"] or "")
    if "push" in d: cur["push"]=bool(d["push"])
    if "ntfy_topic" in d: cur["ntfy_topic"]=str(d["ntfy_topic"] or "").strip()
    with data_lock: db["tables_watch"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})
@app.route("/api/tables_test",methods=["POST"])
def api_tables_test():
    if not (_rotcam_cfg().get("gemini_key") or "").strip():
        return jsonify({"ok":False,"error":"No Gemini key configured (Rotisserie camera settings)"})
    try: row=_tables_check_once(force=True,save_preview=True)
    except Exception as e: return jsonify({"ok":False,"error":str(e)[:160]})
    return jsonify({"ok":True,"row":row})
@app.route("/api/tables_ack",methods=["POST"])
def api_tables_ack():
    TABLESW["state"]="clear"; TABLESW["pendn"]=0; TABLESW["clearn"]=0; TABLESW["note"]=""
    return jsonify({"ok":True})
@app.route("/api/tables_log")
def api_tables_log():
    return jsonify({"ok":True,"log":list(db.get("tables_log",[]) or [])})
@app.route("/api/tables_log_frame.jpg")
def api_tables_log_frame():
    ts=re.sub(r'[^0-9]','',request.args.get("ts",""))
    pth=os.path.join(_TABLES_LOG_DIR,"%s.jpg"%ts) if ts else ""
    if not pth or not os.path.exists(pth): return ("no frame",404)
    return send_file(pth,mimetype="image/jpeg")
@app.route("/api/tables_log_clear",methods=["POST"])
def api_tables_log_clear():
    with data_lock: db["tables_log"]=[]; save_data(db)
    try:
        for fn in os.listdir(_TABLES_LOG_DIR):
            if fn.endswith(".jpg"):
                try: os.remove(os.path.join(_TABLES_LOG_DIR,fn))
                except Exception: pass
    except Exception: pass
    return jsonify({"ok":True})


# -- UNOX OVEN STEP ALERT (16 Sep 2026) -----------------------------------------------------------
# The CHEFTOP combi oven runs a multi-step program (e.g. "B TEST", 6 steps, a different tray goes in at
# each step). Its own beep is too quiet, so the dash does it: the server polls UNOX Data Driven Cooking's
# live feed for the oven (state, program, currentStep/totSteps, stepDuration = seconds LEFT in the step,
# set-point/temp), predicts the step end from the countdown (oven timestamp + seconds left, fired
# LEAD s early so it lines up with the oven) and raises an "ovenstep" alarm + kiosk banner naming the
# tray to load. The alarm stops when the DOOR OPENS: real time via kitchen camera 4 + Gemini (every
# ~2 s while the alarm is up), with the cloud's own door signals as the fallback (spReached 1->0, step
# timer paused, chamber temp drop) which lag 20-30 s. POST /api/oven_door lets a physical sensor drive it.
# Credentials (Marcel's ddc.unox.com login) live in db["oven_watch"] — stripped from /api/data.
# Facts learned live 16 Sep: first sample of a program is currentStep 0 / stepDuration -1 (ignore);
# startTime is garbage (oven clock wrong) — never use it; cloud sample cadence 5-30 s.
_OVEN_API="https://apiv2.datadrivencooking.com"
_OVEN_LOGIN="https://account.unox.com/api/login"
_OVEN_KIND={1:"WASHING",2:"SET",3:"PROGRAM",4:"MIND.Maps",5:"MULTI.Time",6:"MISE EN PLACE",7:"CHEFUNOX MULTI.Time",8:"CHEFUNOX AUTO.Cook",11:"READY.Cook"}
OVEN={"state":"OFF","name":"","kind":"","step":None,"tot":None,"left":None,"temp":None,"sp":None,"clima":None,"fan":None,
      "sp_reached":None,"oven_ts":0.0,"at":0.0,"err":"","polls":0,"token":None,"sid":None,"did":None,
      "cook_key":None,"pred_end":0.0,"pred_step":None,"predicted":set(),"end_fired":False,
      "alert":False,"alert_kind":"","alert_step":None,"alert_msg":"","alert_label":"","alert_since":0.0,
      "door":{"step":None,"max_temp":None,"sp":None,"ts":0.0,"left":None,"seen":False},
      "door_open":False,"door_at":0.0,"door_src":"","cam_at":0.0,"cam_raw":"","cam_err":"","cam_calls":0}
_OVEN_LOCK=threading.Lock()
_OVEN_DOOR_PROMPT=("This is a fixed kitchen camera looking down at a takeaway shop kitchen. The UNOX combi oven is the "
  "stainless-steel oven with a small blue touch-screen on its right-hand side, standing at the back-left of the "
  "picture next to the flat-top grill. Its front is a glass door that swings open sideways. Is that oven's door "
  "OPEN right now (door swung away from the oven body, the inside cavity or trays visible, or a person reaching "
  "into it) or CLOSED (door flush against the oven)? Ignore every other appliance, fridge door and person. "
  "Answer on ONE line: the word OPEN or CLOSED, then ' - ' and a reason of at most 8 words.")
def _oven_cfg():
    c=dict(db.get("oven_watch",{}) or {})
    c.setdefault("enabled",False); c.setdefault("email",""); c.setdefault("password",""); c.setdefault("device_id","94651")
    c.setdefault("poll",5); c.setdefault("lead",2.0); c.setdefault("alert_on_end",True)
    c.setdefault("door_auto",True); c.setdefault("door_temp_drop",5.0); c.setdefault("door_pause",5.0)
    c.setdefault("cam","06a25f13"); c.setdefault("cam_enabled",True); c.setdefault("cam_interval",2)
    c.setdefault("max_alarm_secs",240)     # safety: never let the siren run longer than this per step
    c.setdefault("steps_text","")          # "B TEST: Chicken, Potatoes, Pumpkin, Mac & cheese, Corn, Bread"
    c.setdefault("screens","mac")          # comma-separated screen names that show the pill/banner + sound; "" = every screen
    c.setdefault("only_listed",True)       # only programs named in steps_text get the pill/alarms (staff's other cooks stay silent)
    return c
def _oven_program_wanted(name,cfg=None):
    cfg=cfg or _oven_cfg()
    if not cfg.get("only_listed",True): return True
    return (name or "").strip().upper() in _oven_steps_map(cfg)
def _oven_screens(cfg=None):
    return [x.strip() for x in str((cfg or _oven_cfg()).get("screens") or "").split(",") if x.strip()]
def _oven_steps_map(cfg=None):
    """Parse steps_text -> {PROGRAM NAME (upper): [label per step]}. One program per line: NAME: a, b, c"""
    out={}
    for line in str((cfg or _oven_cfg()).get("steps_text") or "").splitlines():
        if ":" not in line: continue
        name,rest=line.split(":",1)
        labels=[x.strip() for x in rest.split(",")]
        if name.strip(): out[name.strip().upper()]=[x for x in labels]
    return out
def _oven_step_label(name,step,tot):
    labels=_oven_steps_map().get((name or "").strip().upper()) or []
    try:
        if step and 1<=int(step)<=len(labels) and labels[int(step)-1]: return labels[int(step)-1]
    except Exception: pass
    return "Load the next tray"
def _oven_log(event,detail=""):
    row={"t":datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S"),"event":event,"detail":str(detail)[:160],
         "program":OVEN.get("name"),"step":OVEN.get("step"),"tot":OVEN.get("tot"),"left":OVEN.get("left"),
         "temp":OVEN.get("temp"),"sp":OVEN.get("sp"),"door":bool(OVEN.get("door_open"))}
    try:
        with data_lock:
            log=list(db.get("oven_log",[]) or []); log.append(row); db["oven_log"]=log[-300:]; save_data(db)
    except Exception as e: print("oven_log:",str(e)[:80])
    print("oven: %s %s"%(event,detail))
# --- DDC cloud client (read-only) ---
def _oven_login(cfg):
    import uuid as _uuid
    body=json.dumps({"email":cfg.get("email",""),"password":cfg.get("password","")}).encode()
    req=urllib.request.Request(_OVEN_LOGIN,data=body,method="POST",
        headers={"Content-Type":"application/json","Accept":"application/json","User-Agent":"brunos-dashboard"})
    with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: j=json.loads(r.read().decode())
    tok=j.get("token") or (j.get("data") or {}).get("token")
    if not tok: raise RuntimeError("login reply had no token")
    OVEN["token"]=tok
    OVEN["sid"]=str(_uuid.uuid4())                       # x-us: per-login session id (must stay constant)
    if not OVEN.get("did"): OVEN["did"]=str(_uuid.uuid4())   # x-ud: per-"browser" id
def _oven_get(cfg,path,params):
    for attempt in (1,2):
        if not OVEN.get("token"): _oven_login(cfg)
        url=_OVEN_API+path+"?"+urllib.parse.urlencode(params)
        req=urllib.request.Request(url,headers={"Authorization":"Bearer "+OVEN["token"],"x-us":OVEN["sid"],"x-ud":OVEN["did"],
                                                "Accept":"application/json, text/plain, */*","User-Agent":"brunos-dashboard"})
        try:
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (401,403) and attempt==1: OVEN["token"]=None; continue
            raise
    raise RuntimeError("unreachable")
def _oven_parse(raw):
    if isinstance(raw,list): raw=raw[0] if raw else {}
    raw=raw or {}
    states=raw.get("states") or []
    st=next((s for s in states if s.get("slaveId") in (2,38,140)),states[0] if states else {})
    def ts(s):
        if not s or str(s).startswith("1970-"): return 0.0
        try: return datetime.fromisoformat(str(s).replace("Z","+00:00")).timestamp()
        except Exception: return 0.0
    sd=st.get("stepDuration")
    return {"state":(st.get("state") or "UNKNOWN").upper(),"name":st.get("name") or "",
            "kind":_OVEN_KIND.get(st.get("kindOfCooking"),str(st.get("kindOfCooking") or "")),
            "step":st.get("currentStep"),"tot":st.get("totSteps"),
            "left":(sd/1000.0) if isinstance(sd,(int,float)) and sd>0 else None,
            "temp":st.get("ovenTemp"),"sp":st.get("ovenSPTemp"),"clima":st.get("userClima"),"fan":st.get("ovenFan"),
            "sp_reached":st.get("spReached"),"oven_ts":ts(raw.get("timeStamp")),"end":ts(st.get("estimatedEnd"))}
# --- alarm / door state machine ---
def _oven_alert_start(kind,step,msg,label):
    if kind!="test" and not _oven_program_wanted(OVEN.get("name")):
        _oven_log("skipped","%s (program not in the trays list)"%msg); return
    OVEN.update(alert=True,alert_kind=kind,alert_step=step,alert_msg=msg,alert_label=label,alert_since=time.time(),
                door_open=False,door_at=0.0,door_src="",cam_raw="",cam_err="")
    _oven_log("alert",msg)
def _oven_alert_stop(src,detail=""):
    if not OVEN.get("alert"): return
    OVEN["alert"]=False
    _oven_log("silenced:"+src,detail or OVEN.get("alert_msg",""))
def _oven_door_opened(src,detail=""):
    OVEN.update(door_open=True,door_at=time.time(),door_src=src)
    _oven_log("door_open:"+src,detail)
    if _oven_cfg().get("door_auto",True): _oven_alert_stop("door",src+" "+detail)
def _oven_new_program(live):
    OVEN.update(cook_key=(live["name"],live["oven_ts"]) if live["state"]=="COOKING" else None,
                pred_end=0.0,pred_step=None,predicted=set(),end_fired=False)
    OVEN["door"]={"step":None,"max_temp":None,"sp":None,"ts":0.0,"left":None,"seen":False}
def _oven_check_prediction():
    """Fire the step alarm LEAD s before the countdown says the step ends (independent of cloud lag)."""
    cfg=_oven_cfg()
    if OVEN.get("state")!="COOKING" or not OVEN.get("pred_end") or OVEN.get("pred_step") is None: return
    if time.time()<OVEN["pred_end"]-float(cfg.get("lead",2) or 0): return
    tot=int(OVEN.get("tot") or 0); ps=int(OVEN["pred_step"]); nxt=ps+1; name=OVEN.get("name") or "Oven"
    if tot and ps>=tot:
        if not OVEN.get("end_fired"):
            OVEN["end_fired"]=True
            if cfg.get("alert_on_end",True): _oven_alert_start("end",ps,"%s FINISHED — take everything out"%name,"Program finished")
    elif nxt not in OVEN["predicted"]:
        OVEN["predicted"].add(nxt)
        lab=_oven_step_label(name,nxt,tot)
        _oven_alert_start("step",nxt,"%s: STEP %d of %s — %s"%(name,nxt,tot or "?",lab),lab)
def _oven_apply(live):
    """One new cloud sample -> program start/end, step change (confirms or fires), door fallback rules."""
    cfg=_oven_cfg(); prev=dict(OVEN); now=time.time()
    OVEN.update({k:live[k] for k in ("state","name","kind","step","tot","left","temp","sp","clima","fan","sp_reached","oven_ts")})
    OVEN["at"]=now; OVEN["err"]=""
    cooking=live["state"]=="COOKING"
    key=(live["name"],) if cooking else None     # a program is identified by its name while it runs
    prev_key=(prev.get("name"),) if prev.get("state")=="COOKING" else None
    if key!=prev_key:
        if prev_key is not None:
            ran_out=bool(prev.get("tot")) and prev.get("step") is not None and int(prev["step"])>=int(prev["tot"]) and (prev.get("left") or 0)<=15
            if prev.get("end_fired"):
                _oven_log("program_end",prev.get("name"))
            elif ran_out:
                _oven_log("program_end",prev.get("name"))
                if cfg.get("alert_on_end",True):
                    _oven_alert_start("end",prev.get("step"),"%s FINISHED — take everything out"%prev.get("name"),"Program finished")
            else:   # stopped by hand mid-program (or lost): no "finished" alarm, and drop any banner that is up
                _oven_log("program_stopped","%s at step %s/%s"%(prev.get("name"),prev.get("step"),prev.get("tot")))
                _oven_alert_stop("program_stopped")
        _oven_new_program(live)
        if key is not None: _oven_log("program_start","%s (%s) step %s/%s"%(live["name"],live["kind"],live["step"],live["tot"]))
    if not cooking:
        if OVEN.get("alert") and OVEN.get("alert_kind")=="step": _oven_alert_stop("program_stopped")
        return
    step=live["step"]
    if step is None: return
    new_sample=live["oven_ts"] and live["oven_ts"]!=prev.get("oven_ts")
    # --- step change seen by the cloud: confirm the predicted alarm, or fire it if the prediction missed
    if prev.get("state")=="COOKING" and prev.get("step") is not None and prev["step"]!=step and step>=2:
        if step in OVEN["predicted"]:
            lag=(now-OVEN["pred_end"]) if OVEN.get("pred_end") else None
            _oven_log("step_confirmed","step %s -> %s%s"%(prev["step"],step,(" (%+.0fs vs prediction)"%lag) if lag is not None else ""))
        else:
            OVEN["predicted"].add(step); lab=_oven_step_label(live["name"],step,live["tot"])
            _oven_log("step","step %s -> %s (cloud, no prediction)"%(prev["step"],step))
            _oven_alert_start("step",step,"%s: STEP %d of %s — %s"%(live["name"],step,live["tot"] or "?",lab),lab)
    # --- door fallback rules (cloud): only meaningful on a NEW sample within the same step
    d=OVEN["door"]
    if new_sample:
        if d.get("step")!=step:
            OVEN["door"]={"step":step,"max_temp":live["temp"],"sp":live["sp"],"ts":live["oven_ts"],"left":live["left"],"seen":False}
        else:
            why=[]
            if live["sp_reached"]==0 and prev.get("sp_reached")==1: why.append("spReached 1->0")
            # a LOWER set-point step drops the chamber temp on its own: only count a drop while the set-point is unchanged
            if (d.get("max_temp") is not None and live["temp"] is not None and d.get("sp")==live["sp"] and prev.get("sp_reached")==1
                    and d["max_temp"]-live["temp"]>=float(cfg.get("door_temp_drop",5) or 5)):
                why.append("temp %s->%s"%(d["max_temp"],live["temp"]))
            if d.get("ts") and d.get("left") is not None and live["left"] is not None:
                wall=live["oven_ts"]-d["ts"]; cnt=d["left"]-live["left"]
                if wall-cnt>=float(cfg.get("door_pause",5) or 5): why.append("timer paused %.0fs"%(wall-cnt))
            if why and not d.get("seen"):
                d["seen"]=True
                if OVEN.get("alert"): _oven_door_opened("cloud",", ".join(why))
                else: _oven_log("door_open:cloud(no alarm)",", ".join(why))
            if live["temp"] is not None and (d.get("max_temp") is None or live["temp"]>d["max_temp"]): d["max_temp"]=live["temp"]
            d["ts"],d["left"]=live["oven_ts"],live["left"]
    # --- countdown prediction from this sample (oven timestamp + seconds left); step 0 = just started, no countdown
    if step>=1 and live["left"] and live["oven_ts"]:
        OVEN["pred_end"]=live["oven_ts"]+live["left"]; OVEN["pred_step"]=step
    elif step<1:
        OVEN["pred_end"]=0.0; OVEN["pred_step"]=None
    _oven_check_prediction()
def _oven_cam_ask(jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None,"no key/frame",""
    img=_downscale_jpeg(jpeg,720); _gem_count_call(); OVEN["cam_calls"]=OVEN.get("cam_calls",0)+1
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":40}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    prompt=(_oven_cfg().get("prompt") or _OVEN_DOOR_PROMPT)
    body={"contents":[{"parts":[{"text":prompt},{"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(img).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt=" ".join("".join(pp.get("text","") for pp in parts if isinstance(pp,dict)).split()).strip()
        up=txt.upper(); reason=""
        for sep in (" - "," -","- ",": ",":","—","-"):
            if sep in txt: reason=txt.split(sep,1)[1].strip(); break
        if not reason: reason=re.sub(r'^(OPEN|CLOSED)\b[\s:,.-]*','',txt,flags=re.I).strip()
        if "OPEN" in up and "CLOSED" not in up.split(" - ")[0]: return "open",txt,reason
        if "CLOSED" in up: return "closed",txt,reason
        return None,(txt or "empty reply"),""
    except Exception as e:
        return None,("error: "+str(e)[:100]),""
def _oven_cam_check(save_preview=False):
    """One camera look at the oven door. Returns a row for the Test button / log."""
    cfg=_oven_cfg(); cam=_cam_by_id(cfg.get("cam"))
    row={"verdict":None,"raw":"","err":"","desc":""}
    if not cam: OVEN["cam_err"]="camera not found"; row["err"]=OVEN["cam_err"]; return row
    jpeg,err=_snap_from(cam,timeout=20)
    if err or not jpeg: OVEN["cam_err"]=err or "no frame"; row["err"]=OVEN["cam_err"]; return row
    verdict,raw,reason=_oven_cam_ask(jpeg)
    OVEN["cam_at"]=time.time(); OVEN["cam_raw"]=raw; OVEN["cam_err"]="" if verdict else "unreadable"
    row.update(verdict=verdict,raw=raw,desc=reason)
    if save_preview:
        try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
        except Exception: pass
    return row
def _oven_payload():
    cfg=_oven_cfg(); now=time.time()
    nxt=None
    if OVEN.get("state")=="COOKING" and OVEN.get("pred_end"): nxt=max(0,int(OVEN["pred_end"]-now))
    wanted=_oven_program_wanted(OVEN.get("name"),cfg) or bool(OVEN.get("alert"))
    return {"on":bool(cfg.get("enabled")) and (wanted or OVEN.get("state")!="COOKING"),"state":OVEN.get("state"),"name":OVEN.get("name"),"step":OVEN.get("step"),
            "tot":OVEN.get("tot"),"next_in":nxt,"temp":OVEN.get("temp"),"sp":OVEN.get("sp"),
            "alert":bool(OVEN.get("alert")),"kind":OVEN.get("alert_kind"),"msg":OVEN.get("alert_msg"),
            "label":OVEN.get("alert_label"),"alert_step":OVEN.get("alert_step"),"since":OVEN.get("alert_since",0.0),
            "door_open":bool(OVEN.get("door_open")),"door_src":OVEN.get("door_src",""),
            "cam":cfg.get("cam",""),"cam_on":bool(cfg.get("cam_enabled",True)),"screens":_oven_screens(cfg),
            "err":OVEN.get("err","") or OVEN.get("cam_err","")}
def oven_loop():
    last_poll=0.0; last_cam=0.0; backoff=0.0
    while True:
        try:
            cfg=_oven_cfg(); now=time.time()
            if not (cfg.get("enabled") and cfg.get("email") and cfg.get("password") and cfg.get("device_id")):
                if OVEN.get("state")!="OFF": OVEN.update(state="OFF",alert=False)
                time.sleep(3); continue
            poll=max(3,int(cfg.get("poll",5) or 5))
            if now-last_poll>=poll+backoff:
                last_poll=now
                try:
                    raw=_oven_get(cfg,"/v1/devices/realtime",{"id":str(cfg.get("device_id"))})
                    OVEN["polls"]=OVEN.get("polls",0)+1
                    with _OVEN_LOCK: _oven_apply(_oven_parse(raw))
                    backoff=0.0
                except Exception as e:
                    OVEN["err"]=str(e)[:140]; backoff=min(60.0,(backoff or 5.0)*2)
                    print("oven_loop:",OVEN["err"])
            else:
                with _OVEN_LOCK: _oven_check_prediction()
            # while the alarm is up: watch the door on the kitchen camera (real time), plus a hard time cap
            if OVEN.get("alert"):
                if now-OVEN.get("alert_since",0)>int(cfg.get("max_alarm_secs",240) or 240):
                    _oven_alert_stop("timeout","no door seen within %ss"%cfg.get("max_alarm_secs",240))
                elif cfg.get("cam_enabled",True) and (_rotcam_cfg().get("gemini_key") or "").strip() and now-last_cam>=max(1,int(cfg.get("cam_interval",2) or 2)):
                    last_cam=now
                    row=_oven_cam_check()
                    if row.get("verdict")=="open": _oven_door_opened("camera",row.get("desc") or "")
        except Exception as e:
            print("oven_loop outer:",str(e)[:120])
        time.sleep(1)
@app.route("/api/oven_status")
def api_oven_status():
    cfg=_oven_cfg()
    safe={k:v for k,v in cfg.items() if k!="password"}; safe["has_password"]=bool(cfg.get("password"))
    return jsonify({"ok":True,"config":safe,"live":_oven_payload(),
                    "detail":{k:OVEN.get(k) for k in ("kind","left","clima","fan","sp_reached","err","polls","cam_raw","cam_err","cam_calls","alert_kind","door_src")},
                    "oven_ts":OVEN.get("oven_ts"),"at":OVEN.get("at"),"cam_at":OVEN.get("cam_at"),
                    "steps":_oven_steps_map(cfg),"log":(db.get("oven_log") or [])[-40:]})
@app.route("/api/oven_config",methods=["POST"])
def api_oven_config():
    d=request.get_json(silent=True) or {}; cur=dict(_oven_cfg())
    for k in ("enabled","alert_on_end","door_auto","cam_enabled","only_listed"):
        if k in d: cur[k]=bool(d[k])
    for k in ("email","device_id","cam","steps_text","prompt","screens"):
        if k in d: cur[k]=str(d[k] or "").strip() if k!="steps_text" else str(d[k] or "")
    if d.get("password"): cur["password"]=str(d["password"])      # blank = keep the saved one
    for k in ("poll","cam_interval","max_alarm_secs"):
        if k in d:
            try: cur[k]=int(d[k])
            except Exception: pass
    for k in ("lead","door_temp_drop","door_pause"):
        if k in d:
            try: cur[k]=float(d[k])
            except Exception: pass
    with data_lock: db["oven_watch"]=cur; save_data(db)
    OVEN["token"]=None    # creds may have changed → fresh login on the next poll
    safe={k:v for k,v in cur.items() if k!="password"}; safe["has_password"]=bool(cur.get("password"))
    return jsonify({"ok":True,"config":safe})
@app.route("/api/oven_test",methods=["POST"])
def api_oven_test():
    """Try the cloud login + one live read, and one camera look at the door. Nothing is written to UNOX."""
    d=request.get_json(silent=True) or {}; cfg=_oven_cfg(); out={"ok":True}
    try:
        raw=_oven_get(cfg,"/v1/devices/realtime",{"id":str(cfg.get("device_id"))})
        live=_oven_parse(raw); out["cloud"]={"ok":True,**{k:live[k] for k in ("state","name","kind","step","tot","left","temp","sp","sp_reached")}}
    except Exception as e:
        out["cloud"]={"ok":False,"error":str(e)[:160]}
    if d.get("camera",True):
        if not (_rotcam_cfg().get("gemini_key") or "").strip(): out["camera"]={"ok":False,"error":"No Gemini key configured (Rotisserie camera settings)"}
        else:
            try: row=_oven_cam_check(save_preview=True); out["camera"]={"ok":not row.get("err"),**row}
            except Exception as e: out["camera"]={"ok":False,"error":str(e)[:160]}
    return jsonify(out)
@app.route("/api/oven_ack",methods=["POST"])
def api_oven_ack():
    _oven_alert_stop("tap")
    return jsonify({"ok":True})
@app.route("/api/oven_door",methods=["POST"])
def api_oven_door():
    """External door signal (a contact sensor, another camera, a button): {open:true|false}."""
    d=request.get_json(silent=True) or {}
    if d.get("open"): _oven_door_opened("sensor",str(d.get("src") or ""))
    else: OVEN["door_open"]=False
    return jsonify({"ok":True,"alert":bool(OVEN.get("alert"))})
@app.route("/api/oven_fire",methods=["POST"])
def api_oven_fire():
    """Test the kiosk alarm end-to-end without a cook: raises a fake step alert (door/camera clears it as usual)."""
    _oven_alert_start("test",0,"OVEN TEST — this is what a step alarm looks like","Test tray")
    return jsonify({"ok":True})
@app.route("/api/oven_log")
def api_oven_log():
    return jsonify({"ok":True,"log":list(db.get("oven_log") or [])[-300:]})
@app.route("/api/oven_log_clear",methods=["POST"])
def api_oven_log_clear():
    with data_lock: db["oven_log"]=[]; save_data(db)
    return jsonify({"ok":True})


# -- INSIDE-TABLES "abandoned food" WATCH (13 Sep 2026) -----------------------------------------
# Twin of the outside-tables watch, on an inside camera (db.intables_watch). Same shape: periodic
# Gemini look, two-read debounce, live snapshot box on the dash, "intables" Alarm Center key.
# ── DELIVERY PACK EVIDENCE (Uber Eats / DoorDash "item missing" claims) ─────────────────────────────
# Every time a delivery-platform order is bumped on the KDS (fulfillment → PREPARED) we grab TWO frames
# from the packing/counter camera: one at the bump and one `delay` seconds later (bag sealed / handed
# to the driver). Frames + the order's item lines are kept for `keep_days` so a "chips were missing"
# refund can be answered with a photo of that exact order being packed. NO AI runs on the live path;
# Gemini is only asked (a) at bump time when the optional "pack check" is on, or (b) on demand when a
# claim comes in (/api/packev_ask). Owner asked for this 21 Sep 2026 — see memory [[delivery-pack-evidence]].
PACKEV={"seen":{},"done":{},"alert":None,"err":"","last":None,"captures":0,"idx":None}
PACKEV_DIR=os.path.join(BASE_DIR,"pack_evidence")
_PACKEV_IDX=os.path.join(PACKEV_DIR,"index.json")
_PACKEV_LOCK=threading.Lock()
try: os.makedirs(PACKEV_DIR,exist_ok=True)
except Exception: pass
def _packev_cfg():
    c=dict(db.get("packev",{}) or {})
    c.setdefault("enabled",False); c.setdefault("cam","cdbb4279")   # Camera 2 "CASH REGISTER" = counter/packing view
    c.setdefault("burst",[0,5,10,20,30,45,60])      # seconds after the KDS bump: staff print the slip, bump, then staple + bag within ~a minute
    c.setdefault("pickup_burst",[0,10,20])          # seconds after Square marks the order collected: drink handed to the driver
    c.setdefault("keep_days",45)
    c.setdefault("crop","")                          # "left,top,right,bottom" in % of the frame — keeps the pack bench at full camera resolution instead of shrinking the whole wide-angle frame
    c.setdefault("sources",["uber","door"])                            # substring match on Square source.name (lowercased)
    c.setdefault("check_ai",False)                                      # optional bump-time pack check (costs 1 Gemini call/order)
    return c
def _packev_secs(v,default):
    # "0,5,10" / [0,5,10] → sorted unique ints 0..600 (max 12 frames)
    try:
        if isinstance(v,str): v=[x for x in re.split(r'[,\s]+',v) if x.strip()]
        out=set()
        for x in (v or []):
            try: out.add(max(0,min(600,int(float(x)))))
            except (TypeError,ValueError): pass          # skip a stray "abc", keep the rest
        out=sorted(out)
        return out[:12] if out else list(default)
    except Exception: return list(default)
def _packev_crop_box(v):
    # "0,55,60,100" → (0.0,0.55,0.60,1.0) or None
    try:
        p=[max(0.0,min(100.0,float(x))) for x in re.split(r'[,\s]+',str(v or "").strip()) if x.strip()]
        if len(p)!=4 or p[2]-p[0]<5 or p[3]-p[1]<5: return None
        return tuple(x/100.0 for x in p)
    except Exception: return None
def _packev_prep(jpeg,cfg=None,maxw=1280):
    """Crop to the configured bench box (if any) at native resolution, then cap width. Falls back to the full frame."""
    box=_packev_crop_box((cfg or _packev_cfg()).get("crop"))
    if box:
        try:
            from PIL import Image; import io
            im=Image.open(io.BytesIO(jpeg)); im.load()
            if im.mode!="RGB": im=im.convert("RGB")
            W,H=im.size; im=im.crop((int(box[0]*W),int(box[1]*H),int(box[2]*W),int(box[3]*H)))
            if im.width>maxw: im=im.resize((maxw,max(1,int(im.height*maxw/im.width))))
            out=io.BytesIO(); im.save(out,"JPEG",quality=80); return out.getvalue()
        except Exception: pass
    return _downscale_jpeg(jpeg,maxw)
def _packev_src_ok(src,cfg=None):
    s=(src or "").lower().replace(" ","")
    keys=[str(k).lower().replace(" ","") for k in ((cfg or _packev_cfg()).get("sources") or []) if str(k).strip()]
    return bool(s) and any(k in s for k in keys)
def _packev_idx():
    # in-memory index of captures, newest first; persisted to its own JSON file (NOT db — a 60-day
    # list of orders would bloat every db save). Loaded lazily on first use.
    if PACKEV["idx"] is None:
        try:
            with open(_PACKEV_IDX,"r",encoding="utf-8") as f: PACKEV["idx"]=list(json.load(f) or [])
        except Exception: PACKEV["idx"]=[]
    return PACKEV["idx"]
def _packev_idx_save():
    try:
        tmp=_PACKEV_IDX+".tmp"
        with open(tmp,"w",encoding="utf-8") as f: json.dump(PACKEV["idx"] or [],f)
        os.replace(tmp,_PACKEV_IDX)
    except Exception as e: PACKEV["err"]=("index save: "+str(e))[:120]
def _packev_frame_path(key,n):
    key=re.sub(r'[^A-Za-z0-9_-]','',str(key or ""))[:48]
    return os.path.join(PACKEV_DIR,"%s_%d.jpg"%(key,int(n))) if key else ""
def _packev_prune(cfg=None):
    cfg=cfg or _packev_cfg()
    try: keep=max(1,int(cfg.get("keep_days",45) or 45))
    except Exception: keep=45
    cutoff=(time.time()-keep*86400)*1000
    with _PACKEV_LOCK:
        idx=_packev_idx()
        live=[e for e in idx if (e.get("bump") or 0)>=cutoff]
        if len(live)!=len(idx): PACKEV["idx"]=live; _packev_idx_save()
        keys={str(e.get("key")) for e in live}
    try:
        for fn in os.listdir(PACKEV_DIR):
            if fn.endswith(".jpg") and fn.rsplit("_",1)[0] not in keys:
                try: os.remove(os.path.join(PACKEV_DIR,fn))
                except Exception: pass
    except Exception: pass
def _packev_items_text(items):
    out=[]
    for it in (items or []):
        if not isinstance(it,dict): continue
        s="%sx %s"%(it.get("q",1),it.get("n",""))
        if it.get("mods"): s+=" ("+", ".join(str(m) for m in it["mods"])+")"
        out.append(s)
    return "; ".join(out) or "(no item list)"
def _packev_gemini(parts_text,jpegs,max_tokens=60):
    """One Gemini call with N frames. Returns the trimmed reply text or 'error: …'. Never raises."""
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key: return "error: no Gemini key (Rotisserie camera settings)"
    if not jpegs: return "error: no frames"
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":int(max_tokens)}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    parts=[{"text":parts_text}]
    for j in jpegs:
        parts.append({"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(_downscale_jpeg(j,900)).decode()}})
    body={"contents":[{"parts":parts}],"generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        pp=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        return " ".join("".join(p.get("text","") for p in pp if isinstance(p,dict)).split()).strip() or "empty reply"
    except Exception as e:
        return "error: "+str(e)[:100]
def _packev_split(txt,words):
    # "OK - reason" / "CHECK: reason" → (WORD, reason); WORD in `words` or None
    up=(txt or "").upper(); word=next((w for w in words if up.startswith(w)),None) or next((w for w in words if w in up),None)
    reason=re.sub(r'^\s*(%s)\b[\s:,.-]*'%"|".join(words),'',txt or "",flags=re.I).strip().strip('.').strip()
    return word,reason
_PACKEV_CHECK_PROMPT=("This is the service counter / packing bench of a takeaway chicken shop, photographed just after a "
  "delivery order was marked ready. The order should contain: %s. Look at the takeaway bag(s), boxes and "
  "containers on the counter. Answer on ONE line: 'OK - reason' if a packed order matching that list is "
  "visible; 'CHECK - reason' if a listed item clearly seems to be missing from what is packed; "
  "'UNSURE - reason' if no packed order is visible or the bag is closed so you cannot tell. Reason = at most 10 words.")
def _packev_capture(b,phase="bump"):
    """phase 'bump': frames at cfg.burst seconds after the KDS bump (n = 0..); phase 'pickup': frames at
    cfg.pickup_burst seconds after the courier collects (n = 100..). Frames are numbered by their offset
    index so the list/ask code can tell the two series apart. Runs in its own thread."""
    cfg=_packev_cfg(); cam=_cam_by_id(cfg.get("cam"))
    if not cam: PACKEV["err"]="camera not found"; return
    oid=str(b.get("id") or ""); key=re.sub(r'[^A-Za-z0-9_-]','',oid)[:48]
    if not key: return
    secs=_packev_secs(cfg.get("pickup_burst"),[0,10,20]) if phase=="pickup" else _packev_secs(cfg.get("burst"),[0,5,10,20,30,45,60])
    base=100 if phase=="pickup" else 0
    t0=time.time(); frames=[]; raw={}; offs={}
    for i,dl in enumerate(secs):
        n=base+i; w=t0+dl-time.time()
        if w>0: time.sleep(w)
        jpeg,err=_snap_from(cam,timeout=20)
        if jpeg:
            try:
                jpeg=_packev_prep(jpeg,cfg)
                with open(_packev_frame_path(key,n),"wb") as f: f.write(jpeg)
                frames.append(n); raw[n]=jpeg; offs[str(n)]=dl
            except Exception as e: PACKEV["err"]=("save: "+str(e))[:120]
        else: PACKEV["err"]=(err or "no frame")[:120]
    with _PACKEV_LOCK:
        idx=_packev_idx(); entry=next((e for e in idx if e.get("oid")==oid),None)
        if entry is None:
            entry={"oid":oid,"key":key,"name":b.get("name") or "","src":b.get("src") or "","items":b.get("items") or [],
                   "total":b.get("total") or 0,"bump":int(t0*1000),"at":datetime.fromtimestamp(t0).strftime("%a %d %b %I:%M %p"),
                   "frames":[],"offs":{},"ai":None,"tag":(BAGTAG.get("pending") or {}).pop(oid,None)}
            idx.insert(0,entry)
        if phase=="pickup": entry["picked"]=int(t0*1000); entry["picked_at"]=datetime.fromtimestamp(t0).strftime("%I:%M %p")
        entry["frames"]=sorted(set((entry.get("frames") or [])+frames)); entry.setdefault("offs",{}).update(offs)
        _packev_idx_save()
    PACKEV["captures"]=PACKEV.get("captures",0)+1; PACKEV["last"]={"oid":oid,"name":entry["name"],"src":entry["src"],"at":entry["at"],"frames":len(entry["frames"]),"phase":phase}
    if frames: PACKEV["err"]=""
    # optional bump-time pack check — one Gemini call on the LAST bump frame (bag stapled/sealed)
    if phase=="bump" and cfg.get("check_ai") and frames and (_rotcam_cfg().get("gemini_key") or "").strip():
        txt=_packev_gemini(_PACKEV_CHECK_PROMPT%_packev_items_text(entry["items"]),[raw[frames[-1]]],max_tokens=48)
        if txt.startswith("error:"): PACKEV["err"]=txt[:120]; return
        word,reason=_packev_split(txt,("OK","CHECK","UNSURE"))
        ai={"kind":"packcheck","verdict":word or "?","reason":reason or txt,"raw":txt,"at":int(time.time()*1000)}
        with _PACKEV_LOCK:
            for e in _packev_idx():
                if e.get("oid")==oid: e["ai"]=ai; break
            _packev_idx_save()
        if word=="CHECK":
            PACKEV["alert"]={"oid":oid,"name":entry["name"],"src":entry["src"],"desc":reason or "an item may be missing",
                             "at":int(time.time()*1000),"key":key,"n":frames[-1]}
    if PACKEV.get("captures",0)%20==1: _packev_prune(cfg)
def _packev_tick(board):
    """Called from _orders_refresh every KDS poll (~3 s). Fires a capture when a delivery order goes
    from not-bumped to bumped. Orders first seen already-bumped (server restart, watch just turned on)
    are ignored so nothing bursts."""
    cfg=_packev_cfg()
    if not cfg.get("enabled"): PACKEV["seen"].clear(); return
    seen=PACKEV["seen"]; done=PACKEV["done"]; now=time.time(); live=set()
    for b in (board or []):
        oid=b.get("id")
        if not oid: continue
        live.add(oid)
        if not _packev_src_ok(b.get("src"),cfg): continue
        prev=seen.get(oid); ful=bool(b.get("fulfilled")); pk=bool(b.get("picked")); seen[oid]=(ful,pk)
        pf,pp=(prev if isinstance(prev,tuple) else (None,None))
        if pf is False and ful and oid not in done:
            done[oid]=now
            threading.Thread(target=_packev_capture,args=(dict(b),"bump"),daemon=True).start()
            threading.Thread(target=_bagtag_for_order,args=(dict(b),),daemon=True).start()   # print the fold-over bag tag
            _packrec_note_bump(b)                        # mark where this order starts in the rolling recording
        if pp is False and pk and (oid+":p") not in done and (oid in done or pf is not None):
            done[oid+":p"]=now          # courier collected → drink hand-over frames
            threading.Thread(target=_packev_capture,args=(dict(b),"pickup"),daemon=True).start()
            _packrec_note_picked(b)     # and cut this order's clip out of the rolling recording
    for oid in [k for k in seen if k not in live]: seen.pop(oid,None)
    for oid in [k for k,t in done.items() if now-t>86400]: done.pop(oid,None)
    try: _packrec_sweep()               # orders that never register as collected still get their clip
    except Exception as e: print("packrec sweep:",str(e)[:90])
def _packev_payload():
    a=PACKEV.get("alert")
    return {"on":bool(_packev_cfg().get("enabled")),"alert":bool(a),"desc":(a or {}).get("desc",""),
            "name":(a or {}).get("name",""),"src":(a or {}).get("src",""),"at":(a or {}).get("at",0),
            "img":("/api/packev_frame.jpg?key=%s&n=%s&ts=%s"%(a["key"],a.get("n",1),a.get("at",0))) if a else ""}
@app.route("/api/packev_status")
def api_packev_status():
    cfg=_packev_cfg()
    with _PACKEV_LOCK: n=len(_packev_idx())
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled")),"cam":cfg.get("cam"),
                    "burst":_packev_secs(cfg.get("burst"),[0,5,10,20,30,45,60]),"pickup_burst":_packev_secs(cfg.get("pickup_burst"),[0,10,20]),
                    "keep_days":int(cfg.get("keep_days",45) or 45),"sources":list(cfg.get("sources") or []),
                    "check_ai":bool(cfg.get("check_ai")),"crop":cfg.get("crop",""),"stored":n,"captures":PACKEV.get("captures",0),
                    "last":PACKEV.get("last"),"err":PACKEV.get("err",""),"alert":PACKEV.get("alert"),
                    "gemini":bool((_rotcam_cfg().get("gemini_key") or "").strip())})
@app.route("/api/packev_config",methods=["POST"])
def api_packev_config():
    d=request.get_json(silent=True) or {}; cur=dict(_packev_cfg())
    if "enabled" in d: cur["enabled"]=bool(d["enabled"])
    if "check_ai" in d: cur["check_ai"]=bool(d["check_ai"])
    if "cam" in d: cur["cam"]=str(d["cam"] or "").strip() or cur.get("cam")
    if "keep_days" in d:
        try: cur["keep_days"]=max(1,min(365,int(d["keep_days"])))
        except Exception: pass
    if "burst" in d: cur["burst"]=_packev_secs(d["burst"],[0,5,10,20,30,45,60])
    if "pickup_burst" in d: cur["pickup_burst"]=_packev_secs(d["pickup_burst"],[0,10,20])
    if "crop" in d: cur["crop"]=str(d["crop"] or "").strip() if _packev_crop_box(d.get("crop")) or not str(d["crop"] or "").strip() else cur.get("crop","")
    if isinstance(d.get("sources"),list): cur["sources"]=[str(s).strip().lower() for s in d["sources"] if str(s).strip()]
    with data_lock: db["packev"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})
@app.route("/api/packev_list")
def api_packev_list():
    try: days=max(1,min(365,int(request.args.get("days") or 7)))
    except Exception: days=7
    q=(request.args.get("q") or "").strip().lower(); cutoff=(time.time()-days*86400)*1000
    with _PACKEV_LOCK: idx=list(_packev_idx())
    out=[]
    for e in idx:
        if (e.get("bump") or 0)<cutoff: continue
        if q and q not in (str(e.get("name",""))+" "+str(e.get("src",""))+" "+_packev_items_text(e.get("items"))+" "+str(e.get("oid",""))).lower(): continue
        out.append(e)
        if len(out)>=300: break
    return jsonify({"ok":True,"list":out,"days":days})
@app.route("/api/packev_frame.jpg")
def api_packev_frame():
    pth=_packev_frame_path(request.args.get("key",""),re.sub(r'[^0-9]','',request.args.get("n","0")) or 0)
    if not pth or not os.path.exists(pth): return ("no frame",404)
    return send_file(pth,mimetype="image/jpeg")
@app.route("/api/packev_test",methods=["POST"])
def api_packev_test():
    # snap the packing camera NOW so the owner can confirm it's pointed at the bench; describes it if a key exists
    cfg=_packev_cfg(); cam=_cam_by_id(cfg.get("cam"))
    if not cam: return jsonify({"ok":False,"error":"Packing camera not found — pick one and save first"})
    jpeg,err=_snap_from(cam,timeout=25)
    if err or not jpeg: return jsonify({"ok":False,"error":err or "no frame"})
    d=request.get_json(silent=True) or {}
    if "crop" in d: cfg=dict(cfg,crop=str(d.get("crop") or ""))   # preview an unsaved crop box
    jpeg=_packev_prep(jpeg,cfg)
    desc=""
    if (_rotcam_cfg().get("gemini_key") or "").strip():
        desc=_packev_gemini("This is a takeaway shop counter camera. In at most 12 words, say what packed food, bags or boxes are visible on the counter (or 'nothing packed visible').",[jpeg],max_tokens=32)
    try: prev="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
    except Exception: prev=""
    return jsonify({"ok":True,"preview":prev,"desc":desc})
@app.route("/api/packev_ask",methods=["POST"])
def api_packev_ask():
    # on-demand claim check: "customer says the chips were missing" → both frames + item list → PACKED / NOT VISIBLE / UNSURE
    d=request.get_json(silent=True) or {}; oid=str(d.get("oid") or ""); claim=str(d.get("claim") or "").strip()[:200]
    with _PACKEV_LOCK: e=next((x for x in _packev_idx() if x.get("oid")==oid),None)
    if not e: return jsonify({"ok":False,"error":"order not in the evidence store"})
    jpegs=[]; labels=[]; offs=e.get("offs") or {}
    for n in (e.get("frames") or []):
        try:
            with open(_packev_frame_path(e.get("key"),n),"rb") as f: jpegs.append(f.read())
            labels.append(("pickup +%ss"%offs.get(str(n),"?")) if int(n)>=100 else ("bump +%ss"%offs.get(str(n),"?")))
        except Exception: pass
    if not jpegs: return jsonify({"ok":False,"error":"no frames saved for this order"})
    prompt=("These %d photos are the service counter / packing bench of a takeaway chicken shop, in order: %s. "
            "'bump' photos start when this delivery order was marked ready on the kitchen screen - staff print its slip, "
            "staple the slip to the bag and pack it within about a minute. 'pickup' photos (if any) are when the courier "
            "collected it; drinks are packed separately and handed to the driver then. The order was: %s. "
            "%sAnswer on ONE line: 'PACKED - reason' if the claimed item(s) are visibly in the bag/boxes or the full order "
            "is clearly packed; 'NOT VISIBLE - reason' if you cannot see them; 'UNSURE - reason' if the packing is not visible at all. "
            "Then a second line starting 'SEEN: ' listing what packed items, bags and drinks you can actually see and in which photo (max 30 words).")%(
            len(jpegs),", ".join(labels),_packev_items_text(e.get("items")),
            ("The customer claims this was MISSING: %s. "%claim) if claim else "")
    txt=_packev_gemini(prompt,jpegs,max_tokens=160)
    if txt.startswith("error:"): return jsonify({"ok":False,"error":txt[6:].strip()})   # don't record a failed call as a verdict
    first=txt.split("SEEN:",1)[0].strip(); seen=txt.split("SEEN:",1)[1].strip() if "SEEN:" in txt else ""
    word,reason=_packev_split(first,("PACKED","NOT VISIBLE","UNSURE"))
    ai={"kind":"claim","claim":claim,"verdict":word or "?","reason":reason or first,"seen":seen,"raw":txt,"at":int(time.time()*1000)}
    with _PACKEV_LOCK:
        e["ai"]=ai; _packev_idx_save()
    return jsonify({"ok":True,"ai":ai})
@app.route("/api/packev_ack",methods=["POST"])
def api_packev_ack():
    PACKEV["alert"]=None; return jsonify({"ok":True})
@app.route("/api/packev_prune",methods=["POST"])
def api_packev_prune():
    _packev_prune()
    with _PACKEV_LOCK: n=len(_packev_idx())
    return jsonify({"ok":True,"stored":n})
# ── DELIVERY BAG TAG (auto-printed on the KDS bump) ─────────────────────────────────────────────────
# Marcel, 24 Sep 2026: a stapled ticket faces whichever way the bag happens to be turned, so the ceiling
# camera often can't read it. This prints a FOLD-OVER tag on the pass printer the moment an Uber/DoorDash
# order is bumped: the top half is upside down, so once it's folded on the dashed line and stapled over
# the bag top, the same big number reads correctly from BOTH sides. The number is a simple daily counter
# (far more camera-readable than Uber's 5-character code); the dash keeps the number↔order mapping, so a
# refund claim can be matched back to the exact bag. See [[delivery-pack-evidence]].
BAGTAG={"last":None,"err":"","printed":0}
def _bagtag_cfg():
    c=dict(db.get("bagtag",{}) or {})
    c.setdefault("enabled",False)
    c.setdefault("ip","192.168.0.155")          # the PASS printer (raw ESC/POS on 9100)
    c.setdefault("port",9100)
    c.setdefault("sources",["uber","door"])
    c.setdefault("width",576)                   # 72mm printable on an 80mm roll @203dpi
    c.setdefault("digit",430)                   # px tall ≈ 54mm (owner 24 Sep: go bigger, paper is cheap)
    return c
def _bagtag_next_num():
    """1..999, restarting each day."""
    today=datetime.now().astimezone().date().isoformat()
    with data_lock:
        st=dict(db.get("bagtag_seq",{}) or {})
        if st.get("day")!=today: st={"day":today,"n":0}
        st["n"]=int(st.get("n",0))%99+1     # owner: two digits is plenty for one day, and reads further
        db["bagtag_seq"]=st; save_data(db)
        return st["n"]
_BAGTAG_FONTS=("C:/Windows/Fonts/ariblk.ttf","C:/Windows/Fonts/arialbd.ttf","C:/Windows/Fonts/impact.ttf",
               "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
               "/System/Library/Fonts/Supplemental/Arial Black.ttf","/System/Library/Fonts/Supplemental/Arial Bold.ttf")
def _bagtag_font(size):
    from PIL import ImageFont
    for p in _BAGTAG_FONTS:
        try: return ImageFont.truetype(p,size)
        except Exception: pass
    return None
def _bagtag_ink(s,f,size_hint):
    """Render text and crop to the actual ink, so nothing can overlap regardless of font metrics."""
    from PIL import Image,ImageDraw,ImageChops,ImageFont
    s=str(s)
    if f is None:   # no TrueType on this box: scale the default bitmap font up so it stays camera-readable
        base=Image.new("L",(max(8,len(s)*7)+8,16),255)
        ImageDraw.Draw(base).text((4,1),s,font=ImageFont.load_default(),fill=0)
        k=max(1,int(size_hint/14))
        base=base.resize((base.width*k,base.height*k),Image.NEAREST)
    else:
        base=Image.new("L",(max(600,size_hint*len(s)+200),int(size_hint*2.2)+80),255)
        ImageDraw.Draw(base).text((40,30),s,font=f,fill=0)
    bb=ImageChops.invert(base).getbbox()
    return base.crop(bb) if bb else base
def _bagtag_render(num,src,who,tm,items,cfg=None):
    """One tall 1-bit image: [face upside-down] [dashed fold line] [face upright].
    Every element is measured by its real ink box and stacked with fixed gaps, so the big number can
    never collide with the lines under it (it did on the first print, 24 Sep).
    Owner, 24 Sep: make the lower text bigger, BOX the item count, and show the PACKED time large --
    drivers sometimes wander and the shop gets blamed for cold food, so the customer must see when the
    food actually went into the bag."""
    from PIL import Image,ImageDraw
    cfg=cfg or _bagtag_cfg()
    W=int(cfg.get("width",576)); DS=int(cfg.get("digit",300))
    fbig=_bagtag_font(DS); fsrc=_bagtag_font(62); ftime=_bagtag_font(78); fitem=_bagtag_font(66); fsml=_bagtag_font(44)
    BOXPAD=22
    rows=[(_bagtag_ink(str(src).upper(),fsrc,62),34,None),
          (_bagtag_ink(num,fbig,DS),40,None),
          (_bagtag_ink("PACKED "+str(tm).strip(),ftime,78),26,None),
          (_bagtag_ink(str(items).upper(),fitem,66),24,"box")]
    who=str(who or "").strip()
    if who: rows.append((_bagtag_ink(who,fsml,44),0,None))
    rows=[(im,g,st) for im,g,st in rows if im.width>1]
    PAD=30
    def rowh(im,st): return im.height+(BOXPAD*2 if st=="box" else 0)
    h=PAD+sum(rowh(im,st)+g for im,g,st in rows)+PAD
    face=Image.new("L",(W,h),255); fd=ImageDraw.Draw(face); y=PAD
    for im,g,st in rows:
        lim=W-((BOXPAD*2+24) if st=="box" else 16)   # a boxed row must leave room for its own outline
        if im.width>lim: im=im.resize((lim,max(1,int(im.height*lim/im.width))),Image.LANCZOS)   # long names shrink to fit, never run off the roll
        x=(W-im.width)//2
        if st=="box":
            fd.rectangle((x-BOXPAD,y,x+im.width+BOXPAD,y+im.height+BOXPAD*2),outline=0,width=5)
            face.paste(im,(x,y+BOXPAD)); y+=im.height+BOXPAD*2+g
        else:
            face.paste(im,(x,y)); y+=im.height+g
    GAP=96
    H=face.height*2+GAP
    tag=Image.new("L",(W,H),255)
    tag.paste(face.rotate(180),(0,0))                       # drapes down the BACK of the bag
    tag.paste(face,(0,face.height+GAP))                     # drapes down the FRONT
    d=ImageDraw.Draw(tag); y=face.height+GAP//2
    for x in range(10,W-10,26): d.line([(x,y),(x+14,y)],fill=0,width=3)     # fold line
    return tag.point(lambda p:0 if p<128 else 255)
def _bagtag_escpos(img):
    """ESC/POS raster (GS v 0) in horizontal bands + feed + full cut."""
    W,H=img.size; px=img.load(); wb=W//8
    out=bytearray(b"\x1b\x40")
    STEP=120
    for y0 in range(0,H,STEP):
        y1=min(H,y0+STEP); rows=bytearray()
        for y in range(y0,y1):
            row=bytearray(wb)
            for x in range(W):
                if px[x,y]==0: row[x>>3]|=0x80>>(x&7)
            rows+=row
        h=y1-y0
        out+=b"\x1dv0\x00"+bytes([wb&0xff,wb>>8,h&0xff,h>>8])+bytes(rows)
    out+=b"\x1b\x64\x04"          # feed
    out+=b"\x1d\x56\x42\x00"      # full cut
    return bytes(out)
def _bagtag_send(data,cfg=None):
    cfg=cfg or _bagtag_cfg()
    s=socket.create_connection((cfg.get("ip"),int(cfg.get("port",9100))),timeout=8)
    try: s.sendall(data)
    finally:
        try: s.close()
        except Exception: pass
def _bagtag_items_line(items):
    n=0; drinks=0
    for it in (items or []):
        try: q=int(float(it.get("q",1) or 1))
        except (TypeError,ValueError): q=1
        nm=(it.get("n","") or "").upper()
        if any(k in nm for k in ("CAN","BOTTLE","DRINK","COKE","SPRITE","FANTA","LT","WATER","SPRITZ","JUICE")): drinks+=q
        else: n+=q
    s="%d item%s"%(n,"" if n==1 else "s")
    if drinks: s+=" + %d drink%s"%(drinks,"" if drinks==1 else "s")
    return s
def _bagtag_for_order(b):
    """Print one tag for a just-bumped delivery order. Returns the tag number, or None."""
    cfg=_bagtag_cfg()
    if not cfg.get("enabled"): return None
    if not _packev_src_ok(b.get("src"),{"sources":cfg.get("sources") or []}): return None
    try:
        num=_bagtag_next_num()
        src=(b.get("src") or "").strip() or "DELIVERY"
        who=(b.get("name") or "").strip()[:18]
        tm=datetime.now().strftime("%-I:%M %p") if os.name!="nt" else datetime.now().strftime("%I:%M %p").lstrip("0")
        img=_bagtag_render(num,src,who,tm,_bagtag_items_line(b.get("items")),cfg)
        _bagtag_send(_bagtag_escpos(img),cfg)
        BAGTAG["printed"]=BAGTAG.get("printed",0)+1; BAGTAG["err"]=""
        BAGTAG["last"]={"num":num,"name":who,"src":src,"at":datetime.now().strftime("%I:%M:%S %p"),"oid":b.get("id")}
        # remember number ↔ order so a refund claim can be matched to the exact bag. The evidence entry
        # doesn't exist yet (it's written when the 60s burst finishes), so park it for the capture to claim.
        BAGTAG.setdefault("pending",{})[b.get("id")]=num
        with _PACKEV_LOCK:
            for e in _packev_idx():
                if e.get("oid")==b.get("id"): e["tag"]=num; _packev_idx_save(); break
        return num
    except Exception as ex:
        BAGTAG["err"]=str(ex)[:140]; print("bagtag:",BAGTAG["err"]); return None
@app.route("/api/bagtag_status")
def api_bagtag_status():
    c=_bagtag_cfg()
    return jsonify({"ok":True,"enabled":bool(c.get("enabled")),"ip":c.get("ip"),"port":int(c.get("port",9100)),
                    "sources":list(c.get("sources") or []),"digit":int(c.get("digit",300)),
                    "printed":BAGTAG.get("printed",0),"last":BAGTAG.get("last"),"err":BAGTAG.get("err","")})
@app.route("/api/bagtag_config",methods=["POST"])
def api_bagtag_config():
    d=request.get_json(silent=True) or {}; cur=dict(_bagtag_cfg())
    if "enabled" in d: cur["enabled"]=bool(d["enabled"])
    if "ip" in d: cur["ip"]=str(d["ip"] or "").strip() or cur.get("ip")
    for k,lo,hi in (("port",1,65535),("digit",80,900),("width",192,1024)):
        if k in d:
            try: cur[k]=max(lo,min(hi,int(d[k])))
            except Exception: pass
    if isinstance(d.get("sources"),list): cur["sources"]=[str(s).strip().lower() for s in d["sources"] if str(s).strip()]
    with data_lock: db["bagtag"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})
@app.route("/api/bagtag_test",methods=["POST"])
def api_bagtag_test():
    d=request.get_json(silent=True) or {}; cfg=_bagtag_cfg()
    try:
        num=d.get("num") if str(d.get("num") or "").isdigit() else _bagtag_next_num()
        img=_bagtag_render(int(num),d.get("src") or "UBER EATS",d.get("name") or "TEST",
                           datetime.now().strftime("%I:%M %p").lstrip("0"),d.get("items") or "2 items + 1 drink",cfg)
        if not d.get("preview_only"): _bagtag_send(_bagtag_escpos(img),cfg)
        prev=""
        try:
            import io as _io
            buf=_io.BytesIO(); img.convert("L").resize((img.width//2,img.height//2)).save(buf,"PNG")
            prev="data:image/png;base64,"+base64.b64encode(buf.getvalue()).decode()
        except Exception: pass
        return jsonify({"ok":True,"num":int(num),"preview":prev,"printed":not d.get("preview_only")})
    except Exception as ex:
        return jsonify({"ok":False,"error":str(ex)[:180]})
# ── CONTINUOUS PACK RECORDER (rolling buffer → one clip per delivery order) ─────────────────────────
# The 60-second burst only covers the packing. Marcel, 24 Sep 2026: the courier hand-over is the moment
# that decides a drinks claim, and it happens minutes later — by then nothing is recorded and the moment
# is gone for good (proved live on order "Paul C.": bag collected, no footage of it).
# So the bench camera is now recorded CONTINUOUSLY into a rolling ring buffer on disk. When a delivery
# order is bumped we remember the moment; when the courier collects it (or after a cutoff) we cut the
# stretch from a few minutes BEFORE the bump to just after collection into one clip for that order —
# which is the backward-tracking Marcel asked for: the bag is identified by its printed tag, then the
# footage is walked back to before anything went in it. Clips are kept keep_days (14) and pruned.
PACKREC={"frames":0,"clips":0,"err":"","last":0.0,"cutting":{},"pending":{}}
# ONE encode at a time. 24 Sep: the sweep matured a batch of orders together, several ffmpeg encodes ran
# at once with no thread cap, and the whole dashboard crawled to 3-9s a request until it was restarted.
_REC_ENCODE=threading.Semaphore(1)
def _packrec_nice():
    """Run ffmpeg below normal priority so it can never starve the dashboard."""
    if os.name=="nt": return {"creationflags":0x00004000}          # BELOW_NORMAL_PRIORITY_CLASS
    return {"preexec_fn":(lambda: os.nice(10))}
PACKREC_DIR=os.path.join(BASE_DIR,"pack_rec")
_REC_RING=os.path.join(PACKREC_DIR,"ring")
_REC_CLIPS=os.path.join(PACKREC_DIR,"clips")
for _d in (PACKREC_DIR,_REC_RING,_REC_CLIPS):
    try: os.makedirs(_d,exist_ok=True)
    except Exception: pass
def _packrec_cfg():
    c=dict(db.get("packrec",{}) or {})
    c.setdefault("enabled",False)
    c.setdefault("cam","")                 # blank = follow the pack-evidence camera
    c.setdefault("every",2)                # seconds between frames
    c.setdefault("ring_min",25)            # how far back the rolling buffer reaches
    c.setdefault("pre",180)                # seconds of footage kept BEFORE the bump
    c.setdefault("post",45)                # seconds kept after collection
    c.setdefault("max_wait",900)           # cut anyway this long after the bump if collection never registers
    c.setdefault("keep_days",14)
    c.setdefault("width",960)
    c.setdefault("mp4",True)               # encode to mp4 with ffmpeg; falls back to keeping the stills
    c.setdefault("start_hour",9); c.setdefault("end_hour",22)
    return c
def _packrec_cam(cfg=None):
    cfg=cfg or _packrec_cfg()
    return (cfg.get("cam") or "").strip() or (_packev_cfg().get("cam") or "")
def _packrec_open_now(cfg):
    try:
        h=datetime.now().hour
        return int(cfg.get("start_hour",9))<=h<int(cfg.get("end_hour",22))
    except Exception: return True
def _packrec_ring_files():
    try: return sorted(f for f in os.listdir(_REC_RING) if f.endswith(".jpg"))
    except Exception: return []
def _packrec_prune_ring(cfg):
    cutoff=(time.time()-max(2,int(cfg.get("ring_min",25)))*60)*1000
    for f in _packrec_ring_files():
        try:
            if int(f[:-4])<cutoff: os.remove(os.path.join(_REC_RING,f))
        except Exception: pass
def _packrec_prune_clips(cfg=None):
    cfg=cfg or _packrec_cfg()
    cutoff=time.time()-max(1,int(cfg.get("keep_days",14)))*86400
    for base in (_REC_CLIPS,):
        try:
            for f in os.listdir(base):
                p=os.path.join(base,f)
                try:
                    if os.path.getmtime(p)<cutoff:
                        os.remove(p) if os.path.isfile(p) else shutil.rmtree(p,ignore_errors=True)
                except Exception: pass
        except Exception: pass
def packrec_loop():
    """Grab a frame every `every` seconds into the ring. Never raises out of the loop."""
    time.sleep(20)
    while True:
        cfg=_packrec_cfg(); iv=max(1,int(cfg.get("every",2) or 2))
        t0=time.time()
        try:
            if not (cfg.get("enabled") and _packrec_open_now(cfg)):
                time.sleep(max(5,iv)); continue
            cam=_cam_by_id(_packrec_cam(cfg))
            if not cam:
                PACKREC["err"]="camera not found"; time.sleep(10); continue
            jpeg,err=_snap_from(cam,timeout=12)
            if jpeg:
                try:
                    with open(os.path.join(_REC_RING,"%d.jpg"%int(time.time()*1000)),"wb") as f:
                        f.write(_downscale_jpeg(jpeg,int(cfg.get("width",960))))
                    PACKREC["frames"]=PACKREC.get("frames",0)+1; PACKREC["last"]=time.time(); PACKREC["err"]=""
                except Exception as e: PACKREC["err"]=("save: "+str(e))[:120]
            else: PACKREC["err"]=(err or "no frame")[:120]
            if PACKREC.get("frames",0)%30==0: _packrec_prune_ring(cfg)
        except Exception as e:
            PACKREC["err"]=str(e)[:140]; print("packrec_loop:",PACKREC["err"])
        time.sleep(max(0.2,iv-(time.time()-t0)))
def _packrec_cut(oid,key,bump_ms,end_ms,reason="collected"):
    """Copy the ring frames covering this order into one clip and attach it to the evidence entry."""
    cfg=_packrec_cfg()
    try:
        start=bump_ms-int(cfg.get("pre",180))*1000
        end=end_ms+int(cfg.get("post",45))*1000
        picked=[]
        for f in _packrec_ring_files():
            try: ts=int(f[:-4])
            except ValueError: continue
            if start<=ts<=end: picked.append((ts,os.path.join(_REC_RING,f)))
        if not picked:
            PACKREC["err"]="no ring frames for %s"%key[:8]; return
        out_mp4=os.path.join(_REC_CLIPS,"%s.mp4"%key)
        made=None
        if cfg.get("mp4"):
            tmp=os.path.join(_REC_CLIPS,"_seq_"+key)
            shutil.rmtree(tmp,ignore_errors=True); os.makedirs(tmp,exist_ok=True)
            for i,(_ts,p) in enumerate(picked): shutil.copyfile(p,os.path.join(tmp,"%05d.jpg"%i))
            try:
                fps=max(1,round(1.0/max(1,int(cfg.get("every",2)))*4))   # play back ~4x real time
                with _REC_ENCODE:                                        # serialise: never two encodes at once
                    r=subprocess.run(["ffmpeg","-nostdin","-y","-framerate",str(fps),"-start_number","0",
                                      "-i",os.path.join(tmp,"%05d.jpg"),
                                      "-threads","1","-c:v","libx264","-preset","veryfast","-crf","28",
                                      "-pix_fmt","yuv420p","-vf","pad=ceil(iw/2)*2:ceil(ih/2)*2",out_mp4],
                                     capture_output=True,timeout=300,**_packrec_nice())
                if r.returncode==0 and os.path.exists(out_mp4) and os.path.getsize(out_mp4)>1000: made="mp4"
                else:
                    PACKREC["err"]=("ffmpeg: "+(r.stderr.decode(errors="ignore")[-160:] if r.stderr else "failed"))
                    try: os.remove(out_mp4)          # never leave a broken file behind — stills must win
                    except Exception: pass
            except Exception as e: PACKREC["err"]=("ffmpeg: "+str(e))[:120]
            shutil.rmtree(tmp,ignore_errors=True)
        if made is None:      # no ffmpeg / encode failed → keep the stills so the evidence still exists
            d=os.path.join(_REC_CLIPS,key); shutil.rmtree(d,ignore_errors=True); os.makedirs(d,exist_ok=True)
            for ts,p in picked: shutil.copyfile(p,os.path.join(d,"%d.jpg"%ts))
            made="stills"
        PACKREC["clips"]=PACKREC.get("clips",0)+1
        meta={"kind":made,"frames":len(picked),"from":picked[0][0],"to":picked[-1][0],
              "secs":int((picked[-1][0]-picked[0][0])/1000),"reason":reason,
              "size":(os.path.getsize(out_mp4) if made=="mp4" and os.path.exists(out_mp4) else 0)}
        with _PACKEV_LOCK:
            for e in _packev_idx():
                if e.get("oid")==oid: e["clip"]=meta; _packev_idx_save(); break
        _packrec_prune_clips(cfg)
    except Exception as e:
        PACKREC["err"]=str(e)[:140]; print("packrec_cut:",PACKREC["err"])
    finally:
        PACKREC.get("cutting",{}).pop(oid,None)
def _packrec_note_bump(b):
    if not _packrec_cfg().get("enabled"): return
    PACKREC.setdefault("pending",{})[b.get("id")]={"t":time.time()*1000,"key":re.sub(r'[^A-Za-z0-9_-]','',str(b.get("id") or ""))[:48]}
def _packrec_note_picked(b,reason="collected"):
    cfg=_packrec_cfg()
    if not cfg.get("enabled"): return
    oid=b.get("id"); p=(PACKREC.get("pending") or {}).pop(oid,None)
    if not p or oid in PACKREC.get("cutting",{}): return
    PACKREC.setdefault("cutting",{})[oid]=True
    def _later():
        time.sleep(max(2,int(cfg.get("post",45))))      # let the hand-over land in the ring first
        _packrec_cut(oid,p["key"],int(p["t"]),int(time.time()*1000),reason)
    threading.Thread(target=_later,daemon=True).start()
def _packrec_sweep():
    """Orders that never register as collected still get their clip, once max_wait has passed."""
    cfg=_packrec_cfg()
    if not cfg.get("enabled"): return
    now=time.time()*1000; mw=int(cfg.get("max_wait",900))*1000
    if PACKREC.get("cutting"): return          # something is already encoding — let it finish first
    for oid,p in sorted((PACKREC.get("pending") or {}).items(),key=lambda kv:kv[1]["t"]):
        if now-p["t"]>mw:
            PACKREC["pending"].pop(oid,None); PACKREC.setdefault("cutting",{})[oid]=True
            threading.Thread(target=_packrec_cut,args=(oid,p["key"],int(p["t"]),int(now),"timeout"),daemon=True).start()
            return                             # one per tick; the rest mature on later ticks
@app.route("/api/packrec_status")
def api_packrec_status():
    cfg=_packrec_cfg(); ring=_packrec_ring_files()
    span=0
    if len(ring)>1:
        try: span=int((int(ring[-1][:-4])-int(ring[0][:-4]))/1000)
        except Exception: pass
    try: mb=int(sum(os.path.getsize(os.path.join(_REC_RING,f)) for f in ring)/1048576)
    except Exception: mb=0
    try: cmb=int(sum(os.path.getsize(os.path.join(_REC_CLIPS,f)) for f in os.listdir(_REC_CLIPS) if f.endswith(".mp4"))/1048576)
    except Exception: cmb=0
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled")),"cam":_packrec_cam(cfg),
                    "every":int(cfg.get("every",2)),"ring_min":int(cfg.get("ring_min",25)),
                    "pre":int(cfg.get("pre",180)),"post":int(cfg.get("post",45)),
                    "keep_days":int(cfg.get("keep_days",14)),"mp4":bool(cfg.get("mp4")),
                    "ring_frames":len(ring),"ring_secs":span,"ring_mb":mb,"clips_mb":cmb,
                    "frames":PACKREC.get("frames",0),"clips":PACKREC.get("clips",0),
                    "pending":len(PACKREC.get("pending") or {}),"err":PACKREC.get("err",""),
                    "age":(int(time.time()-PACKREC["last"]) if PACKREC.get("last") else None)})
@app.route("/api/packrec_config",methods=["POST"])
def api_packrec_config():
    d=request.get_json(silent=True) or {}; cur=dict(_packrec_cfg())
    for k in ("enabled","mp4"):
        if k in d: cur[k]=bool(d[k])
    if "cam" in d: cur["cam"]=str(d["cam"] or "").strip()
    for k,lo,hi in (("every",1,30),("ring_min",2,180),("pre",0,900),("post",0,600),
                    ("max_wait",60,7200),("keep_days",1,120),("width",320,1920),
                    ("start_hour",0,23),("end_hour",1,24)):
        if k in d:
            try: cur[k]=max(lo,min(hi,int(d[k])))
            except Exception: pass
    with data_lock: db["packrec"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})
@app.route("/api/packrec_clip.mp4")
def api_packrec_clip():
    key=re.sub(r'[^A-Za-z0-9_-]','',request.args.get("key",""))[:48]
    p=os.path.join(_REC_CLIPS,"%s.mp4"%key) if key else ""
    if not p or not os.path.exists(p): return ("no clip",404)
    return send_file(p,mimetype="video/mp4",conditional=True)
@app.route("/api/packrec_clip_frame.jpg")
def api_packrec_clip_frame():
    key=re.sub(r'[^A-Za-z0-9_-]','',request.args.get("key",""))[:48]
    ts=re.sub(r'[^0-9]','',request.args.get("ts",""))
    p=os.path.join(_REC_CLIPS,key,"%s.jpg"%ts) if (key and ts) else ""
    if not p or not os.path.exists(p): return ("no frame",404)
    return send_file(p,mimetype="image/jpeg")
@app.route("/api/packrec_cut",methods=["POST"])
def api_packrec_cut():
    """Cut a clip on demand for an order already in the evidence store (e.g. a claim arrives late)."""
    d=request.get_json(silent=True) or {}; oid=str(d.get("oid") or "")
    with _PACKEV_LOCK: e=next((x for x in _packev_idx() if x.get("oid")==oid),None)
    if not e: return jsonify({"ok":False,"error":"order not in the evidence store"})
    try: mins=max(1,min(60,int(d.get("minutes") or 10)))
    except Exception: mins=10
    # NEVER encode inside the request thread — doing so on 24 Sep blocked a worker for the whole encode
    # and helped wedge the box. Kick it off in the background and let the caller poll packev_list.
    if oid in PACKREC.get("cutting",{}): return jsonify({"ok":True,"started":False,"note":"already cutting"})
    PACKREC.setdefault("cutting",{})[oid]=True
    threading.Thread(target=_packrec_cut,args=(oid,e["key"],int(e["bump"]),int(e["bump"])+mins*60000,"manual"),daemon=True).start()
    return jsonify({"ok":True,"started":True,"note":"cutting in the background; poll /api/packev_list for the clip"})
@app.route("/api/packrec_still.jpg")
def api_packrec_still():
    """Pull a still out of a saved clip at any second — this is how we go back through the recording
    after a claim and grab exactly the moment we need (owner, 24 Sep)."""
    key=re.sub(r'[^A-Za-z0-9_-]','',request.args.get("key",""))[:48]
    try: sec=max(0.0,min(7200.0,float(request.args.get("sec","0"))))
    except (TypeError,ValueError): sec=0.0
    p=os.path.join(_REC_CLIPS,"%s.mp4"%key) if key else ""
    if p and os.path.exists(p) and os.path.getsize(p)<=1000: p=""   # empty/broken encode → use the stills
    if not p or not os.path.exists(p):
        d=os.path.join(_REC_CLIPS,key)                    # stills fallback: nearest frame to that second
        if key and os.path.isdir(d):
            fs=sorted(f for f in os.listdir(d) if f.endswith(".jpg"))
            if fs:
                t0=int(fs[0][:-4]); want=t0+int(sec*1000)
                best=min(fs,key=lambda f:abs(int(f[:-4])-want))
                return send_file(os.path.join(d,best),mimetype="image/jpeg")
        return ("no clip",404)
    try:
        r=subprocess.run(["ffmpeg","-nostdin","-threads","1","-ss",str(sec),"-i",p,"-frames:v","1","-q:v","3","-f","image2","-"],
                         capture_output=True,timeout=30,**_packrec_nice())
        if r.returncode==0 and r.stdout[:2]==b"\xff\xd8":
            return Response(r.stdout,mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
        return ("could not read that moment",503)
    except FileNotFoundError:
        return ("ffmpeg is not installed on the server",503)
    except Exception as e:
        return (str(e)[:120],503)
INTABLESW={"state":"clear","pend":None,"pendn":0,"clearn":0,"at":0.0,"err":"","note":"","since":0.0,"raw":"","img_at":0}
INTABLES_DIR=os.path.join(BASE_DIR,"intables_watch")
_INTABLES_LOG_DIR=os.path.join(INTABLES_DIR,"log")
try: os.makedirs(_INTABLES_LOG_DIR,exist_ok=True)
except Exception: pass
def _intables_log_add(frame_bytes,reason,**extra):
    # keep a small rolling record of every real detection (frame + reason + time) so Marcel can review
    # accuracy after the fact. Capped at 15; old frame files pruned to what's still in the list.
    ts=int(time.time()*1000)
    try:
        with open(os.path.join(_INTABLES_LOG_DIR,"%d.jpg"%ts),"wb") as f: f.write(frame_bytes)
    except Exception: pass
    log=list(db.get("intables_log",[]) or [])
    log.insert(0,dict({"ts":ts,"desc":reason or "Food left on an inside table",
                  "at":datetime.now().strftime("%a %d %b %I:%M %p")},**extra))
    log=log[:40]   # left + cleared entries
    with data_lock: db["intables_log"]=log; save_data(db)
    try:
        keep={str(e.get("ts")) for e in log}
        for fn in os.listdir(_INTABLES_LOG_DIR):
            if fn.endswith(".jpg") and fn[:-4] not in keep:
                try: os.remove(os.path.join(_INTABLES_LOG_DIR,fn))
                except Exception: pass
    except Exception: pass
_INTABLES_PROMPT=("This is an INDOOR seating/dining area inside a takeaway shop. There are a few SEPARATE tables. "
  "Judge EACH table on its own. Decide LEFT if ANY ONE table has ANYTHING left on it that a customer would "
  "leave behind - abandoned food, a food tray, plates, cups, bottles, cans, NAPKINS or serviettes, tissues, "
  "food wrappers or packaging, cutlery, straws, or any takeaway rubbish or mess - while NOBODY is seated at "
  "that same table, even if other tables are occupied or empty. Even a single napkin, cup or wrapper left on "
  "an unattended table counts as LEFT (the table needs clearing). Decide CLEAR only if EVERY table is either "
  "(a) genuinely empty and clean with nothing on it, or (b) has people currently seated at it. A table with "
  "people eating is CLEAR even if it is covered in food. Ignore the floor, bins, counters, staff and people "
  "walking past. Answer on ONE line: the word LEFT or CLEAR, then ' - ' and a short plain-English reason of "
  "at most 8 words. Examples: 'LEFT - napkins and cup left on an empty table', 'CLEAR - people seated and "
  "eating', 'CLEAR - all tables empty and clean'.")
def _intables_cfg():
    c=dict(db.get("intables_watch",{}) or {})
    c.setdefault("enabled",False); c.setdefault("cam","")
    c.setdefault("interval",90); c.setdefault("confirm",2); c.setdefault("clear_confirm",1)
    c.setdefault("start_hour",10); c.setdefault("end_hour",22)
    c.setdefault("popup_secs",0)   # 0 = keep the box up until the table is cleared; >0 = auto-dismiss after N seconds
    return c
def _intables_open_now(cfg):
    try:
        h=datetime.now().hour
        return int(cfg.get("start_hour",10))<=h<int(cfg.get("end_hour",22))
    except Exception: return True
def _intables_ask(jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None,"no key/frame",""
    img=_downscale_jpeg(jpeg,720)
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":40}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    prompt=(_intables_cfg().get("prompt") or _INTABLES_PROMPT)
    body={"contents":[{"parts":[{"text":prompt},
          {"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(img).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt=" ".join("".join(pp.get("text","") for pp in parts if isinstance(pp,dict)).split()).strip()
        up=txt.upper()
        # pull a plain-English reason out of "LEFT - reason" / "CLEAR: reason" / etc.
        reason=""
        for sep in (" - "," -","- ",": ",":","—","-"):
            if sep in txt:
                reason=txt.split(sep,1)[1].strip(); break
        if not reason:
            reason=re.sub(r'^(LEFT|CLEAR)\b[\s:,.-]*','',txt,flags=re.I).strip()
        reason=reason.strip().strip('.').strip()
        if "LEFT" in up: return "left",txt,(reason or "food left on a table")
        if "CLEAR" in up: return "clear",txt,(reason or "tables clear or in use")
        return None,(txt or "empty reply"),""
    except Exception as e:
        return None,("error: "+str(e)[:100]),""
def _intables_check_once(force=False,save_preview=False):
    cfg=_intables_cfg(); cam=_cam_by_id(cfg.get("cam"))
    row={"state":INTABLESW.get("state"),"raw":"","err":"","desc":""}
    if not cam:
        INTABLESW["err"]="camera not found"; row["err"]=INTABLESW["err"]; return row
    jpeg,err=_snap_from(cam,timeout=25)
    if err or not jpeg:
        INTABLESW["err"]=err or "no frame"; row["err"]=INTABLESW["err"]; return row
    verdict,raw,reason=_intables_ask(jpeg)
    INTABLESW["at"]=time.time(); INTABLESW["raw"]=raw; INTABLESW["err"]=""; INTABLESW["desc"]=reason
    row["raw"]=raw; row["desc"]=reason
    if verdict is None:
        row["err"]="unreadable"; row["state"]=INTABLESW.get("state")
        if save_preview:
            try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
            except Exception: pass
        return row
    cur=INTABLESW.get("state") or "clear"
    if verdict=="left":
        INTABLESW["clearn"]=0; INTABLESW["clr_n"]=0
        if cur!="left":
            INTABLESW["pendn"]=INTABLESW.get("pendn",0)+1
            if INTABLESW["pendn"]>=int(cfg.get("confirm",2)):
                INTABLESW["state"]="left"; INTABLESW["since"]=time.time(); INTABLESW["pendn"]=0
                INTABLESW["note"]=reason or "Food or a tray left on an inside table"
                try:
                    frame=_downscale_jpeg(jpeg,960)
                    with open(os.path.join(INTABLES_DIR,"intables_last.jpg"),"wb") as f: f.write(frame)
                    INTABLESW["img_at"]=int(time.time()*1000)
                    _intables_log_add(frame,INTABLESW["note"])
                    INTABLESW["clr_from"]=time.time(); INTABLESW["clr_n"]=0   # start timing how long until it's cleared
                except Exception: pass
    else:
        INTABLESW["pendn"]=0
        _tbl_clear_track(INTABLESW,jpeg,_intables_log_add)
        if cur=="left":
            INTABLESW["clearn"]=INTABLESW.get("clearn",0)+1
            if INTABLESW["clearn"]>=int(cfg.get("clear_confirm",1)):
                INTABLESW["state"]="clear"; INTABLESW["clearn"]=0; INTABLESW["note"]=""
    row["state"]=INTABLESW.get("state")
    if save_preview:
        try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
        except Exception: pass
    return row
def _intables_payload():
    cfg=_intables_cfg()
    return {"on":bool(cfg.get("enabled")),"alert":INTABLESW.get("state")=="left",
            "note":INTABLESW.get("note",""),"desc":INTABLESW.get("note",""),"at":int(INTABLESW.get("img_at",0) or 0),
            "cam":cfg.get("cam",""),"popup_secs":int(cfg.get("popup_secs",0) or 0),
            "img":"/api/intables_frame.jpg?ts=%d"%int(INTABLESW.get("img_at",0) or 0)}
def intables_loop():
    while True:
        cfg=_intables_cfg(); iv=max(10,int(cfg.get("interval",90) or 90))   # owner 24 Sep: wants 10s checks
        try:
            if not (cfg.get("enabled") and (_rotcam_cfg().get("gemini_key") or "").strip() and _intables_open_now(cfg)):
                time.sleep(iv); continue
            _intables_check_once()
        except Exception as e:
            print("intables_loop:",str(e)[:120])
        time.sleep(iv)
# ===== NO-PROBE WATCH — top rows cooking with no probe in them (Marcel 6 Nov 2026) ================
# The probes go in the top 2 rows. Every couple of minutes, while the oven is on, the rotisserie camera
# (EZ-IP, ceiling, through the glass) is asked whether rows 1 and 2 have chickens on; if more of those rows
# are loaded than there are probes reading a bird, for `grace_min` minutes, the dash says so. No stock or
# cook logic depends on it — it is a reminder only.
NOPROBE={"rows":None,"probes":0,"short_since":0.0,"alert":False,"last":0.0,"err":"","snooze_until":0.0,"img":None,"img_at":0.0}
_NOPROBE_DEF={"enabled":True,"cam":"dca23f9f","interval":120,"grace_min":10,"start_hour":9,"end_hour":20,
              "rows":[[.19,.02,.64,.145],[.19,.15,.64,.258]]}   # full-frame fractions, fitted 6 Nov on a 6-row load
_NOPROBE_PROMPT=("This image shows 2 horizontal strips, numbered 1 and 2 (green number, top-left). Each strip is a "
                 "close-up, through glass, of ONE spit of a rotisserie chicken oven (1 = top spit, 2 = the one below). "
                 "There may be bright white glare from the heating elements and reflections in the glass. For EACH strip "
                 "answer 1 if whole chickens (raw OR cooked, any colour) are on that spit, or 0 if the spit is empty "
                 "(only metal rods, wire, glass, glare or dark space). If the glass is fogged, misty or blurred and you cannot "
                 "clearly see a chicken's shape on a spit, answer 0 for it. Reply with exactly 2 digits, strip 1 first, e.g. 10.")
def _noprobe_cfg():
    c=dict(_NOPROBE_DEF); c.update(db.get("noprobe") or {}); return c
def _noprobe_open(cfg):
    h=datetime.now().hour
    return int(cfg.get("start_hour",9))<=h<int(cfg.get("end_hour",21))
def _noprobe_probes_in():
    """Probes that are in a bird right now = any probe still sending that isn't on its dock. A docked RFX probe
    switches off, so a sending probe is almost always in a chicken. 7 Nov (Marcel): no temperature test and no
    'lying in open air' guess — fridge-cold birds read under 18° and turned-down birds sit at a steady temp, and
    both were raising "Put a probe in" with the probe already in."""
    n=0; now=time.time()
    for pid in (1,2,3,4):
        if probe_temps.get(pid) is None: continue
        st=_rfx_probe_state(pid,now) if _probe_source()=="rfx" else {"s":"live"}
        if st.get("s") in ("live","out"): n+=1
    return n
def _noprobe_read(jpeg,cfg):
    """[r1,r2] (1 = chickens on that spit) or None if the camera/AI couldn't say. Never guesses."""
    key=(_rotcam_cfg().get("gemini_key") or "").strip()
    if not key or not jpeg: return None
    try:
        from PIL import Image,ImageDraw
        import io as _io
        im=Image.open(_io.BytesIO(jpeg)).convert("RGB"); W,H=im.size; strips=[]
        for r in cfg["rows"][:2]:
            c=im.crop((int(W*r[0]),int(H*r[1]),int(W*r[2]),int(H*r[3])))
            strips.append(c.resize((720,max(1,int(c.height*720/c.width)))))
        comp=Image.new("RGB",(720,sum(s.height for s in strips)+6),(0,0,0)); y=0
        for i,s in enumerate(strips):
            comp.paste(s,(0,y)); ImageDraw.Draw(comp).text((8,y+6),str(i+1),fill=(0,255,0)); y+=s.height+6
        buf=_io.BytesIO(); comp.save(buf,"JPEG",quality=80); NOPROBE["img"]=buf.getvalue(); NOPROBE["img_at"]=time.time()
    except Exception as e:
        NOPROBE["err"]="crop: "+str(e)[:80]; return None
    _gem_count_call()
    model=(_rotcam_cfg().get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":8}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    body={"contents":[{"parts":[{"text":_NOPROBE_PROMPT},
          {"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(NOPROBE["img"]).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt=re.sub(r"[\s,;/|.\-]+","","".join(p.get("text","") for p in parts if isinstance(p,dict)))
        m=re.search(r"[01]{2}",txt)
        if not m: NOPROBE["err"]="AI said: "+txt[:20]; return None
        NOPROBE["err"]=""; return [int(m.group()[0]),int(m.group()[1])]
    except Exception as e:
        NOPROBE["err"]=str(e)[:120]; return None
def _noprobe_check_once(cfg=None):
    cfg=cfg or _noprobe_cfg(); cam=_cam_by_id(cfg.get("cam"))
    if not cam: NOPROBE["err"]="camera %s not found"%cfg.get("cam"); return None
    jpeg,serr=_snap_from(cam)
    if not jpeg: NOPROBE["err"]="camera: %s"%(serr or "no frame"); return None
    rows=_noprobe_read(jpeg,cfg); NOPROBE["last"]=time.time()
    if rows is None: return None                                   # unsure → keep the previous state
    NOPROBE["rows"]=rows; NOPROBE["probes"]=_noprobe_probes_in()
    short=sum(rows)-NOPROBE["probes"]; now=time.time()
    if short>0:
        if not NOPROBE["short_since"]: NOPROBE["short_since"]=now
        NOPROBE["alert"]=(now-NOPROBE["short_since"])>=float(cfg.get("grace_min",5))*60
    else:
        NOPROBE.update({"short_since":0.0,"alert":False})
    return rows
def _noprobe_reset():
    NOPROBE.update({"rows":None,"short_since":0.0,"alert":False})
def noprobe_loop():
    while True:
        cfg=_noprobe_cfg(); iv=max(30,int(cfg.get("interval",120) or 120))
        try:
            # only while the oven is on (oven probe hot) and the shop is open: no AI calls on a cold oven
            if cfg.get("enabled") and _oven_c() and _noprobe_open(cfg) and (_rotcam_cfg().get("gemini_key") or "").strip():
                _noprobe_check_once(cfg)
            else: _noprobe_reset()
        except Exception as e:
            print("noprobe_loop:",str(e)[:120])
        time.sleep(iv)
def _noprobe_payload():
    cfg=_noprobe_cfg(); rows=NOPROBE.get("rows") or [0,0]
    alert=bool(NOPROBE["alert"]) and time.time()>=NOPROBE["snooze_until"]
    short=max(0,sum(rows)-NOPROBE["probes"])
    # Marcel 14 Nov: the camera can't tell which row has the probe - one plain message
    msg="Probe missing - make sure the top 2 rows each have a probe in"
    return {"on":bool(cfg.get("enabled")),"alert":alert,"msg":msg if alert else "","rows":NOPROBE.get("rows"),
            "probes":NOPROBE["probes"],"oven":_oven_c(),"oven_raw":OVEN_T.get("c"),
            "oven_age":(int(time.time()-OVEN_T["seen"]) if OVEN_T.get("seen") else None),"err":NOPROBE.get("err","")}
@app.route("/api/noprobe_ack",methods=["POST"])
def api_noprobe_ack():
    NOPROBE["snooze_until"]=time.time()+600            # one tap quiets every screen for 10 min
    return jsonify({"ok":True})
@app.route("/api/noprobe_frame.jpg")
def api_noprobe_frame():
    if not NOPROBE.get("img"): return ("no frame",404)
    return Response(NOPROBE["img"],mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
@app.route("/api/noprobe_test",methods=["POST"])
def api_noprobe_test():
    cfg=_noprobe_cfg(); rows=_noprobe_check_once(cfg)
    return jsonify({"ok":rows is not None,"rows":rows,"probes_in":_noprobe_probes_in(),"err":NOPROBE.get("err",""),
                    "state":_noprobe_payload(),"oven_k":_oven_k(),"oven_k_cooks":len(db.get("oven_k_log") or [])})
@app.route("/api/noprobe_config",methods=["GET","POST"])
def api_noprobe_config():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        with data_lock:
            c=dict(db.get("noprobe") or {})
            if "enabled" in d: c["enabled"]=bool(d["enabled"])
            for k,lo,hi in (("interval",30,900),("grace_min",1,60),("start_hour",0,23),("end_hour",1,24)):
                if k in d:
                    try: c[k]=max(lo,min(hi,int(d[k])))
                    except (TypeError,ValueError): pass
            db["noprobe"]=c; save_data(db)
    return jsonify({"ok":True,"config":_noprobe_cfg()})

@app.route("/api/intables_frame.jpg")
def api_intables_frame():
    pth=os.path.join(INTABLES_DIR,"intables_last.jpg")
    if not os.path.exists(pth): return ("no frame",404)
    return send_file(pth,mimetype="image/jpeg")
@app.route("/api/intables_status")
def api_intables_status():
    cfg=_intables_cfg()
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled")),"cam":cfg.get("cam"),
                    "open":_intables_open_now(cfg),"interval":int(cfg.get("interval",90) or 90),
                    "popup_secs":int(cfg.get("popup_secs",0) or 0),"confirm":int(cfg.get("confirm",2) or 2),
                    "start_hour":int(cfg.get("start_hour",10) or 10),"end_hour":int(cfg.get("end_hour",22) or 22),
                    "state":INTABLESW.get("state"),"alert":INTABLESW.get("state")=="left",
                    "note":INTABLESW.get("note",""),"desc":INTABLESW.get("desc",""),
                    "raw":INTABLESW.get("raw",""),"err":INTABLESW.get("err","")})
@app.route("/api/intables_config",methods=["POST"])
def api_intables_config():
    d=request.get_json(silent=True) or {}; cur=dict(_intables_cfg())
    if "enabled" in d: cur["enabled"]=bool(d["enabled"])
    if "cam" in d: cur["cam"]=str(d["cam"] or "").strip() or cur.get("cam")
    for k2 in ("interval","confirm","clear_confirm","start_hour","end_hour","popup_secs"):
        if k2 in d:
            try: cur[k2]=int(d[k2])
            except Exception: pass
    if "prompt" in d: cur["prompt"]=str(d["prompt"] or "")
    with data_lock: db["intables_watch"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})
@app.route("/api/intables_test",methods=["POST"])
def api_intables_test():
    if not (_rotcam_cfg().get("gemini_key") or "").strip():
        return jsonify({"ok":False,"error":"No Gemini key configured (Rotisserie camera settings)"})
    try: row=_intables_check_once(force=True,save_preview=True)
    except Exception as e: return jsonify({"ok":False,"error":str(e)[:160]})
    return jsonify({"ok":True,"row":row})
@app.route("/api/intables_ack",methods=["POST"])
def api_intables_ack():
    INTABLESW["state"]="clear"; INTABLESW["pendn"]=0; INTABLESW["clearn"]=0; INTABLESW["note"]=""
    return jsonify({"ok":True})
@app.route("/api/intables_log")
def api_intables_log():
    return jsonify({"ok":True,"log":list(db.get("intables_log",[]) or [])})
@app.route("/api/intables_log_frame.jpg")
def api_intables_log_frame():
    ts=re.sub(r'[^0-9]','',request.args.get("ts",""))
    pth=os.path.join(_INTABLES_LOG_DIR,"%s.jpg"%ts) if ts else ""
    if not pth or not os.path.exists(pth): return ("no frame",404)
    return send_file(pth,mimetype="image/jpeg")
@app.route("/api/intables_log_clear",methods=["POST"])
def api_intables_log_clear():
    with data_lock: db["intables_log"]=[]; save_data(db)
    try:
        for fn in os.listdir(_INTABLES_LOG_DIR):
            if fn.endswith(".jpg"):
                try: os.remove(os.path.join(_INTABLES_LOG_DIR,fn))
                except Exception: pass
    except Exception: pass
    return jsonify({"ok":True})


# -- FRONT-DOOR "customer walked in" WATCH (13 Sep 2026) ----------------------------------------
# Watches the front-door camera and pops a live view on the dash when a customer walks in / is standing
# in the entrance. Optional sound via the Alarm Center "frontdoor" key. Auto-clears once the entrance is
# empty again; the dash box also auto-dismisses after popup_secs. Same shape as the tables watchers.
FRONTDOORW={"state":"empty","pendn":0,"clearn":0,"at":0.0,"err":"","note":"","since":0.0,"raw":"","desc":"","img_at":0}
FRONTDOOR_DIR=os.path.join(BASE_DIR,"frontdoor_watch")
_FRONTDOOR_LOG_DIR=os.path.join(FRONTDOOR_DIR,"log")
try: os.makedirs(_FRONTDOOR_LOG_DIR,exist_ok=True)
except Exception: pass
def _frontdoor_log_add(frame_bytes,reason):
    ts=int(time.time()*1000)
    try:
        with open(os.path.join(_FRONTDOOR_LOG_DIR,"%d.jpg"%ts),"wb") as f: f.write(frame_bytes)
    except Exception: pass
    log=list(db.get("frontdoor_log",[]) or [])
    log.insert(0,{"ts":ts,"desc":reason or "Customer at the front door","at":datetime.now().strftime("%a %d %b %I:%M %p")})
    log=log[:15]
    with data_lock: db["frontdoor_log"]=log; save_data(db)
    try:
        keep={str(e.get("ts")) for e in log}
        for fn in os.listdir(_FRONTDOOR_LOG_DIR):
            if fn.endswith(".jpg") and fn[:-4] not in keep:
                try: os.remove(os.path.join(_FRONTDOOR_LOG_DIR,fn))
                except Exception: pass
    except Exception: pass
_FRONTDOOR_PROMPT=("Look at the FRONT ENTRANCE / doorway of a takeaway shop. Answer IN if a customer (a "
  "member of the public) has just walked in or is standing just inside the entrance. Answer EMPTY if there "
  "is no customer in the entrance area. Ignore staff working behind the counter, and people merely walking "
  "past outside without entering. Answer on ONE line: the word IN or EMPTY, then ' - ' and a short "
  "plain-English reason of at most 8 words. Examples: 'IN - a customer just walked in', "
  "'EMPTY - entrance is clear'.")
def _frontdoor_cfg():
    c=dict(db.get("frontdoor_watch",{}) or {})
    c.setdefault("enabled",False); c.setdefault("cam","")
    c.setdefault("interval",2); c.setdefault("confirm",1); c.setdefault("clear_confirm",2)
    c.setdefault("start_hour",8); c.setdefault("end_hour",22)
    c.setdefault("popup_secs",15)   # customer arrival is momentary; default show 15s then auto-dismiss
    return c
def _frontdoor_open_now(cfg):
    try:
        h=datetime.now().hour
        return int(cfg.get("start_hour",8))<=h<int(cfg.get("end_hour",22))
    except Exception: return True
def _frontdoor_ask(jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None,"no key/frame",""
    img=_downscale_jpeg(jpeg,720)
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":40}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    prompt=(_frontdoor_cfg().get("prompt") or _FRONTDOOR_PROMPT)
    body={"contents":[{"parts":[{"text":prompt},
          {"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(img).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt=" ".join("".join(pp.get("text","") for pp in parts if isinstance(pp,dict)).split()).strip()
        up=txt.upper()
        reason=""
        for sep in (" - "," -","- ",": ",":","—","-"):
            if sep in txt:
                reason=txt.split(sep,1)[1].strip(); break
        if not reason:
            reason=re.sub(r'^(IN|EMPTY)\b[\s:,.-]*','',txt,flags=re.I).strip()
        reason=reason.strip().strip('.').strip()
        if re.search(r'\bIN\b',up): return "in",txt,(reason or "a customer walked in")
        if "EMPTY" in up: return "empty",txt,(reason or "entrance is clear")
        return None,(txt or "empty reply"),""
    except Exception as e:
        return None,("error: "+str(e)[:100]),""
def _frontdoor_check_once(force=False,save_preview=False):
    cfg=_frontdoor_cfg(); cam=_cam_by_id(cfg.get("cam"))
    row={"state":FRONTDOORW.get("state"),"raw":"","err":"","desc":""}
    if not cam:
        FRONTDOORW["err"]="camera not found"; row["err"]=FRONTDOORW["err"]; return row
    jpeg,err=_snap_from(cam,timeout=25)
    if err or not jpeg:
        FRONTDOORW["err"]=err or "no frame"; row["err"]=FRONTDOORW["err"]; return row
    # Motion gate so we can poll fast (every ~2s) WITHOUT calling Gemini every time: when the entrance is
    # empty and the picture hasn't changed, skip the AI. Always run the AI on movement, when forced, or
    # while a customer is present (to catch them leaving). This is what makes "fastest" cheap.
    sig=_frame_sig(jpeg); moved=_frame_moved(FRONTDOORW.get("sig"),sig); FRONTDOORW["sig"]=sig
    if not (force or moved or FRONTDOORW.get("state")=="in"):
        FRONTDOORW["at"]=time.time(); FRONTDOORW["err"]=""
        row["state"]=FRONTDOORW.get("state"); row["raw"]="(no motion)"; return row
    verdict,raw,reason=_frontdoor_ask(jpeg)
    FRONTDOORW["at"]=time.time(); FRONTDOORW["raw"]=raw; FRONTDOORW["err"]=""; FRONTDOORW["desc"]=reason
    row["raw"]=raw; row["desc"]=reason
    if verdict is None:
        row["err"]="unreadable"; row["state"]=FRONTDOORW.get("state")
        if save_preview:
            try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
            except Exception: pass
        return row
    cur=FRONTDOORW.get("state") or "empty"
    if verdict=="in":
        FRONTDOORW["clearn"]=0
        if cur!="in":
            FRONTDOORW["pendn"]=FRONTDOORW.get("pendn",0)+1
            if FRONTDOORW["pendn"]>=int(cfg.get("confirm",1)):
                FRONTDOORW["state"]="in"; FRONTDOORW["since"]=time.time(); FRONTDOORW["pendn"]=0
                FRONTDOORW["note"]=reason or "A customer walked in the front door"
                try:
                    frame=_downscale_jpeg(jpeg,960)
                    with open(os.path.join(FRONTDOOR_DIR,"frontdoor_last.jpg"),"wb") as f: f.write(frame)
                    FRONTDOORW["img_at"]=int(time.time()*1000)
                    _frontdoor_log_add(frame,FRONTDOORW["note"])
                except Exception: pass
    else:
        FRONTDOORW["pendn"]=0
        if cur=="in":
            FRONTDOORW["clearn"]=FRONTDOORW.get("clearn",0)+1
            if FRONTDOORW["clearn"]>=int(cfg.get("clear_confirm",2)):
                FRONTDOORW["state"]="empty"; FRONTDOORW["clearn"]=0; FRONTDOORW["note"]=""
    row["state"]=FRONTDOORW.get("state")
    if save_preview:
        try: row["preview"]="data:image/jpeg;base64,"+base64.b64encode(_downscale_jpeg(jpeg,720)).decode()
        except Exception: pass
    return row
def _frontdoor_payload():
    cfg=_frontdoor_cfg()
    return {"on":bool(cfg.get("enabled")),"alert":FRONTDOORW.get("state")=="in",
            "note":FRONTDOORW.get("note",""),"desc":FRONTDOORW.get("note",""),"at":int(FRONTDOORW.get("img_at",0) or 0),
            "cam":cfg.get("cam",""),"popup_secs":int(cfg.get("popup_secs",15) or 0),
            "img":"/api/frontdoor_frame.jpg?ts=%d"%int(FRONTDOORW.get("img_at",0) or 0)}
def frontdoor_loop():
    while True:
        cfg=_frontdoor_cfg(); iv=max(2,int(cfg.get("interval",2) or 2))
        try:
            if not (cfg.get("enabled") and (_rotcam_cfg().get("gemini_key") or "").strip() and _frontdoor_open_now(cfg)):
                time.sleep(iv); continue
            _frontdoor_check_once()
        except Exception as e:
            print("frontdoor_loop:",str(e)[:120])
        time.sleep(iv)
@app.route("/api/frontdoor_frame.jpg")
def api_frontdoor_frame():
    pth=os.path.join(FRONTDOOR_DIR,"frontdoor_last.jpg")
    if not os.path.exists(pth): return ("no frame",404)
    return send_file(pth,mimetype="image/jpeg")
@app.route("/api/frontdoor_status")
def api_frontdoor_status():
    cfg=_frontdoor_cfg()
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled")),"cam":cfg.get("cam"),
                    "open":_frontdoor_open_now(cfg),"interval":int(cfg.get("interval",2) or 2),
                    "popup_secs":int(cfg.get("popup_secs",15) or 0),"confirm":int(cfg.get("confirm",1) or 1),
                    "start_hour":int(cfg.get("start_hour",8) or 8),"end_hour":int(cfg.get("end_hour",22) or 22),
                    "state":FRONTDOORW.get("state"),"alert":FRONTDOORW.get("state")=="in",
                    "note":FRONTDOORW.get("note",""),"desc":FRONTDOORW.get("desc",""),
                    "raw":FRONTDOORW.get("raw",""),"err":FRONTDOORW.get("err","")})
@app.route("/api/frontdoor_config",methods=["POST"])
def api_frontdoor_config():
    d=request.get_json(silent=True) or {}; cur=dict(_frontdoor_cfg())
    if "enabled" in d: cur["enabled"]=bool(d["enabled"])
    if "cam" in d: cur["cam"]=str(d["cam"] or "").strip() or cur.get("cam")
    for k2 in ("interval","confirm","clear_confirm","start_hour","end_hour","popup_secs"):
        if k2 in d:
            try: cur[k2]=int(d[k2])
            except Exception: pass
    if "prompt" in d: cur["prompt"]=str(d["prompt"] or "")
    with data_lock: db["frontdoor_watch"]=cur; save_data(db)
    return jsonify({"ok":True,"config":cur})
@app.route("/api/frontdoor_test",methods=["POST"])
def api_frontdoor_test():
    if not (_rotcam_cfg().get("gemini_key") or "").strip():
        return jsonify({"ok":False,"error":"No Gemini key configured (Rotisserie camera settings)"})
    try: row=_frontdoor_check_once(force=True,save_preview=True)
    except Exception as e: return jsonify({"ok":False,"error":str(e)[:160]})
    return jsonify({"ok":True,"row":row})
@app.route("/api/frontdoor_ack",methods=["POST"])
def api_frontdoor_ack():
    FRONTDOORW["state"]="empty"; FRONTDOORW["pendn"]=0; FRONTDOORW["clearn"]=0; FRONTDOORW["note"]=""
    return jsonify({"ok":True})
@app.route("/api/frontdoor_log")
def api_frontdoor_log():
    return jsonify({"ok":True,"log":list(db.get("frontdoor_log",[]) or [])})
@app.route("/api/frontdoor_log_frame.jpg")
def api_frontdoor_log_frame():
    ts=re.sub(r'[^0-9]','',request.args.get("ts",""))
    pth=os.path.join(_FRONTDOOR_LOG_DIR,"%s.jpg"%ts) if ts else ""
    if not pth or not os.path.exists(pth): return ("no frame",404)
    return send_file(pth,mimetype="image/jpeg")
@app.route("/api/frontdoor_log_clear",methods=["POST"])
def api_frontdoor_log_clear():
    with data_lock: db["frontdoor_log"]=[]; save_data(db)
    try:
        for fn in os.listdir(_FRONTDOOR_LOG_DIR):
            if fn.endswith(".jpg"):
                try: os.remove(os.path.join(_FRONTDOOR_LOG_DIR,fn))
                except Exception: pass
    except Exception: pass
    return jsonify({"ok":True})

# --- DEDICATED SIDE-ANGLE BENCH CAMERA (2nd Tapo) -----------------------------------
# A second camera mounted to the side keeps the unloading bench in full view wherever it
# rolls, and can see rows placed side-by-side or stacked. When configured, the bench watcher
# pulls from THIS camera (whole frame, no crop) instead of cropping the front camera.
def _bench_rtsp():
    cfg=_rotcam_cfg()
    ip=(cfg.get("bench_ip") or "").strip()
    if ip:    # structured fields take priority — password gets URL-encoded (handles special chars ffmpeg chokes on)
        user=(cfg.get("bench_user") or "").strip(); pw=(cfg.get("bench_pass") or "").strip()
        stream=(cfg.get("bench_stream") or "stream1").strip()
        auth=(urllib.parse.quote(user,safe="")+":"+urllib.parse.quote(pw,safe="")+"@") if user else ""
        return "rtsp://%s%s:554/%s"%(auth,ip,stream)
    raw=(cfg.get("bench_rtsp_url") or "").strip()
    if raw:
        try:    # re-encode the embedded login so ffmpeg parses it like VLC does (handles special chars)
            from urllib.parse import urlsplit
            p=urlsplit(raw)
            if p.hostname and p.username is not None:
                host=p.hostname+(":%d"%p.port if p.port else "")
                q=("?"+p.query) if p.query else ""
                return "rtsp://%s:%s@%s%s%s"%(urllib.parse.quote(p.username,safe=""),
                                              urllib.parse.quote(p.password or "",safe=""),host,p.path or "",q)
        except Exception: pass
        return raw
    return ""
def _bench_grab():
    import subprocess
    url=_bench_rtsp()
    if not url: return None,"No bench camera configured"
    try:
        p=subprocess.run(["ffmpeg","-rtsp_transport","tcp","-i",url,"-an","-frames:v","1","-q:v","4","-f","image2","-"],
                         capture_output=True,timeout=25)
        if p.returncode!=0 or not p.stdout:
            err=(p.stderr or b"").decode("latin1","ignore")
            hint=""
            low=err.lower()
            if "401" in err or "unauthor" in low: hint=" — 401 Unauthorized: wrong RTSP login. Set a Camera Account in the Tapo app (Settings → Advanced) and use that user/pass."
            elif "404" in err or "not found" in low: hint=" — stream path not found: try /stream2 instead of /stream1."
            elif "timed out" in low or "timeout" in low: hint=" — connection timed out."
            tail=err.strip().splitlines()[-1] if err.strip() else ""
            return None,"Couldn't read the bench camera"+hint+((" ["+tail[:120]+"]") if tail else "")
        return p.stdout,None
    except FileNotFoundError: return None,"ffmpeg is not installed."
    except Exception as e: return None,str(e)
_BENCH_DETECT_PROMPT=("This is a SIDE-ANGLE view of the wheeled stainless-steel UNLOADING BENCH in a rotisserie chicken shop, where "
                    "cooked chickens are placed after coming off the spit. The bench is ON WHEELS and may be parked in front of "
                    "the rotisserie (left), in the middle, or rolled in front of the glass warming cabinet (right) — find the flat "
                    "open stainless bench wherever it is. DETECT each individual cooked, GOLDEN/BROWN WHOLE roasted CHICKEN "
                    "resting ON TOP of the flat open bench surface — put ONE box around EACH whole chicken (not around groups). "
                    "CRITICAL: only chickens sitting DIRECTLY on the open stainless bench top. Do NOT box chickens inside or on the "
                    "HOT-HOLDING / DISPLAY / WARMER CABINET (the glass-fronted cabinet along one side, holding chickens behind "
                    "glass on wire racks) — those are display stock, ignore them entirely. Also ignore bare steel, trays, tongs, "
                    "wire frames, fryer baskets, people, and BUTTERFLIED/flattened/halved/quartered chickens — only plump WHOLE "
                    "birds. ALSO do NOT box a chicken being CUT / CARVED / PORTIONED / SERVED: if a knife, cleaver, tongs or hands "
                    "are on or over it, or it is split open / on a chopping board, IGNORE it. Return ONLY a JSON array, one object "
                    "per whole chicken, each as {\"box_2d\":[ymin,xmin,ymax,xmax]} with integer coordinates normalised 0-1000 "
                    "(origin top-left). If there are no whole chickens on the open bench, return [].")
# ── Editable AI prompts: the owner can edit the AI's instructions in Settings (the simple way to correct it).
#    Custom text lives in rotcam_config['prompts'][key]; falls back to the built-in default when blank. ──
_ROT_PROMPT_DEFAULTS={
    "doneness":_ROT_DONE_PROMPT,       # reads each shelf: empty / raw / almost / ready / overdone (when doneness is ON)
    "occupancy":_ROT_BOX_PROMPT,       # reads each shelf: loaded or empty (when doneness is OFF)
    "whole":_ROT_PROMPT,               # whole-oven fallback (if the per-shelf crop can't be built)
    "bench":_BENCH_DETECT_PROMPT,      # side bench camera: box each cooked chicken that landed
    "bench_count":_BENCH_PROMPT,       # front-cam bench crop: how many cooked rows (older path)
}
_ROT_PROMPT_LABELS={
    "doneness":"Shelf read + doneness (the main one)","occupancy":"Shelf read — loaded/empty only",
    "whole":"Whole-oven fallback","bench":"Bench camera — detect cooked chickens","bench_count":"Bench count (older)",
}
def _rot_prompt(key):
    cust=(_rotcam_cfg().get("prompts") or {}).get(key)
    if isinstance(cust,str) and cust.strip(): return cust
    if key=="occupancy":   # back-compat with the old single custom-prompt field
        old=_rotcam_cfg().get("prompt")
        if isinstance(old,str) and old.strip(): return old
    return _ROT_PROMPT_DEFAULTS.get(key,"")

_BENCH_ZONE=(0.08,0.15,0.53,0.96)   # x1,y1,x2,y2 fraction — the unloading bench area on the LEFT (cuts off before the warmer cabinet on the right). Tunable via rotcam_config['bench_zone'].
def _bench_zone():
    z=_rotcam_cfg().get("bench_zone")
    if isinstance(z,(list,tuple)) and len(z)==4:
        try:
            v=[float(x) for x in z]
            if all(0<=x<=1 for x in v) and v[0]<v[2] and v[1]<v[3]: return (v[0],v[1],v[2],v[3])
        except Exception: pass
    return _BENCH_ZONE
def _bench_annotate(jpeg,boxes):
    # draw the detection ZONE (cyan) + a green box per detected row, on the given frame
    try:
        from PIL import Image, ImageDraw; import io
        im=Image.open(io.BytesIO(jpeg)).convert("RGB"); W,H=im.size
        dr=ImageDraw.Draw(im)
        zx1,zy1,zx2,zy2=_bench_zone()
        dr.rectangle([int(W*zx1),int(H*zy1),int(W*zx2),int(H*zy2)],outline=(0,190,255),width=2)
        for i,b in enumerate(boxes,1):
            try:
                ymin,xmin,ymax,xmax=b[0],b[1],b[2],b[3]
                x1=int(min(xmin,xmax)/1000.0*W); y1=int(min(ymin,ymax)/1000.0*H)
                x2=int(max(xmin,xmax)/1000.0*W); y2=int(max(ymin,ymax)/1000.0*H)
                dr.rectangle([x1,y1,x2,y2],outline=(0,255,0),width=3)
                dr.text((x1+4,max(0,y1+3)),"chicken %d"%i,fill=(0,255,0))
            except Exception: pass
        out=io.BytesIO(); im.save(out,"JPEG",quality=82); return out.getvalue()
    except Exception:
        return jpeg
def _benchcam_count(jpeg):
    cfg=_rotcam_cfg(); key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None
    import base64 as _b
    img=_downscale_jpeg(jpeg,1100)                 # keep detail — we send only a cropped sub-region
    zx1,zy1,zx2,zy2=_bench_zone()
    crop_jpeg=img; cropped=False
    try:                                           # crop to the bench zone so the AI never sees the cabinet/counter
        from PIL import Image; import io
        full=Image.open(io.BytesIO(img)).convert("RGB"); W,H=full.size
        crop=full.crop((int(W*zx1),int(H*zy1),int(W*zx2),int(H*zy2)))
        if crop.width>760: crop=crop.resize((760,max(1,int(crop.height*760/crop.width))))
        cb=io.BytesIO(); crop.save(cb,"JPEG",quality=82); crop_jpeg=cb.getvalue(); cropped=True
    except Exception: cropped=False
    _gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip()
    gencfg={"temperature":0,"maxOutputTokens":700}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    body={"contents":[{"parts":[{"text":_rot_prompt("bench")},
          {"inline_data":{"mime_type":"image/jpeg","data":_b.b64encode(crop_jpeg).decode()}}]}],
          "generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    raw=[]
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        cand=(data.get("candidates") or [{}])[0]
        txt="".join(p.get("text","") for p in (((cand.get("content") or {}).get("parts")) or []) if isinstance(p,dict))
        if not txt: return None
        mt=re.search(r"\[.*\]",txt,re.S)
        if mt:
            for o in (json.loads(mt.group()) or []):
                bb=o.get("box_2d") if isinstance(o,dict) else (o if isinstance(o,list) else None)
                if bb and len(bb)>=4:
                    try: raw.append([float(bb[0]),float(bb[1]),float(bb[2]),float(bb[3])])
                    except Exception: pass
    except Exception:
        return None
    boxes=[]                                       # remap crop-relative coords back to the FULL frame
    for ymin,xmin,ymax,xmax in raw[:8]:
        if cropped:
            boxes.append([ (zy1+(ymin/1000.0)*(zy2-zy1))*1000, (zx1+(xmin/1000.0)*(zx2-zx1))*1000,
                           (zy1+(ymax/1000.0)*(zy2-zy1))*1000, (zx1+(xmax/1000.0)*(zx2-zx1))*1000 ])
        else:
            boxes.append([ymin,xmin,ymax,xmax])
    ROTCAM["bench_boxes"]=boxes; ROTCAM["bench_boxes_ts"]=time.time()
    annotated=_bench_annotate(img,boxes)
    ROTCAM["bench_frame"]=annotated; ROTCAM["bench_frame_ts"]=time.time()
    ROTCAM["bench_comp"]="data:image/jpeg;base64,"+_b.b64encode(annotated).decode()
    return len(boxes)
# ===================================================================================
def _rotcam_read():
    fr=ROTCAM.get("frame")                                   # reuse the live-feed frame if fresh
    if fr and (time.time()-ROTCAM.get("frame_ts",0))<8:      # (avoids a 2nd camera connection)
        jpeg=fr
    else:
        jpeg,err=_rotcam_grab()
        if err: return None,None,err
    rows,err=_rotcam_count(jpeg)
    return rows,jpeg,err
def _hm_to_min(s,d):
    try: h,m=str(s).split(":"); return int(h)*60+int(m)
    except Exception: return d

@app.route("/api/rotcam_config",methods=["POST"])
def api_rotcam_config():
    d=request.get_json(silent=True) or {}; cfg=db.get("rotcam_config",{}) or {}
    for k in ("ip","user","pass","rtsp_url","stream","gemini_key","model","prompt","active_start","active_end",
              "bench_ip","bench_user","bench_pass","bench_rtsp_url","bench_stream"):
        if k in d: cfg[k]=str(d[k]).strip()
    if "interval" in d:
        try: cfg["interval"]=max(1,int(d["interval"]))
        except Exception: pass
    if "bench_interval" in d:
        try: cfg["bench_interval"]=max(1,int(d["bench_interval"]))
        except Exception: pass
    if "box_offset" in d:
        try: cfg["box_offset"]=max(-0.3,min(0.3,float(d["box_offset"])))
        except Exception: pass
    if isinstance(d.get("boxes"),list) and len(d["boxes"])==6:
        try: cfg["boxes"]=[[max(0.0,min(1.0,float(p[0]))),max(0.0,min(1.0,float(p[1])))] for p in d["boxes"]]
        except Exception: pass
    if isinstance(d.get("box_x"),list) and len(d["box_x"])==2:
        try: cfg["box_x"]=[max(0.0,min(1.0,float(d["box_x"][0]))),max(0.0,min(1.0,float(d["box_x"][1])))]
        except Exception: pass
    if isinstance(d.get("boxes6"),list) and len(d["boxes6"])==6 and all(isinstance(r,(list,tuple)) and len(r)==4 for r in d["boxes6"]):
        try: cfg["boxes6"]=[[max(0.0,min(1.0,float(r[0]))),max(0.0,min(1.0,float(r[1]))),max(0.0,min(1.0,float(r[2]))),max(0.0,min(1.0,float(r[3])))] for r in d["boxes6"]]
        except Exception: pass
    if d.get("boxes6")=="clear": cfg.pop("boxes6",None)   # revert to legacy slider calibration
    if "box_skew" in d:
        try: cfg["box_skew"]=max(-0.3,min(0.3,float(d["box_skew"])))
        except Exception: pass
    if "bench_zone" in d and isinstance(d["bench_zone"],(list,tuple)) and len(d["bench_zone"])==4:
        try: cfg["bench_zone"]=[max(0.0,min(1.0,float(x))) for x in d["bench_zone"]]
        except Exception: pass
    for bk in ("enabled","feed_enabled","spin_enabled","doneness_enabled","bench_enabled","auto_count"):
        if bk in d: cfg[bk]=bool(d[bk])
    with data_lock: db["rotcam_config"]=cfg; save_data(db)
    return jsonify({"ok":True,"enabled":bool(cfg.get("enabled") and cfg.get("gemini_key") and _rotcam_rtsp())})

@app.route("/api/rotcam_calib",methods=["GET","POST"])
def api_rotcam_calib():
    # live frame for the calibration editor.
    #  - ?clean=1  → the bare frame, no boxes drawn (the drag-and-resize editor paints its own HTML boxes on top).
    #  - otherwise → the frame with the 6 shelf boxes drawn (used by the old slider preview / fallback).
    # POST body may carry boxes6 (6×[x1,y1,x2,y2]) to preview live edits, else legacy boxes/box_x/box_offset/box_skew.
    d=request.get_json(silent=True) or {}
    clean=(request.args.get("clean") in ("1","true","yes")) or bool(d.get("clean"))
    rects=None
    if isinstance(d.get("boxes6"),list) and len(d["boxes6"])==6:
        try: rects=[[float(r[0]),float(r[1]),float(r[2]),float(r[3])] for r in d["boxes6"]]
        except Exception: rects=None
    if rects is None and not clean:
        boxes,bx,off,skew=_rot_cal()
        if isinstance(d.get("boxes"),list) and len(d["boxes"])==6: boxes=d["boxes"]
        if isinstance(d.get("box_x"),list) and len(d["box_x"])==2: bx=d["box_x"]
        try:
            if "box_offset" in d: off=float(d["box_offset"])
            if "box_skew" in d: skew=float(d["box_skew"])
            if request.args.get("off") is not None: off=float(request.args.get("off"))   # backward compat
        except Exception: pass
        rects=[]
        for i in range(6):
            x1,y1,x2,y2=_rot_box_px(i,1,1,boxes,bx,off,skew)
            rects.append([min(x1,x2),min(y1,y2),max(x1,x2),max(y1,y2)])
    jpeg=ROTCAM.get("frame")
    if not (jpeg and (time.time()-ROTCAM.get("frame_ts",0))<8):
        jpeg,err=_rotcam_grab()
        if err or not jpeg: return Response("camera error: "+(err or "no frame"),status=502)
    try:
        from PIL import Image, ImageDraw; import io
        im=Image.open(io.BytesIO(jpeg)).convert("RGB"); W,H=im.size
        if not clean and rects:
            dr=ImageDraw.Draw(im)
            for i in range(6):
                x1,y1,x2,y2=_rot_rect_px(rects[i],W,H)
                dr.rectangle([x1,y1,x2,y2],outline=(0,255,0),width=3)
                dr.text((x1+5,y1+3),"shelf %d"%(i+1),fill=(0,255,0))
        out=io.BytesIO(); im.save(out,"JPEG",quality=80)
        return Response(out.getvalue(),mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
    except Exception as e: return Response("render error: "+str(e),status=500)

@app.route("/api/rotcam_credit_shot")
def api_rotcam_credit_shot():
    # serve a saved credit-event screenshot: /api/rotcam_credit_shot?id=<eventid>&n=boxes.jpg
    eid=re.sub(r"[^0-9]","",request.args.get("id","")); nm=re.sub(r"[^a-zA-Z0-9_.]","",request.args.get("n",""))
    if not eid or not nm or ".." in nm: return Response("bad request",status=400)
    p=os.path.join(BASE_DIR,"rotcam_credits",eid,nm)
    if not os.path.exists(p): return Response("not found",status=404)
    return send_file(p,mimetype="image/jpeg")

@app.route("/api/rotcam_trace")
def api_rotcam_trace():
    cor=db.get("rotcam_corrections",[]) or []
    sess={}                                              # AUTO-AI: persistent ordered trace frames, grouped into one session per counted row
    for f in (db.get("rotcam_auto_trace",[]) or []): sess.setdefault(f.get("eid"),[]).append(f)
    auto_sessions=[]
    for eid in sorted(sess.keys(),key=lambda x:(x or 0),reverse=True)[:20]:
        frames=sorted(sess[eid],key=lambda x:x.get("n",0))
        shelf=next((fr.get("shelves") for fr in frames),None)
        auto_sessions.append({"eid":eid,"ts":frames[0].get("ts"),"shelf":frames[0].get("decision",""),"frames":frames})
    return jsonify({"trace":(ROTCAM.get("trace") or [])[-60:],"now":int(time.time()),
                    "model":(_rotcam_cfg().get("model") or "gemini-2.5-flash"),
                    "corrections":len(cor),"corrected_ids":[c.get("id") for c in cor],
                    "auto_sessions":auto_sessions})

@app.route("/api/rotcam_corrections")
def api_rotcam_corrections():
    # the saved ground-truth labels (AI-said vs owner-truth) — for review + tuning
    return jsonify({"corrections":(db.get("rotcam_corrections",[]) or [])[-200:]})

@app.route("/api/rotcam_correct",methods=["POST"])
def api_rotcam_correct():
    # Save a human ground-truth label for a frame (the owner correcting what the AI saw). Stores the frame +
    # the full scene label + what the AI had said, into rotcam_labels/ → training data for the local model + few-shot.
    import json as _json
    d=request.get_json(silent=True) or {}
    try: tid=int(d.get("id",0))
    except Exception: tid=0
    if not tid: return jsonify({"ok":False,"error":"no frame id"})
    try:
        def _i(v):
            try: return max(0,int(v))
            except Exception: return 0
        shelves=[]
        for s in (d.get("shelves") or [])[:6]:
            shelves.append({"occ":("loaded" if (s or {}).get("occ")=="loaded" else "empty"),
                            "cooked_pct":max(0,min(100,_i((s or {}).get("cooked_pct"))))})
        tr=next((r for r in (ROTCAM.get("trace") or []) if r.get("id")==tid),None)
        af=None
        if tr is None: af=next((f for f in (db.get("rotcam_auto_trace",[]) or []) if f.get("id")==tid),None); tr=af   # correcting a persistent AUTO-trace frame
        lab={"id":tid,"ts":int(time.time()),"shelves":shelves,
             "door_open":bool(d.get("door_open")),"person":bool(d.get("person")),"glare":bool(d.get("glare")),
             "activity":str(d.get("activity") or "")[:50],"rows_off":_i(d.get("rows_off")),"rows_on":_i(d.get("rows_on")),
             "notes":str(d.get("notes") or "")[:400],
             "ai_raw":(tr or {}).get("raw",""),"ai_levels":(tr or {}).get("levels",""),"ai_done":(tr or {}).get("done","")}
        ld=os.path.join(BASE_DIR,"rotcam_labels"); os.makedirs(ld,exist_ok=True)
        img=(ROTCAM.get("trace_img") or {}).get(tid)
        if img is None and af:                                 # auto-trace image lives on disk
            p=os.path.join(BASE_DIR,"rotcam_credits",str(af.get("eid")),af.get("img",""))
            if os.path.exists(p): img=open(p,"rb").read()
        if img: open(os.path.join(ld,"%d.jpg"%tid),"wb").write(img)
        open(os.path.join(ld,"%d.json"%tid),"w",encoding="utf-8").write(_json.dumps(lab,ensure_ascii=False))
        with data_lock:
            cl=[c for c in (db.get("rotcam_corrections",[]) or []) if c.get("id")!=tid]; cl.append(lab)
            db["rotcam_corrections"]=cl[-500:]; save_data(db)
        return jsonify({"ok":True,"count":len(db.get("rotcam_corrections",[]))})
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)})

@app.route("/api/rotcam_correct_img",methods=["POST"])
def api_rotcam_correct_img():
    # Save a ground-truth label for a frame the OWNER grabbed live (uploaded JPEG, no AI prediction). Same store
    # as /api/rotcam_correct (rotcam_labels/ + db corrections) so it feeds the same training + prompt feedback loop.
    import json as _json, base64 as _b
    d=request.get_json(silent=True) or {}
    img=(d.get("img") or "")
    if not img.startswith("data:image"): return jsonify({"ok":False,"error":"no image"})
    try: raw=_b.b64decode(img.split(",",1)[1])
    except Exception: return jsonify({"ok":False,"error":"bad image"})
    if not raw or len(raw)>4*1024*1024: return jsonify({"ok":False,"error":"image empty/too big"})
    try:
        def _i(v):
            try: return max(0,int(v))
            except Exception: return 0
        with _gem_lock: tid=int(ROTCAM.get("trace_id",0))+1; ROTCAM["trace_id"]=tid
        shelves=[]
        for s in (d.get("shelves") or [])[:6]:
            shelves.append({"occ":("loaded" if (s or {}).get("occ")=="loaded" else "empty"),"cooked_pct":max(0,min(100,_i((s or {}).get("cooked_pct"))))})
        lab={"id":tid,"ts":int(time.time()),"shelves":shelves,
             "door_open":bool(d.get("door_open")),"person":bool(d.get("person")),"glare":bool(d.get("glare")),
             "activity":str(d.get("activity") or "")[:50],"rows_off":_i(d.get("rows_off")),"rows_on":_i(d.get("rows_on")),
             "notes":str(d.get("notes") or "")[:400],"ai_raw":"","ai_levels":"","ai_done":"","source":"live-capture"}
        ld=os.path.join(BASE_DIR,"rotcam_labels"); os.makedirs(ld,exist_ok=True)
        open(os.path.join(ld,"%d.jpg"%tid),"wb").write(raw)
        open(os.path.join(ld,"%d.json"%tid),"w",encoding="utf-8").write(_json.dumps(lab,ensure_ascii=False))
        with data_lock:
            cl=[c for c in (db.get("rotcam_corrections",[]) or [])]; cl.append(lab); db["rotcam_corrections"]=cl[-500:]; save_data(db)
        return jsonify({"ok":True,"count":len(db.get("rotcam_corrections",[]))})
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)})

@app.route("/api/rotcam_trace_shot")
def api_rotcam_trace_shot():
    try: i=int(re.sub(r"[^0-9]","",request.args.get("id","0")) or 0)
    except Exception: return Response("bad",status=400)
    img=(ROTCAM.get("trace_img") or {}).get(i)
    if img: return Response(img,mimetype="image/jpeg",headers={"Cache-Control":"no-store"})   # trace_id resets on restart → must not serve a stale cached frame for a reused id
    af=next((f for f in (db.get("rotcam_auto_trace",[]) or []) if f.get("id")==i),None)   # auto-trace frames persist on disk → serve those after a restart
    if af:
        p=os.path.join(BASE_DIR,"rotcam_credits",str(af.get("eid")),af.get("img",""))
        if os.path.exists(p): return send_file(p,mimetype="image/jpeg")
    return Response("not found",status=404)

@app.route("/api/rotcam_test",methods=["POST"])
def api_rotcam_test():
    rows,jpeg,err=_rotcam_read()
    out={"ok":err is None,"rows":rows,"levels":ROTCAM.get("levels","")}
    if err: out["error"]=err
    if ROTCAM.get("last_comp"): out["preview"]=ROTCAM["last_comp"]   # show the cropped per-shelf strips
    elif jpeg:
        import base64 as _b
        out["preview"]="data:image/jpeg;base64,"+_b.b64encode(jpeg).decode()
    if jpeg and not _bench_rtsp():                                    # front-crop bench read (only if no dedicated bench cam)
        try: out["bench_rows"]=_rotcam_bench_count(jpeg)
        except Exception: out["bench_rows"]=None
        if ROTCAM.get("bench_comp"): out["bench_preview"]=ROTCAM["bench_comp"]
    return jsonify(out)

@app.route("/api/benchcam_test",methods=["POST"])
def api_benchcam_test():
    if not _bench_rtsp(): return jsonify({"ok":False,"error":"No bench camera configured (add its RTSP/IP first)."})
    jpeg=ROTCAM.get("bench_live") if (ROTCAM.get("bench_live") and (time.time()-ROTCAM.get("bench_live_ts",0))<8) else None
    if jpeg is None:                                   # reuse the live-feed frame if running (Tapo = 1 connection)
        jpeg,err=_bench_grab()
        if err: return jsonify({"ok":False,"error":err})
    rows=_benchcam_count(jpeg)
    out={"ok":True,"bench_rows":rows}
    if ROTCAM.get("bench_comp"): out["preview"]=ROTCAM["bench_comp"]
    else:
        import base64 as _b; out["preview"]="data:image/jpeg;base64,"+_b.b64encode(_downscale_jpeg(jpeg,720)).decode()
    return jsonify(out)

# --- rotisserie / bench camera views. The camera auto-count is ARCHIVED (4 Dec 2026): its counting loop and the two
#     background ffmpeg pullers are no longer part of the dash, so these routes only answer with a one-off grab
#     when a camera is still set up. rotcam_config itself stays: it holds the shared Gemini key (_rotcam_cfg). ---



@app.route("/api/rotcam_frame")
def api_rotcam_frame():
    if not _rotcam_rtsp(): return Response("camera not configured",status=404)
    # no background puller any more (auto-count archived): reuse a frame grabbed in the last few seconds, else grab one now
    fr=ROTCAM.get("frame")
    if fr and (time.time()-ROTCAM.get("frame_ts",0))<8: return Response(fr,mimetype="image/jpeg",headers={"Cache-Control":"no-store"})
    jpeg,err=_rotcam_grab()
    if err or not jpeg: return Response(err or "no frame",status=503)
    ROTCAM["frame"]=jpeg; ROTCAM["frame_ts"]=time.time()
    return Response(jpeg,mimetype="image/jpeg",headers={"Cache-Control":"no-store"})

def _bench_render(jpeg,maxw=720):
    # one PIL pass: downscale + draw the zone + the latest detection boxes (for the live feed)
    try:
        from PIL import Image, ImageDraw; import io
        im=Image.open(io.BytesIO(jpeg)).convert("RGB")
        if im.width>maxw: im=im.resize((maxw,max(1,int(im.height*maxw/im.width))))
        W,H=im.size; dr=ImageDraw.Draw(im)
        zx1,zy1,zx2,zy2=_bench_zone()
        dr.rectangle([int(W*zx1),int(H*zy1),int(W*zx2),int(H*zy2)],outline=(0,190,255),width=2)
        boxes=ROTCAM.get("bench_boxes") or []
        if boxes and (time.time()-ROTCAM.get("bench_boxes_ts",0))<30:
            for i,b in enumerate(boxes,1):
                try:
                    ymin,xmin,ymax,xmax=b[0],b[1],b[2],b[3]
                    x1=int(min(xmin,xmax)/1000.0*W); y1=int(min(ymin,ymax)/1000.0*H)
                    x2=int(max(xmin,xmax)/1000.0*W); y2=int(max(ymin,ymax)/1000.0*H)
                    dr.rectangle([x1,y1,x2,y2],outline=(0,255,0),width=3)
                    dr.text((x1+4,max(0,y1+3)),"chicken %d"%i,fill=(0,255,0))
                except Exception: pass
        out=io.BytesIO(); im.save(out,"JPEG",quality=72); return out.getvalue()
    except Exception:
        return jpeg

@app.route("/api/benchcam_frame")
def api_benchcam_frame():
    if not _bench_rtsp(): return Response("bench camera not configured",status=404)
    jpeg,err=_bench_grab()                                        # one-off grab (the background bench streamer is archived)
    if err: return Response(err,status=503)
    return Response(_bench_render(jpeg),mimetype="image/jpeg",headers={"Cache-Control":"no-store"})

@app.route("/api/mcp",methods=["POST"])
def api_mcp():
    if not _books_ok(): return Response('{"errors":[{"detail":"locked"}]}',status=401,mimetype="application/json")
    d=request.get_json(silent=True) or {}
    name=str(d.get("name","")); args=d.get("args",{}) or {}
    if name.endswith("make_api_request"): return jsonify(_square_proxy(args))
    g=db.get("google_config",{}) or {}
    google_on=bool(g.get("client_id") and g.get("client_secret") and g.get("refresh_token"))
    try:
        if name.endswith("search_threads"):    return jsonify(_gmail_search(args) if google_on else _GOOGLE_EMPTY["search_threads"])
        if name.endswith("get_thread"):        return jsonify(_gmail_thread(args) if google_on else _GOOGLE_EMPTY["get_thread"])
        if name.endswith("search_files"):      return jsonify(_drive_search(args) if google_on else _GOOGLE_EMPTY["search_files"])
        if name.endswith("read_file_content"): return jsonify(_drive_read(args) if google_on else _GOOGLE_EMPTY["read_file_content"])
    except Exception as e:
        return jsonify({"errors":[{"detail":str(e)}]})
    return jsonify({})

ALARM_SILENCE_TS=0   # latest silence time (kept for backward-compat with older clients)
ALARM_SILENCES=[]    # recent [{ts,key}] events — other screens replay each new one so silencing ONE alarm type
_silence_lock=threading.Lock()   #   silences just THAT type everywhere (key="" means a full silence-all)
@app.route("/api/silence",methods=["POST"])
def api_silence():
    global ALARM_SILENCE_TS
    key=str((request.get_json(silent=True) or {}).get("key","") or "")[:24]
    now=int(time.time()*1000)
    with _silence_lock:
        ALARM_SILENCE_TS=now
        ALARM_SILENCES.append({"ts":now,"key":key})
        del ALARM_SILENCES[:-20]                     # keep only the most recent handful
    return jsonify({"ok":True,"ts":now})
_UI_VER={"tag":"","mtime":0.0,"checked":0.0}
def _ui_ver():
    # a tag that changes whenever dashboard_ui.html is redeployed, so open screens can reload themselves
    # on a FRONTEND-only update (the server doesn't restart for those, so boot id alone misses them).
    try:
        now=time.time()
        if now-_UI_VER["checked"]>3:                      # stat at most every 3s
            _UI_VER["checked"]=now
            m=os.path.getmtime(os.path.join(BASE_DIR,"dashboard_ui.html"))
            if m!=_UI_VER["mtime"]:
                _UI_VER["mtime"]=m; _UI_VER["tag"]=str(int(m))
    except Exception: pass
    return _UI_VER["tag"]

@app.route("/api/daily_log")
def api_daily_log():
    """One day of the permanent logs: checklist ticks (photo updates merged in), row pulls, cooked temps."""
    day=(request.args.get("date") or datetime.now().strftime("%Y-%m-%d")).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$",day): return jsonify({"ok":False,"error":"bad date"})
    ck=[]; idx={}
    for e in _read_day("checklist",day):
        if e.get("photo_update"):
            if e.get("ts") in idx: idx[e["ts"]]["photo"]=e.get("photo")
            continue
        idx[e.get("ts")]=e; ck.append(e)
    days=set()
    for k in ("checklist","pulls","cooks"):
        try: days|={f[:10] for f in os.listdir(os.path.join(LOGS_DIR,k)) if f.endswith(".jsonl")}
        except Exception: pass
    return jsonify({"ok":True,"date":day,"checklist":ck,"pulls":_read_day("pulls",day),"cooks":_read_day("cooks",day),"days":sorted(days)})

@app.route("/api/cook_guide")
def api_cook_guide():
    _CG_CACHE["t"]=0
    return jsonify(_cook_guide_payload())
@app.route("/api/cook_guide_rebuild",methods=["POST"])
def api_cook_guide_rebuild():
    try: r=cook_guide_build()
    except Exception as e: r={"ok":False,"error":str(e)}
    _CG_CACHE["t"]=0
    return jsonify(r)

@app.route("/temps")
def temps():
    _now=time.time()
    with probe_lock: t=dict(probe_temps)
    with state_lock:
        s={}
        for k,v in probe_state.items():
            item={kk:vv for kk,vv in v.items() if kk!="removal_timer"}
            _lca=v.get("last_change_at") or 0
            _sb_secs=settings.get("standby_after_secs",60) or 60
            if settings.get("standby_steady",True) and t.get(k) is not None and _lca and (_now-_lca)>_sb_secs:
                # reading held steady this long → standby (docked / holding / not an active cook).
                # KEEP the temp visible (old code blanked it, which hid working probes) and just flag it.
                item["status"]="standby"
            s[k]=item
    return Response(json.dumps({"probes":t,"states":s,"eta":{p:_probe_eta(p) for p in probe_state},"names":probe_names,"status":_probe_link()["message"],"connected":_probe_link()["connected"],"settings":settings,"timer_triggers":dict(timer_triggers),"timers":timers_snapshot(),"batch_log":batch_day_log(),"reminder_acks":_reminder_acks_today(),"popup_acks":_popup_acks(),"wait":{"orders":[],"alarm":False,"enabled":False},"drop_times":{"bbq":avg_cook_time("bbq",settings["bbq_drop_minutes"]),"fried":avg_cook_time("fried",settings["fried_drop_minutes"])},"rot":rot_state(),"fry":fry_state(),"alarm_silence_ts":ALARM_SILENCE_TS,"alarm_silences":list(ALARM_SILENCES),"boot":SERVER_BOOT_ID,"ui_ver":_ui_ver(),"rfx_saver":_rfx_saver(),"rfx_sensors":(dict(RFX_SENSORS) if _probe_source()=="rfx" else {}),
"rfx_battery":(dict(RFX_BATTERY) if _probe_source()=="rfx" else {}),
"rfx_age":({p:int(_now-ts) for p,ts in RFX_SEEN.items()} if _probe_source()=="rfx" else {}),
"rfx_charging":({p:True for p,c in RFX_CHARGING.items() if c} if _probe_source()=="rfx" else {}),
"rfx_dock":({"pids":DOCK_SEEN["pids"],"age":(int(_now-DOCK_SEEN["at"]) if DOCK_SEEN["at"] else None)} if _probe_source()=="rfx" else {}),
"rfx_state":({p:_rfx_probe_state(p,_now) for p in (1,2,3,4) if str(p) in ((db.get("thermoworks") or {}).get("map") or {})} if _probe_source()=="rfx" else {}),
"save_error":(SAVE_STATE["error"] if SAVE_STATE["fails"]>=2 else ""),"load_warning":LOAD_STATE["warning"],
"walkin":{"alert":bool(WALKIN.get("alert")),"since":WALKIN.get("since",0),
          "alarm":bool(_walkin_cfg().get("alarm_on")),"on":bool(_walkin_cfg().get("enabled"))},
"tables":_tables_payload(),"packev":_packev_payload(),"intables":_intables_payload(),"frontdoor":_frontdoor_payload(),"oven":_oven_payload(),"noprobe":_noprobe_payload(),"cookguide":None}),mimetype="application/json")

@app.route("/set_name",methods=["POST"])
def set_name():
    d=request.get_json(silent=True) or {};pid=int(d.get("probe_id",0))
    if 1<=pid<=4:
        probe_names[pid]=str(d.get("name",""))[:30];probe_state[pid]["printed"]=False
        with data_lock: db["probe_names"]={str(k):v for k,v in probe_names.items()};save_data(db)   # survive restarts
    return Response('{"ok":true}',mimetype="application/json")

@app.route("/set_settings",methods=["POST"])
def set_settings():
    d=request.get_json(silent=True) or {}
    for k in ["cooked_temp","almost_temp","overdone_temp","probe_count_temp","probe_pull_temp","probe_offline_mins","probe_pull_drop","probe_pull_rate","shadow_band","shadow_drop","shadow_climb","shadow_floor","probe_out_spread","probe_out_steady","probe_out_min","probe_out_max","probe_hot_c"]:
        if k in d:
            try: settings[k]=float(d[k])
            except (TypeError,ValueError): pass
    for k in ["use_by_minutes","quality_minutes","bbq_drop_minutes","fried_drop_minutes","bbq_pieces","fried_pieces","probe_confirm_secs","standby_after_secs","probe_silent_secs","probe_out_mins","probe_flat_pct"]:
        if k in d:
            try: settings[k]=int(d[k])
            except (TypeError,ValueError): pass
    if "standby_steady" in d: settings["standby_steady"]=bool(d["standby_steady"])
    if "probe_out_on" in d: settings["probe_out_on"]=bool(d["probe_out_on"])
    if "printer_ip" in d: settings["printer_ip"]=str(d["printer_ip"])
    with data_lock: db["probe_settings"]=dict(settings);save_data(db)   # survive restarts
    return Response('{"ok":true}',mimetype="application/json")

@app.route("/ack_probe",methods=["POST"])
def ack_probe():
    d=request.get_json(silent=True) or {};pid=int(d.get("probe_id",0))
    try: mins=float(d.get("mins") or 0)
    except (TypeError,ValueError): mins=0
    if 1<=pid<=4:
        with state_lock:
            probe_state[pid]["alerted"]=True
            # server-side snooze (26 Aug): carried to every screen via /temps states, so a silence
            # pressed on one device holds shop-wide for the chosen minutes (was per-device only)
            probe_state[pid]["snooze_until"]=time.time()+max(1.0,mins)*60
    return Response('{"ok":true}',mimetype="application/json")

@app.route("/reset_probe",methods=["POST"])
def reset_probe():
    d=request.get_json(silent=True) or {};pid=int(d.get("probe_id",0))
    if 1<=pid<=4:
        with state_lock:
            if probe_state[pid]["removal_timer"]: probe_state[pid]["removal_timer"].cancel()
            probe_state[pid]={"status":"idle","alerted":False,"printed":False,"peak_temp":None,"removed":False,"removal_timer":None,"cook_start":None,"cycle_min":None,"low_since_pull":None,"pull_pending_at":None,"pull_min":None,"last_val":None,"last_change_at":0.0}
        timer_triggers[pid]=False
    return Response('{"ok":true}',mimetype="application/json")

@app.route("/clear_timer_trigger",methods=["POST"])
def clear_timer_trigger():
    d=request.get_json(silent=True) or {}
    if not isinstance(d,dict): d={}
    try: pid=int(d.get("probe_id",0) or 0)
    except (TypeError,ValueError): return jsonify({"ok":False,"error":"bad probe_id"}),400
    if 1<=pid<=4: timer_triggers[pid]=False
    return Response('{"ok":true}',mimetype="application/json")

@app.route("/api/timer",methods=["POST"])
def api_timer():
    d=request.get_json(silent=True) or {}
    try: i=int(d.get("id",-1))
    except (TypeError,ValueError): i=-1
    if i<0: return jsonify({"ok":False,"error":"bad id"})
    action=str(d.get("action","")); now=time.time()
    try: val=int(d.get("value",0))
    except (TypeError,ValueError): val=0
    with data_lock:
        if i>=len(db["timers"]): return jsonify({"ok":False,"error":"bad id"})   # board may have grown/shrunk
        t=db["timers"][i]
        cur=max(0,int(round(t["end_at"]-now))) if (t.get("running") and t.get("end_at")) else int(t.get("remaining",0))
        if action=="start":
            rem=cur if cur>0 else t["total"]
            fresh=not (0<cur<t["total"])                      # a resume keeps the original start stamps
            t.update({"running":True,"expired":False,"remaining":rem,"end_at":now+rem})
            if fresh or not t.get("started_at"):
                t["started_at"]=now; t["start_temp"]=_recent_pull_temp(); t["id"]=i; t["seq"]=_batch_next_seq()
        elif action=="pause":
            t.update({"running":False,"end_at":None,"remaining":cur})
        elif action=="adjust":
            nr=max(0,cur+val); t["total"]=max(60,t["total"]+val); t["remaining"]=nr
            if t.get("running"): t["end_at"]=now+nr
            if val>0 and t.get("expired"): t["expired"]=False
        elif action in ("end","confirm"):
            if t.get("started_at"): t["id"]=i; _batch_log_add(t,now,bool(t.get("expired")))
            t.update({"running":False,"expired":False,"end_at":None,"remaining":t["total"],
                      "started_at":None,"start_temp":None,"seq":None})
            # collapse grown slots from the TAIL only — popping a middle one would renumber the
            # batches still counting down on the wall.
            tl=db["timers"]
            while len(tl)>_MIN_TIMERS:
                last=tl[-1]
                if last.get("running") or last.get("expired") or last.get("started_at"): break
                tl.pop()
        elif action=="label":
            t["label"]=str(d.get("value",""))[:40]
        elif action=="settotal":
            if val>=60 and not t.get("running"): t.update({"total":val,"remaining":val,"expired":False})
        else:
            return jsonify({"ok":False,"error":"bad action"})
        save_data(db)
    return jsonify({"ok":True})

@app.route("/test_print",methods=["POST"])
def test_print():
    d=request.get_json(silent=True) or {};pid=int(d.get("probe_id",1))
    ub=datetime.now()+timedelta(minutes=settings["use_by_minutes"])
    threading.Thread(target=print_ticket,args=(pid,probe_names.get(pid,f"Probe {pid}"),probe_temps.get(pid) or 80.0,ub),daemon=True).start()
    return Response('{"ok":true}',mimetype="application/json")

@app.route("/api/data")
def get_db():
    with data_lock: snap=dict(db)   # consistent shallow snapshot → avoids "dict changed size during iteration" 500s while a POST /api/data updates db concurrently
    # never ship secrets to the browser (Google refresh token, books password hash, session key, camera login)
    safe={k:v for k,v in snap.items() if k not in ("google_config","books_auth","_secret_key","_pin_salt","camera_config","camera_config_cl","rotcam_config","cameras","sales_stats","books_store","books_fin","thermoworks","clicksend","oven_watch","oven_log") and k not in _DATA_SKIP}
    # staff PINs never leave the server — screens get a has_pin flag and verify via /api/pin_verify
    safe["staff"]=[{k:v for k,v in st.items() if k not in ("pin","pin_hash")}|{"has_pin":bool(st.get("pin_hash") or st.get("pin"))}
                   for st in (snap.get("staff") or []) if isinstance(st,dict)]
    _cs=snap.get("clicksend") or {}   # never ship the ClickSend API key to the browser (SMS settings load via /api/comp_settings instead)
    safe["clicksend_public"]={"sms_ready":bool(_cs.get("user") and _cs.get("key")),"sender":_cs.get("sender",""),"has_media":bool(_cs.get("media_url"))}
    _tw=snap.get("thermoworks") or {}   # never ship the ThermoWorks password to the browser
    safe["thermoworks_public"]={"email":_tw.get("email",""),"source":_probe_source(),"poll_secs":_tw.get("poll_secs",20),"map":_tw.get("map") or {},"has_password":bool(_tw.get("password"))}
    safe["cameras_public"]=[]
    for c in (snap.get("cameras") or []):
        item={k:c.get(k) for k in ("id","name","ip","port","channel","enabled")}
        item["has_rtsp"]=bool((c.get("rtsp_url") or "").strip())
        safe["cameras_public"].append(item)
    cc=snap.get("camera_config") or {}
    safe["camera_enabled"]=bool(cc.get("enabled") and cc.get("ip"))   # boolean only
    safe["camera_public"]={k:cc.get(k) for k in ("ip","port","channel","url_override","enabled")}  # no user/pass
    cl=snap.get("camera_config_cl") or {}                              # separate CHECKLIST camera
    safe["camera_cl_enabled"]=bool(cl.get("enabled") and cl.get("ip"))
    safe["camera_cl_public"]={k:cl.get(k) for k in ("ip","port","channel","url_override","enabled","crop")}
    _gc=snap.get("google_config") or {}; safe["google_connected"]=bool(_gc.get("client_id") and _gc.get("client_secret") and _gc.get("refresh_token"))
    rc=snap.get("rotcam_config") or {}
    safe["rotcam_public"]={k:rc.get(k) for k in ("ip","stream","model","interval","enabled","active_start","active_end","feed_enabled","spin_enabled","doneness_enabled","bench_enabled","bench_interval","bench_ip","bench_stream","box_offset","auto_count","boxes","box_x","box_skew","boxes6")}  # no pass/key
    safe["rotcam_public"]["bench_configured"]=bool((rc.get("bench_rtsp_url") or rc.get("bench_ip") or "").strip())
    safe["rotcam_public"]["bench_user"]=rc.get("bench_user","")   # username is not secret — show it so it can be verified
    safe["rotcam_public"]["bench_has_pass"]=bool((rc.get("bench_pass") or "").strip() or (rc.get("bench_rtsp_url") or "").strip())
    safe["rotcam_has_key"]=bool((rc.get("gemini_key") or "").strip())
    # 18 Dec security check: these four were still shipped whole, so anyone on the shop Wi-Fi could read the
    # Square token, the Gmail app password, the Dialpad key and the label relay key from /api/data.
    for _k,_f in _SECRET_FIELDS.items():
        if isinstance(snap.get(_k),dict):
            safe[_k]={k:v for k,v in snap[_k].items() if k!=_f}|{"has_"+_f:bool(str(snap[_k].get(_f) or "").strip())}
    try: safe["backend_update_pending"]=os.path.exists(PENDING_FILE)
    except Exception: safe["backend_update_pending"]=False
    try:                                       # deploy-pipeline health, so a stalled auto-deploy is visible on screen
        ds={}; dsp=os.path.join(BASE_DIR,"deploy-status.json")
        if os.path.exists(dsp):
            with open(dsp,encoding="utf-8") as f: ds=json.load(f) or {}
        try: built=int(os.stat(os.path.join(BASE_DIR,"dashboard_ui.html")).st_mtime)
        except Exception: built=0
        safe["deploy_status"]={"last_run":ds.get("last_run"),"head":ds.get("head"),"head_msg":ds.get("head_msg"),"built":built,"now":int(time.time())}
    except Exception: safe["deploy_status"]={"now":int(time.time())}
    _ct=ROTCAM.get("calls_today",0); _tt=ROTCAM.get("calls_total",0)
    safe["rotcam_usage"]={"today":_ct,"cost_today":round(_ct*_GEM_COST_PER_CALL,2),"total":_tt,"cost_total":round(_tt*_GEM_COST_PER_CALL,2),"per_call":_GEM_COST_PER_CALL}
    return jsonify(safe)

_PROTECT_KEYS=("prep_presets","products","staff")   # populated lists a stale/blank tablet must never wipe wholesale
# Keys the SERVER owns. They are shipped in GET /api/data (so clients hold them) but nothing in the UI
# ever saves them back — and a client posting e.g. {"timers":[]} would kill every countdown and make
# trigger_timer_start raise inside a Timer thread, silently breaking the use-by clock after a probe pull.
_SERVER_KEYS=("device_seen","oven_k_log","noprobe","cook_guide","timers","rot_live","fry_live","cook_log","prodoff_since","prodoff_autolog",
              "prodoff_auto_lastrun","probe_settings","rotcam_credit_seq","slips_state",
              # label_printer has its own endpoint (/api/label_printer). Tablets doing a bulk
              # appData save kept pushing a STALE copy over it — twice on 7 Aug this flipped the
              # printer off relay mode and silently broke label printing mid-service.
              "label_printer",
              "foodwatch_log","cater_fired","cater_seen","cater_manual","cater_edits","cater_links","order_cart","who_log")   # written by the food watcher only; a tablet's stale copy must never put old history back
# Logs/caches no screen reads from /api/data (each has its own endpoint, or is server-only). They made up
# ~40% of the 1.2 MB every kitchen screen downloaded every 10 s (3 Dec speed-up). Not shipped any more, and a
# screen that still holds an old copy can't post it back over the server's newer one.
_DATA_SKIP=frozenset(("popup_ack","books_billcache","cook_log","rot_live","fry_live","foodwatch_log","rotcam_auto_trace","pull_log","rotcam_local_log","rotcam_visit_log",
            "sq_autocomplete_log","mod_id_map","walkin_log","pl_reports","item_costs","oven_k_log","rotcam_credit_log",
            "shadow_credit_log","order_log","rotcam_corrections","packmod_baseline","tables_log","intables_log",
            "cook_guide","cater_manual","cater_edits","cater_links","order_cart","who_log",
            "training_lists","training_people","training_ticks","training_team_cache","training_used_ids","training_log"))
_SERVER_KEYS=tuple(_SERVER_KEYS)+("role_pages",)   # only /api/role_pages (Admin PIN) may change it
_SECRET_FIELDS={"square_config":"access_token","email_config":"smtp_pass","dialpad":"api_key","label_printer":"relay_key"}   # section -> secret field never shipped to screens
_PIN_TRIES={}   # ip -> [timestamps of recent failures]
@app.route("/api/pin_verify",methods=["POST"])
def api_pin_verify():
    """The ONLY place a PIN is checked. Body {pin, roles?:[...]} → {ok, name, role}. Never returns
    the PIN back. 5 wrong tries from one address = 30s lockout, so a 4-digit PIN can't be
    brute-forced across the shop WiFi (10,000 combos would otherwise take under a minute)."""
    d=request.get_json(silent=True) or {}
    ip=request.remote_addr or "?"; now=time.time()
    tries=[t for t in _PIN_TRIES.get(ip,[]) if now-t<30]
    if len(tries)>=5:
        return jsonify({"ok":False,"error":"Too many tries — wait 30 seconds","locked":True}),429
    roles=d.get("roles") if isinstance(d.get("roles"),list) else None
    st=_pin_owner(d.get("pin"),roles)
    if not st:
        tries.append(now); _PIN_TRIES[ip]=tries
        # distinguish "wrong PIN" from "right PIN, wrong role" so the prompt can say so
        anyrole=_pin_owner(d.get("pin")) if roles else None
        if anyrole: return jsonify({"ok":False,"error":"Needs "+" / ".join(roles)+" access","role":anyrole.get("role")})
        return jsonify({"ok":False,"error":"Incorrect PIN"})
    _PIN_TRIES.pop(ip,None)
    out={"ok":True,"name":st.get("name") or "Staff","role":str(st.get("role") or ""),"id":st.get("id")}
    if d.get("phone"): out.update({"token":_who_issue(st),"hours":_WHO_HOURS})   # phone sign-in: remember who for 12 h
    return jsonify(out)

# ── PHONE SIGN-IN (Marcel 18 Dec 2026: "use a PIN to open the app version of the dash so I know who does
# what, like place orders"). A phone signs in with its staff PIN and gets a token for 12 hours; every POST
# it makes carries the token (X-Who header), and the server writes "who did what" to who_log. The shop's
# wall screens and tablets never sign in and are not affected. Tokens live in their own file, never in
# kitchen_data.json, so they never reach /api/data or a backup copy.
_WHO_FILE=os.path.join(BASE_DIR,"who_tokens.json")
_WHO_HOURS=12
_who_lock=threading.Lock()
def _who_load():
    try:
        with open(_WHO_FILE,encoding="utf-8") as f: t=json.load(f)
        return t if isinstance(t,dict) else {}
    except Exception: return {}
_WHO_TOKENS=_who_load()
def _who_save():
    try:
        tmp=_WHO_FILE+".tmp"
        with open(tmp,"w",encoding="utf-8") as f: json.dump(_WHO_TOKENS,f)
        os.replace(tmp,_WHO_FILE)
    except Exception as e: print("who save:",e)
def _who_issue(st):
    tok=_secrets.token_urlsafe(24); now=time.time()
    with _who_lock:
        for k in [k for k,v in _WHO_TOKENS.items() if (v.get("exp") or 0)<now]: _WHO_TOKENS.pop(k,None)
        _WHO_TOKENS[tok]={"name":str(st.get("name") or "Staff")[:40],"id":st.get("id"),"role":str(st.get("role") or ""),"exp":now+_WHO_HOURS*3600}
        _who_save()
    return tok
def _who_now():
    """The signed-in phone user for this request, or None (wall screens, tablets, expired token)."""
    try:
        v=_WHO_TOKENS.get(request.headers.get("X-Who") or "")
        return v if v and (v.get("exp") or 0)>time.time() else None
    except Exception: return None
@app.route("/api/who_me")
def api_who_me():
    w=_who_now()
    return jsonify({"ok":bool(w),"name":(w or {}).get("name",""),"exp":int(((w or {}).get("exp") or 0)*1000),
                    "role":_who_role(w),
                    "training":_tr_ok()})
@app.route("/api/who_signout",methods=["POST"])
def api_who_signout():
    tok=request.headers.get("X-Who") or ""
    with _who_lock:
        if _WHO_TOKENS.pop(tok,None) is not None: _who_save()
    return jsonify({"ok":True})
# what each action is called in the "Who did what" list (anything not listed is left out: polls, acks, tests)
_WHO_PATHS={"/api/product_disable":"Turned item off","/api/product_enable":"Turned item on",
    "/api/comp_send":"Sent comp voucher","/api/comp_resend":"Re-sent comp voucher","/api/comp_remove":"Removed comp voucher",
    "/api/print_labels":"Printed labels","/api/sauce_label_print":"Printed sauce labels","/api/drygoods_print":"Printed dry goods label",
    "/api/cater_label_print":"Printed catering labels","/api/recipe_tag_print":"Printed recipe tag","/api/ck_print":"Printed chicken slip",
    "/api/print_order":"Printed order","/api/cater_mark":"Marked catering order","/api/cater_unmark":"Unmarked catering order",
    "/api/cater_edit":"Edited catering order","/api/cater_done":"Catering order done","/api/cater_link":"Combined catering orders",
    "/api/order_mark":"Marked order","/api/kds_bump":"Bumped order","/api/rot_put_on":"Put chickens on","/api/rot_adjust":"Changed chicken count",
    "/api/rot_reset":"Reset chicken count","/api/fry_put_on":"Put fried on","/api/fry_adjust":"Changed fried count","/api/fry_reset":"Reset fried count",
    "/api/log_drop":"Logged a drop","/api/roster_send":"Sent roster","/api/alarm_settings":"Changed alarm settings",
    "/api/features":"Changed settings","/api/import_square_team":"Imported staff from Square","/api/drygoods_delete":"Deleted dry goods label",
    "/api/timer":"Set a timer","/api/order_cart":"Changed order cart","/api/training_save":"Training"}
_WHO_KEYS={"packdown_checks":"Checklist job","packdown_log":"","jobs_done":"Prep job done","prep_today":"Prep list","prep_scheduled":"Prep list",
    "prep_presets":"Prep presets","prep_saved_lists":"Prep lists","stock_on_hand":"Stock count","suppliers":"Suppliers","products":"Products",
    "recipes":"Recipes","staff":"Staff list","labour":"Labour","service_done":"Service check","batches":"Batches","prodoff_never":"Items settings",
    "prodoff_mutes":"Items settings","sales_target":"Sales target"}
def _who_what():
    p=request.path
    if p=="/api/data":
        b=request.get_json(silent=True) or {}
        lab=[]
        for k in b:
            x=_WHO_KEYS.get(k)
            if x and x not in lab: lab.append(x)
        return ("Changed "+", ".join(lab)) if lab else ""
    lab=_WHO_PATHS.get(p)
    if not lab: return ""
    b=request.get_json(silent=True) or {}
    det=""
    if isinstance(b,dict):
        for f in ("supplier","name","customer","item","title"):
            v=b.get(f)
            if isinstance(v,str) and v.strip(): det=v.strip()[:60]; break
    return lab+((" - "+det) if det else "")
@app.after_request
def _who_after(resp):
    try:
        if request.method!="POST" or resp.status_code>=400: return resp
        w=_who_now()
        if not w: return resp
        what=_who_what()
        if not what: return resp
        now=int(time.time()*1000)
        with data_lock:
            log=list(db.get("who_log") or [])
            last=log[-1] if log else {}
            if last.get("who")==w["name"] and last.get("what")==what and now-(last.get("ts") or 0)<60000:
                last["ts"]=now   # same thing again within a minute (a count being typed in): one line, not twenty
            else:
                log.append({"ts":now,"who":w["name"],"what":what})
            db["who_log"]=log[-3000:]; save_data(db)
    except Exception as e: print("who log:",str(e)[:120])
    return resp
@app.route("/api/who_log")
def api_who_log():
    day=(request.args.get("date") or datetime.now().strftime("%Y-%m-%d"))[:10]
    out=[]
    for e in (db.get("who_log") or []):
        try:
            t=datetime.fromtimestamp((e.get("ts") or 0)/1000)
            if t.strftime("%Y-%m-%d")==day: out.append({"ts":e.get("ts"),"at":t.strftime("%H:%M"),"who":e.get("who"),"what":e.get("what")})
        except Exception: pass
    for o in (db.get("order_log") or []):   # orders sent from any screen, with the name if a phone sent it
        if o.get("date")==day and o.get("by"):   # one line per supplier (send_orders itself is not logged above)
            out.append({"ts":o.get("ts"),"at":datetime.fromtimestamp(o["ts"]/1000).strftime("%H:%M"),"who":o["by"],"what":"Sent supplier order - "+str(o.get("supplier") or "")})
    out.sort(key=lambda x:x.get("ts") or 0,reverse=True)
    return jsonify({"ok":True,"date":day,"rows":out})

@app.route("/api/data",methods=["POST"])
def update_db():
    payload=request.get_json(silent=True) or {}
    dropped=[]
    # device_prefs arrives as the WHOLE dict from whichever screen saved last; replacing wholesale let
    # a stale copy wipe every other screen's per-screen settings (found 27 Aug: all 11 entries empty).
    # Merge per screen-name instead; names absent from the payload are KEPT (delete via /api/dev_forget).
    if isinstance(payload.get("device_prefs"),dict):
        with data_lock:
            cur=dict(db.get("device_prefs") or {})
            for name,entry in payload["device_prefs"].items():
                if isinstance(entry,dict): cur[name]=entry
            payload["device_prefs"]=cur
    for k in _SERVER_KEYS:
        if k in payload: payload.pop(k); dropped.append(k)   # server-owned: never take a client's copy
    for k in _DATA_SKIP: payload.pop(k,None)   # never sent to screens → any copy a screen has is stale
    with data_lock:
        for _k,_f in _SECRET_FIELDS.items():   # screens never hold these secrets → a blank or missing one means "keep the saved one"
            if isinstance(payload.get(_k),dict):
                row=dict(payload[_k]); row.pop("has_"+_f,None)
                if not str(row.get(_f) or "").strip():
                    old=(db.get(_k) or {}).get(_f) if isinstance(db.get(_k),dict) else None
                    if old: row[_f]=old
                    else: row.pop(_f,None)
                payload[_k]=row
    with data_lock:
        if isinstance(payload.get("staff"),list):
            # merge PIN state: browser rows never carry hashes, so keep what we have; a plaintext 'pin'
            # field on a row means "set a new PIN" → hash it now, never store or echo it raw
            have={st.get("id"):st for st in (db.get("staff") or []) if isinstance(st,dict)}
            merged=[]
            for row in payload["staff"]:
                if not isinstance(row,dict): continue
                row=dict(row); row.pop("has_pin",None)
                newpin=row.pop("pin",None)
                prev=have.get(row.get("id")) or {}
                if newpin not in (None,""): row["pin_hash"]=_pin_hash(newpin)
                elif prev.get("pin_hash"): row["pin_hash"]=prev["pin_hash"]
                merged.append(row)
            # duplicate PIN guard (the browser can no longer see PINs to check this itself)
            seen={}
            for row in merged:
                h=row.get("pin_hash")
                if not h: continue
                if h in seen:
                    return jsonify({"ok":False,"error":"That PIN is already used by "+str(seen[h])+" — pick a different one for "+str(row.get("name") or "this person")}),409
                seen[h]=row.get("name") or "another staff member"
            payload["staff"]=merged
        for k in _PROTECT_KEYS:
            # guard: a tablet that loaded an empty list (mid-refresh / stale) must not clear a populated one.
            # A real one-by-one delete never jumps a 3+ list straight to empty in a single POST.
            if isinstance(payload.get(k),list) and not payload[k] and isinstance(db.get(k),list) and len(db[k])>=3:
                payload.pop(k); dropped.append(k)
        # CONCURRENT-EDIT GUARD (14 Aug): products/suppliers arrive as the WHOLE list, so two people
        # editing at once silently overwrite each other — the owner's deletes wiped my additions and
        # my writes restored his deleted rows. A genuine edit changes one or two rows; losing several
        # AT ONCE means the sender was working from a stale copy. Reject those and say so, rather than
        # accept a destructive replace.
        for k in ("products","suppliers"):
            new=payload.get(k); cur=db.get(k)
            if not (isinstance(new,list) and isinstance(cur,list) and len(cur)>=8): continue
            cur_ids={x.get("id") for x in cur if isinstance(x,dict)}
            new_ids={x.get("id") for x in new if isinstance(x,dict)}
            lost=cur_ids-new_ids
            if len(lost)>=3:
                payload.pop(k); dropped.append("%s(stale: would drop %d)"%(k,len(lost)))
        if "packdown_log" in payload: _archive_checklist(db.get("packdown_log"),payload.get("packdown_log"))
        # PREP TICKS GUARD (10 Dec): prep_today arrives as the WHOLE list from whichever screen saved last, so a
        # screen holding an older copy (mid-restart, or it added a recurring item) wiped ticks made on another
        # screen - Marcel's oil change came un-done. Same day: a tick is only removed when the screen says so
        # (prep_undo) or the item left the list; otherwise the saved tick is kept.
        _undo=payload.pop("prep_undo",None); _ptn=payload.get("prep_today"); _ptc=db.get("prep_today")
        if isinstance(_ptn,dict) and isinstance(_ptc,dict) and _ptn.get("date") and _ptn.get("date")==_ptc.get("date"):
            _undo=set(_undo) if isinstance(_undo,list) else set()
            _nd=_ptn.get("done") if isinstance(_ptn.get("done"),dict) else {}
            _items=_ptn.get("items") or []
            for _i,_rec in (_ptc.get("done") or {}).items():
                if _i not in _nd and _i not in _undo and _i in _items: _nd[_i]=_rec
            _ptn["done"]=_nd
        db.update(payload); save_data(db)
    if dropped:
        try: app.logger.warning("api/data: ignored empty overwrite of %s (kept existing)",dropped)
        except Exception: pass
        return jsonify({"ok":True,"ignored":dropped})
    return jsonify({"ok":True})

@app.route("/api/prep_orphans")
def api_prep_orphans():
    # recovery aid: prep-item photos in task_photos with no matching prep_presets entry
    ids={(p.get("id") or "") for p in (db.get("prep_presets") or [])}
    out=[]
    try:
        for fn in os.listdir(PHOTOS_DIR):
            if not fn.startswith("prep_"): continue
            pid=os.path.splitext(fn)[0][5:]
            if pid and pid not in ids: out.append({"id":pid,"file":fn})
    except Exception as e: return jsonify({"ok":False,"error":str(e)})
    return jsonify({"ok":True,"count":len(out),"orphans":sorted(out,key=lambda x:x["file"])})

@app.route("/api/books_fin")
def api_books_fin():
    # weekly-books.html loads its financial history (Uber/DoorDash payouts, wages, income, expense history)
    # from here at runtime, so those real figures live ONLY in local kitchen_data.json — never committed to
    # the public deploy repo. Served on its own endpoint (kept OUT of /api/data) so the frequent poll stays lean.
    if not _books_ok(): return jsonify({})   # same password gate as the books page — no login, no figures
    return jsonify(db.get("books_fin") or {})

# ── PREP LABELS — renders the sticker; _print_label sends it to the label printer (Brother QL-810W by default) ──
_LBL_DOW=['Mon','Tue','Wed','Thu','Fri','Sat','Sun']; _LBL_MON=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']
def _lbl_date(dt,withtime=False):
    s="%s %d %s"%(_LBL_DOW[dt.weekday()],dt.day,_LBL_MON[dt.month-1])
    return s+(" %02d:%02d"%(dt.hour,dt.minute) if withtime else "")
def _render_label_png(item,staff,prepped_s,useby_s,seq=0,total=1,simple=False):
    from PIL import Image,ImageDraw,ImageFont
    W,H=NIIM_W,352          # compact tag — same printed size as the dry goods label (cut from 430 on 21 Oct 2026: the peel-off paper costs ~2x)
    img=Image.new("L",(W,H),255); dr=ImageDraw.Draw(img)
    def fnt(sz,bold=True):
        names=(["arialbd.ttf","Arial Bold.ttf","DejaVuSans-Bold.ttf"] if bold else ["arial.ttf","Arial.ttf","DejaVuSans.ttf"])
        for c in names:
            for p in (c,os.path.join("C:\\Windows\\Fonts",c),"/Library/Fonts/"+c,"/usr/share/fonts/truetype/dejavu/"+c):
                try: return ImageFont.truetype(p,sz)
                except Exception: pass
        return ImageFont.load_default()
    def wrap(text,font,maxw,maxlines):
        lines=[];cur=""
        for w in text.split():
            t=(cur+" "+w).strip()
            if dr.textlength(t,font=font)<=maxw: cur=t
            else:
                if cur: lines.append(cur)
                cur=w
        if cur: lines.append(cur)
        return lines[:maxlines]
    # ── "day dot" prep label, redesigned for the 50x50mm stock: big day band, large centred product name
    #    (auto-sized to fill the space, wraps up to 4 lines so nothing is cut off), prepped/by, USE BY box ──
    DOWFULL={'Mon':'MONDAY','Tue':'TUESDAY','Wed':'WEDNESDAY','Thu':'THURSDAY','Fri':'FRIDAY','Sat':'SATURDAY','Sun':'SUNDAY'}
    day=(prepped_s.split()[0] if prepped_s else ""); dayname=DOWFULL.get(day,day.upper())
    M=16
    # 1) top black day band (drives FIFO rotation) + batch badge on the right
    band_h=56; dr.rectangle([0,0,W,band_h],fill=0)
    fh=fnt(38,True); dw=dr.textlength(dayname,font=fh)
    dr.text(((W-dw)//2,band_h//2-23),dayname,font=fh,fill=255)   # day name centred in the band
    if total>1 and seq>0:
        badge="%d/%d"%(seq,total); fb=fnt(26,True); bw=dr.textlength(badge,font=fb)
        dr.text((W-M-bw,band_h//2-16),badge,font=fb,fill=255)     # batch badge stays top-right
    # 2) USE BY box — the discard deadline, boxed near the bottom. BOTTOM_SAFE keeps it off the
    # physical edge (the printer's leading/trailing margin), so the most important line never clips.
    BOTTOM_SAFE=12
    box_h=76; box_y0=H-BOTTOM_SAFE-box_h
    if simple:
        # SIMPLE label (spice mixes, sauce bases — no discard deadline): skip the USE BY box entirely
        # and let the by/prepped block anchor to the bottom; the name zone grows to fill the space.
        box_y0=H-BOTTOM_SAFE-4
    else:
        dr.rectangle([10,box_y0,W-10,box_y0+box_h],outline=0,width=5)
        box="USE BY  "+useby_s; fu=fnt(44,True)
        while dr.textlength(box,font=fu)>W-42 and fu.size>24: fu=fnt(fu.size-2,True)
        dr.text(((W-dr.textlength(box,font=fu))//2, box_y0+(box_h-fu.size)//2-5), box, font=fu, fill=0)
    # 3) PREPPED date + BY name, stacked just above the box (name big + bold)
    fsb=fnt(24,True); fs=fnt(24,False); fname=fnt(33,True)
    by_y=box_y0-10-36; pr_y=by_y-32
    dr.text((M,pr_y),"PREPPED",font=fsb,fill=0); dr.text((M+150,pr_y),prepped_s,font=fs,fill=0)
    dr.text((M,by_y+7),"BY",font=fsb,fill=0); dr.text((M+150,by_y),(staff or "-"),font=fname,fill=0)
    # 4) divider above the prepped block
    div_y=pr_y-10; dr.line([M,div_y,W-M,div_y],fill=0,width=3)
    # 5) product name — biggest font whose EVERY line fits the width AND the (now shorter) height zone;
    #    the width check (not just height) stops a long single word from spilling past the edge.
    top=band_h+8; bottom=div_y-6; zone=bottom-top; maxw=W-2*M
    up=(item or "").upper(); nwords=len(up.split())
    chosen=None
    for sz in (72,66,60,54,48,44,40,36,32,28,24):
        f=fnt(sz,True); lines=wrap(up,f,maxw,3); lh=int(sz*1.1)
        if not lines: continue
        widest=max(dr.textlength(l,font=f) for l in lines)
        if widest<=maxw and len(lines)*lh<=zone and sum(len(l.split()) for l in lines)>=nwords:
            chosen=(f,lines,lh); break
    if not chosen:
        f=fnt(24,True); lines=wrap(up,f,maxw,3); chosen=(f,lines,int(24*1.1))
    f,lines,lh=chosen
    y=top+max(0,(zone-len(lines)*lh)//2)
    for ln in lines:
        dr.text(((W-dr.textlength(ln,font=f))//2, y), ln, font=f, fill=0); y+=lh
    return img
def _render_drygoods_png(item,staff,packed_s,seq=0,total=1,banner="DRY GOODS"):
    """Dry-goods PACKAGING label — a compact tag (~25% shorter than the prep label):
    a DRY GOODS header, the contents big + centred (auto-sized to fit inside the
    border, wraps up to 3 lines), then PACKED date + BY name.  No use-by."""
    from PIL import Image,ImageDraw,ImageFont
    W,H=NIIM_W,352          # cut from 430 on 21 Oct 2026 (the peel-off paper costs ~2x)
    img=Image.new("L",(W,H),255); dr=ImageDraw.Draw(img)
    def fnt(sz,bold=True):
        names=(["arialbd.ttf","Arial Bold.ttf","DejaVuSans-Bold.ttf"] if bold else ["arial.ttf","Arial.ttf","DejaVuSans.ttf"])
        for c in names:
            for p in (c,os.path.join("C:\\Windows\\Fonts",c),"/Library/Fonts/"+c,"/usr/share/fonts/truetype/dejavu/"+c):
                try: return ImageFont.truetype(p,sz)
                except Exception: pass
        return ImageFont.load_default()
    def wrap(text,font,maxw,maxlines):
        lines=[];cur=""
        for w in text.split():
            t=(cur+" "+w).strip()
            if dr.textlength(t,font=font)<=maxw: cur=t
            else:
                if cur: lines.append(cur)
                cur=w
        if cur: lines.append(cur)
        return lines[:maxlines]
    M=18; CM=40                                  # CM = side padding for the contents (never touch the border)
    dr.rectangle([5,5,W-6,H-6],outline=0,width=4)                 # tag border
    hb=56; dr.rectangle([5,5,W-6,hb],fill=0)                      # banner header strip
    bn=((banner or "DRY GOODS").upper())
    _bavail=W-2*M-(46 if (total>1 and seq>0) else 0)             # leave room for the n/n badge
    fhd=fnt(36,True); _bsz=36
    for _s in (36,32,28,26,24,22,20,18):                      # shrink the banner so a long category still fits
        _f=fnt(_s,True)
        if dr.textlength(bn,font=_f)<=_bavail: fhd=_f; _bsz=_s; break
    else:
        fhd=fnt(18,True); _bsz=18
    hw=dr.textlength(bn,font=fhd)
    dr.text(((W-hw)//2,5+(hb-5-_bsz)//2-2),bn,font=fhd,fill=255)
    if total>1 and seq>0:
        badge="%d/%d"%(seq,total); fb=fnt(24,True); bw=dr.textlength(badge,font=fb)
        dr.text((W-M-bw,5+(hb-5-24)//2-1),badge,font=fb,fill=255)
    # contents — biggest bold font whose EVERY line fits the padded width AND the height zone
    top=hb+12; bottom=H-98; zone=bottom-top; maxw=W-2*CM
    up=(item or "").upper(); nwords=len(up.split())
    chosen=None
    for sz in (72,66,60,54,48,44,40,36,32,28,24):
        f=fnt(sz,True); lines=wrap(up,f,maxw,3); lh=int(sz*1.14)
        if not lines: continue
        widest=max(dr.textlength(l,font=f) for l in lines)
        if widest<=maxw and len(lines)*lh<=zone and sum(len(l.split()) for l in lines)>=nwords:
            chosen=(f,lines,lh); break
    if not chosen:
        f=fnt(24,True); lines=wrap(up,f,maxw,3); chosen=(f,lines,int(24*1.14))
    f,lines,lh=chosen
    y=top+max(0,(zone-len(lines)*lh)//2)
    for ln in lines:
        dr.text(((W-dr.textlength(ln,font=f))//2,y),ln,font=f,fill=0); y+=lh
    dy=H-90; dr.line([M,dy,W-M,dy],fill=0,width=3)               # divider
    fsb=fnt(26,True); fs=fnt(26,False); fname=fnt(34,True)
    dr.text((M,dy+12),"PACKED",font=fsb,fill=0); dr.text((M+160,dy+12),packed_s,font=fs,fill=0)
    dr.text((M,dy+48),"BY",font=fsb,fill=0); dr.text((M+160,dy+43),(staff or "-"),font=fname,fill=0)
    return img
def _recipe_tag_parts(r):
    """(name, yield line, ingredient lines) from a recipe's free-text body: the '- ' lines under
    INGREDIENTS, stopping at METHOD (or the first blank line after the list). No method steps."""
    lines=[l.strip() for l in (r.get("body") or "").replace("\r","").split("\n")]
    yld=""; items=[]; seen_head=False; is_new=False
    for l in lines:
        u=l.upper()
        if "NEW RECIPE" in u and not seen_head: is_new=True; continue   # '*** NEW RECIPE ***' line -> banner on the tag
        if not yld and u.startswith("YIELD"): yld=l.split(":",1)[-1].strip(); continue
        if u.startswith("INGREDIENT"): seen_head=True; continue
        if re.match(r"^(METHOD|STEPS|DIRECTIONS|INSTRUCTIONS|PROCESS)\b",u): break
        if not l:
            if items: break
            continue
        if not seen_head and not l.startswith(("-","•","*")): continue   # no heading: take bullets before METHOD
        items.append(re.sub(r"^[-•*]\s*","",l))
    return (r.get("name") or "Recipe"),yld,[i for i in items if i],is_new
def _render_recipe_png(name,yld,items,is_new=False,xl=False):
    """Small RECIPE tag — name in the black header, batch/yield line, then the ingredients only
    (2 columns once the list is long). Height follows the list so short recipes use less paper."""
    from PIL import Image,ImageDraw,ImageFont
    W=NIIM_W; M=18; GAP=18
    def fnt(sz,bold=True):
        names=(["arialbd.ttf","Arial Bold.ttf","DejaVuSans-Bold.ttf"] if bold else ["arial.ttf","Arial.ttf","DejaVuSans.ttf"])
        for c in names:
            for p in (c,os.path.join("C:\\Windows\\Fonts",c),"/Library/Fonts/"+c,"/usr/share/fonts/truetype/dejavu/"+c):
                try: return ImageFont.truetype(p,sz)
                except Exception: pass
        return ImageFont.load_default()
    scratch=ImageDraw.Draw(Image.new("L",(1,1),255))
    def wrap(text,font,maxw,maxlines):
        out=[];cur=""
        for w in text.split():
            t=(cur+" "+w).strip()
            if scratch.textlength(t,font=font)<=maxw: cur=t
            else:
                if cur: out.append(cur)
                cur=w
        if cur: out.append(cur)
        return out[:maxlines]
    items=items or ["(no ingredients listed)"]
    cols=1                                                     # one big column - easy to read (Marcel 25 Nov: text was too small)
    colw=(W-2*M-(GAP if cols==2 else 0))//cols-16              # 16 = bullet indent
    sz=58 if xl else 44                                        # xl = 'Extra large' option on the print popup
    fi=fnt(sz,True); lh=int(sz*1.22)
    blocks=[wrap(it,fi,colw,6) or [""] for it in items]
    per=(len(blocks)+cols-1)//cols
    colsets=[blocks[i*per:(i+1)*per] for i in range(cols)]
    body_h=max(sum(len(b) for b in cs)*lh+(len(cs)-1)*4 for cs in colsets if cs)
    hb=84 if xl else 72; fy=fnt(40 if xl else 34,False); ylines=wrap(yld,fy,W-2*M,3) if yld else []
    if ylines and " ".join(ylines)!=" ".join(yld.split()): ylines[-1]=ylines[-1].rsplit(" ",1)[0]+" …"   # cut-off yield: show it
    ylh=48 if xl else 41
    yh=(len(ylines)*ylh+10) if ylines else 0
    nh=48 if is_new else 0                                    # '*** NEW RECIPE ***' band under the header
    H=hb+nh+8+yh+body_h+16
    img=Image.new("L",(W,H),255); dr=ImageDraw.Draw(img)
    dr.rectangle([0,0,W,hb],fill=0)
    up=(name or "Recipe").upper()
    for s2 in ((56,) if xl else ())+(46,42,38,34,30,27,24,21,18):
        fh=fnt(s2,True)
        if dr.textlength(up,font=fh)<=W-2*M: break
    dr.text(((W-dr.textlength(up,font=fh))//2,(hb-fh.size)//2-2),up,font=fh,fill=255)
    y=hb+8
    if is_new:
        fn=fnt(32,True); t="*** NEW RECIPE ***"
        dr.rectangle([M,y-2,W-M,y+nh-8],outline=0,width=3)
        dr.text(((W-dr.textlength(t,font=fn))//2,y+(nh-8-fn.size)//2-4),t,font=fn,fill=0); y+=nh
    for yl in ylines:
        dr.text((M,y),yl,font=fy,fill=0); y+=ylh
    if ylines:
        y+=2; dr.line([M,y,W-M,y],fill=0,width=2); y+=8
    x0=M
    for cs in colsets:
        yy=y
        for b in cs:
            dr.ellipse([x0+1,yy+lh//2-7,x0+11,yy+lh//2+3],fill=0)
            for ln in b:
                dr.text((x0+16,yy),ln,font=fi,fill=0); yy+=lh
            yy+=4
        x0+=colw+16+GAP
    return img
NIIM_W=567                                         # label artwork width in dots (name kept from the retired NIIMBOT; the Brother path scales it to the 62mm tape)
ESCPOS_W=576   # 80mm thermal printable width in dots (203 dpi) — must be a multiple of 8
def _escpos_raster(img):
    """The prep label as an ESC/POS raster (GS v 0). Same artwork as the Bluetooth label, just scaled
    to the 80mm roll — so both printers produce a label staff recognise."""
    from PIL import Image
    im=img.convert("L")
    if im.width!=ESCPOS_W:
        h=max(1,int(round(im.height*ESCPOS_W/im.width)))
        im=im.resize((ESCPOS_W,h),Image.LANCZOS)
    im=im.convert("1")
    W,H=im.size; stride=(W+7)//8; px=im.load()
    data=bytearray()
    for y in range(H):
        row=bytearray(stride)
        for x in range(W):
            if not px[x,y]: row[x>>3]|=(0x80>>(x&7))    # 0 = black
        data+=row
    out=bytearray(b"\x1b@")                                          # init
    out+=b"\x1dv0\x00"+bytes([stride&0xFF,(stride>>8)&0xFF,H&0xFF,(H>>8)&0xFF])+data
    out+=b"\n\n\n"+b"\x1dVA\x05"                                     # feed + partial cut
    return bytes(out)

def _tspl_raster(img):
    """The label as TSPL — the language most LAN LABEL printers speak (vs ESC/POS receipt printers).
    Sending ESC/POS raster to a TSPL printer makes it spew the binary as text: exactly the 'long papers
    of random characters' the owner saw. TSPL bitmaps are inverted (bit 1 = white)."""
    from PIL import Image
    im=img.convert("L")
    if im.width!=ESCPOS_W:
        h=max(1,int(round(im.height*ESCPOS_W/im.width)))
        im=im.resize((ESCPOS_W,h),Image.LANCZOS)
    im=im.convert("1"); W,H=im.size; stride=W//8; px=im.load()
    data=bytearray()
    for y in range(H):
        row=bytearray([0xFF]*stride)               # start all white
        for x in range(W):
            if not px[x,y]: row[x>>3]&=~(0x80>>(x&7))   # clear bit = black
        data+=bytes(row)
    mm_h=max(20,int(H/8)+2)                        # 203 dpi ≈ 8 dots/mm
    head=("SIZE 80 mm,%d mm\r\nGAP 0 mm,0 mm\r\nDENSITY 8\r\nDIRECTION 1\r\nCLS\r\n"%mm_h).encode()
    head+=("BITMAP 0,0,%d,%d,0,"%(stride,H)).encode()
    return head+bytes(data)+b"\r\nPRINT 1\r\n"

def _render_label_thermal(item,staff,prepped_s,useby_s,seq=0,total=1,simple=False):
    """The prep label re-laid-out for the 80mm STAR sticky printer: landscape, 576 x 300 dots
    (80 x ~37mm at 203 dpi) — a short wide sticker, not the NIIMBOT's 50x50 square. Same info,
    same visual language (day band / big name / prepped-by / boxed USE BY), different shape."""
    from PIL import Image,ImageDraw,ImageFont
    W,H=576,300
    img=Image.new("L",(W,H),255); dr=ImageDraw.Draw(img)
    def fnt(sz,bold=True):
        names=(["arialbd.ttf","Arial Bold.ttf","DejaVuSans-Bold.ttf"] if bold else ["arial.ttf","Arial.ttf","DejaVuSans.ttf"])
        for c in names:
            for p in (c,os.path.join("C:\\Windows\\Fonts",c),"/Library/Fonts/"+c,"/usr/share/fonts/truetype/dejavu/"+c):
                try: return ImageFont.truetype(p,sz)
                except Exception: pass
        return ImageFont.load_default()
    def wrap(text,font,maxw,maxlines):
        lines=[];cur=""
        for w in text.split():
            t=(cur+" "+w).strip()
            if dr.textlength(t,font=font)<=maxw: cur=t
            else:
                if cur: lines.append(cur)
                cur=w
        if cur: lines.append(cur)
        return lines[:maxlines]
    DOWFULL={'Mon':'MONDAY','Tue':'TUESDAY','Wed':'WEDNESDAY','Thu':'THURSDAY','Fri':'FRIDAY','Sat':'SATURDAY','Sun':'SUNDAY'}
    day=(prepped_s.split()[0] if prepped_s else ""); dayname=DOWFULL.get(day,day.upper())
    band=52; dr.rectangle([0,0,W,band],fill=0)
    fh=fnt(34,True); dr.text((10,band//2-21),dayname,font=fh,fill=255)
    if total>1 and seq>0:
        badge="%d/%d"%(seq,total); bw=dr.textlength(badge,font=fh)
        dr.text((W-10-bw,band//2-21),badge,font=fh,fill=255)
    # bottom row: PREPPED/BY on the left, boxed USE BY on the right
    box_w=252; box_h=66; box_y=H-8-box_h
    if not simple:
        dr.rectangle([W-8-box_w,box_y,W-8,box_y+box_h],outline=0,width=4)
        ub="USE BY "+useby_s; fu=fnt(30,True)
        while dr.textlength(ub,font=fu)>box_w-16 and fu.size>16: fu=fnt(fu.size-2,True)
        dr.text((W-8-box_w+(box_w-dr.textlength(ub,font=fu))//2, box_y+(box_h-fu.size)//2-3), ub, font=fu, fill=0)
    fsb=fnt(20,True); fs=fnt(20,False); fname=fnt(28,True)
    dr.text((10,box_y+2),"PREPPED",font=fsb,fill=0); dr.text((116,box_y+2),prepped_s,font=fs,fill=0)
    dr.text((10,box_y+34),"BY",font=fsb,fill=0); dr.text((116,box_y+30),(staff or "-"),font=fname,fill=0)
    # product name fills the middle band, auto-sized, up to 2 lines
    top=band+8; bottom=box_y-8; zone=bottom-top
    up=(item or "").upper(); nwords=len(up.split())
    f=fnt(60,True); lines=wrap(up,f,W-24,2); lh=int(60*1.1)
    for sz in (60,52,46,40,34,30,26,22):
        f=fnt(sz,True); lines=wrap(up,f,W-24,2); lh=int(sz*1.1)
        if len(lines)*lh<=zone and sum(len(l.split()) for l in lines)>=nwords: break
    y=top+max(0,(zone-len(lines)*lh)//2)
    for ln in lines:
        dr.text(((W-dr.textlength(ln,font=f))//2, y), ln, font=f, fill=0); y+=lh
    return img

def _star_raster(img):
    """The label in Star Graphic Mode raster — what the Star TSP100 family actually speaks (the LAN
    label printer is a Star TSP100 SK, linerless sticky). Star printers treat ESC/POS and TSPL as
    literal text, which is why those formats printed pages of random characters. Byte sequence taken
    from the StarTSPImage reference implementation: ESC*rA (enter raster), ESC*rP0 (continuous),
    'b' + len + 72-byte line each row (bit 1 = black), ESC*rB (quit; printer feeds + cuts on EOT)."""
    from PIL import Image, ImageOps
    stride=72; W=stride*8                                  # 576 dots across the 80mm head
    im=img.convert("L")
    if im.width!=W:
        im=im.resize((W,max(1,int(round(im.height*W/im.width)))),Image.LANCZOS)
    im=ImageOps.invert(im).convert("1")                    # invert first → set bit = print black
    data=im.tobytes()
    out=bytearray(b"\x1b*rA"+b"\x1b*rP0\x00")
    for y in range(im.height):
        out+=b"b"+bytes([stride,0])+data[y*stride:(y+1)*stride]
    out+=b"\x1b*rB"
    return bytes(out)

_LAST_PRINT_ERR=""   # why the most recent label print failed — surfaced in the print response
def _label_cfg(): return db.get("label_printer") or {}
def _label_mode():
    """Which label printer is in use: 'brother' (QL-810W over WiFi, the default), 'relay' (another dash on the
    LAN prints it) or 'network' (80mm thermal). The NIIMBOT Bluetooth printer is retired (4 Dec 2026): an old
    saved 'niimbot' mode, a blank or anything unknown all mean the Brother."""
    m=_label_cfg().get("mode")
    return m if m in ("network","relay","brother") else "brother"
def _network_label_print(img,qty=1,ip=None,port=None,fmt=None):
    """Print the label to the 80mm NETWORK thermal printer. No Bluetooth involved: no pairing, no radio
    contention, no single-connection limit."""
    import socket
    cfg=_label_cfg()
    ip=(ip or cfg.get("ip") or "").strip()
    port=int(port or cfg.get("port") or PRINTER_PORT)
    if not ip: return False,"No network label printer IP set"
    fmt=(fmt or cfg.get("format") or "escpos").strip().lower()
    try: payload=_star_raster(img) if fmt=="star" else (_tspl_raster(img) if fmt=="tspl" else _escpos_raster(img))
    except Exception as e: return False,"render failed: %s"%e
    try:
        for _ in range(max(1,int(qty))):
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sk:
                sk.settimeout(8); sk.connect((ip,port)); sk.sendall(payload)
                try:                                   # let the printer finish taking the data before we
                    sk.shutdown(socket.SHUT_WR)        # hang up — closing straight after sendall lost the
                    sk.settimeout(4)                   # tail of the raster (only the top band printed)
                    while sk.recv(4096): pass
                except Exception: pass
        return True,""
    except Exception as e:
        return False,str(e)[:160]

def _relay_label_print(img,qty=1):
    """Hand the rendered label to ANOTHER dash on the LAN and let that one print it on its own label
    printer (its /api/label_relay). Used when this machine can't reach the printer itself."""
    cfg=_label_cfg(); url=(cfg.get("relay_url") or "").strip()
    if not url: return False,"No label relay set — point it at the dash that has the label printer"
    if not url.lower().startswith(("http://","https://")): url="http://"+url
    url=url.rstrip("/")
    if not url.endswith("/api/label_relay"): url+="/api/label_relay"
    import io as _io
    buf=_io.BytesIO(); img.save(buf,format="PNG")
    hdr={"Content-Type":"image/png"}
    key=(cfg.get("relay_key") or "").strip()
    if key: hdr["X-Label-Key"]=key
    try:
        req=urllib.request.Request("%s?qty=%d"%(url,max(1,int(qty))),data=buf.getvalue(),headers=hdr)
        with urllib.request.urlopen(req,timeout=45,context=SSL_CTX) as r:
            res=json.loads((r.read().decode() or "{}"))
        return (True,None) if res.get("ok") else (False,(res.get("error") or "the relay refused it"))
    except Exception as e:
        return False,"can't reach the label relay: %s"%str(e)[:110]

def _print_label(img,qty=1):
    """Send a rendered label to whichever printer is selected (see _label_mode): the Brother QL over WiFi,
    the LAN relay, or the 80mm network printer."""
    global _LAST_PRINT_ERR
    _LAST_PRINT_ERR=""
    m=_label_mode()
    ok,err=(_network_label_print if m=="network" else (_relay_label_print if m=="relay" else _brother_label_print))(img,qty)
    if not ok: _LAST_PRINT_ERR=str(err or "")
    return ok

@app.route("/api/label_preview")
def api_label_preview():
    # The EXACT image the printer is sent, rendered on demand so the prep popup can show the real
    # label instead of an HTML lookalike. Renders copy 1 of the batch (so the "1/4" corner is honest).
    item=str(request.args.get("item","")).strip()[:60]; staff=str(request.args.get("staff","")).strip()[:30]
    try: shelf=float(request.args.get("shelf_days",0) or 0)
    except (TypeError,ValueError): shelf=0.0
    try: qty=max(1,min(50,int(request.args.get("qty",1))))
    except (TypeError,ValueError): qty=1
    if not item: return ("no item",400)
    now=datetime.now()
    simple=str(request.args.get("simple","")).lower() in ("1","true")
    useby_s="" if simple else (_lbl_date(now+timedelta(days=shelf),withtime=(0<shelf<1)) if shelf>0 else "-")
    img=_render_label_png(item,staff,_lbl_date(now,withtime=True),useby_s,1 if qty>1 else 0,qty,simple=simple)
    if img is None: return ("Pillow not installed on the server",500)
    import io as _io
    buf=_io.BytesIO(); img.save(buf,format="PNG")
    return Response(buf.getvalue(),mimetype="image/png",headers={"Cache-Control":"no-store"})


# ── BROTHER QL-810W (WiFi, 62mm continuous roll) — 9 Sep. Raster job built by brother_ql.py (pure
#    Python + Pillow, self-tested) and sent to the printer's raw port 9100. Retires the Surface from the
#    label path: no Bluetooth, no relay machine. The label PNG (567 wide, NIIMBOT size) is scaled to the
#    696-dot printable width, so it comes out ~62 x 61 mm. Lazy import: the module arrives with the same
#    self-update, and a missing module is a clear note, not a crash. ──
def _brother_mod():
    try:
        import brother_ql as _bq
        return _bq
    except Exception as e:
        raise RuntimeError("brother_ql module not available on this server yet (%s)"%str(e)[:80])
def _brother_prep(img):
    from PIL import Image
    im=img.convert("L") if img.mode!="L" else img
    # The QL-810W places a raster at one edge of the tape, not centred, so a bare
    # 696-dot (printable) image prints shifted with a white strip down one side.
    # Pad to the FULL 62mm media width (732 dots @300dpi) with the content centred
    # so it comes out centred on the tape.  696 content + 18-dot margins = 732.
    # Also pad the FEED direction (top+bottom): the QL-810W has a ~3mm unprintable
    # leading/trailing margin, so content at y=0 gets its top clipped.  FEED dots
    # of white clear of both edges keeps the day band + USE BY box fully printed.
    CW=696; FW=732; FEED=40
    H=max(1,int(round(im.height*CW/float(im.width))))
    content=im.resize((CW,H),Image.LANCZOS)
    canvas=Image.new("L",(FW,H+2*FEED),255)
    canvas.paste(content,((FW-CW)//2,FEED))
    return canvas
def _brother_label_print(img,qty=1,ip=None,port=None):
    cfg=_label_cfg(); ip=(ip or cfg.get("brother_ip") or "").strip()
    if not ip: return False,"No Brother printer IP set (Settings → Find Brother)"
    try: bq=_brother_mod()
    except Exception as e: return False,str(e)
    # QL-810W: the raw-raster port-9100 path is REJECTED by this printer's
    # firmware (red "other-error" latch even for a job byte-identical to the
    # proven brother_ql library, in Raster command mode, correct media). Its
    # NATIVE AirPrint/IPP path (image/urf) prints cleanly — verified 9 Sep 2026
    # (printer reports job-completed-successfully). See brother_ql.py.
    try: doc=bq.encode_urf(_brother_prep(img),dpi=300)
    except Exception as e: return False,"encode failed: %s"%str(e)[:120]
    last=None
    for _ in range(max(1,int(qty))):
        # ipp_print_wait waits for the printer to be free + retries on BUSY, so batch
        # copies (api_print_labels calls this once per copy) serialise instead of the
        # printer dropping every job after the first (it rejects a 2nd job while busy).
        try: r=bq.ipp_print_wait(ip,doc,timeout=30)
        except Exception as e: last="print failed: %s"%str(e)[:120]; break
        if not r.get("ok"): last="printer rejected job (IPP status 0x%04x)"%int(r.get("status",-1)); break
    return (last is None),(last or "")

@app.route("/api/brother_find",methods=["POST"])
def api_brother_find():
    """Scan the shop LAN for anything answering on port 9100 (the QL-810W's raw print port)."""
    try: bq=_brother_mod()
    except Exception as e: return jsonify({"ok":False,"error":str(e),"found":[]})
    prefix=(request.get_json(silent=True) or {}).get("prefix") or "192.168.0."
    try: found=bq.find_printers(prefix=prefix,ports=(9100,),timeout=0.5)
    except Exception as e: return jsonify({"ok":False,"error":str(e)[:120],"found":[]})
    # tell the known LAN receipt printer apart from a new Brother by asking each for a status block
    out=[]
    for ipx in found:
        st={}
        try: st=bq.printer_status(ipx,timeout=3) or {}
        except Exception: pass
        out.append({"ip":ipx,"brother":bool(st.get("ok")),"model":st.get("model",""),"media":st.get("media_type","")})
    order=sorted(out,key=lambda x:(not x["brother"],x["ip"]))
    return jsonify({"ok":True,"found":[x["ip"] for x in order],"detail":order})

@app.route("/api/brother_test",methods=["POST"])
def api_brother_test():
    """Print a real sample label on the Brother, and report what the printer says about itself."""
    d=request.get_json(silent=True) or {}
    ip=(d.get("ip") or _label_cfg().get("brother_ip") or "").strip()
    if not ip: return jsonify({"ok":False,"error":"Enter the Brother printer IP first (tap Find Brother)."})
    now=datetime.now()
    try: img=_render_label_png("Test Label","Dashboard",_lbl_date(now,withtime=True),_lbl_date(now+timedelta(days=2)))
    except Exception as e: return jsonify({"ok":False,"error":"render failed: %s"%str(e)[:120]})
    status=""
    try:
        st=_brother_mod().printer_status(ip,timeout=4) or {}
        if st.get("ok"): status="%s · %s %s"%(st.get("model") or "Brother",st.get("media_type") or "",("%smm"%st.get("media_width")) if st.get("media_width") else "")
        elif st.get("error"): status="no status reply (%s)"%st["error"]
    except Exception: pass
    ok,err=_brother_label_print(img,1,ip=ip)
    try:
        with data_lock: db.setdefault("label_printer",{})["brother_ip"]=ip; save_data(db)
    except Exception: pass
    return jsonify({"ok":bool(ok),"error":err,"ip":ip,"status":status.strip()})

@app.route("/api/label_printer",methods=["GET","POST"])
def api_label_printer():
    """Which printer prep labels go to: the Brother QL (default), the LAN relay, or the 80mm network thermal printer."""
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        with data_lock:
            c=dict(db.get("label_printer") or {})
            if "mode" in d: c["mode"]=d.get("mode") if d.get("mode") in ("network","relay","brother") else "brother"
            if "brother_ip" in d: c["brother_ip"]=re.sub(r"[^0-9a-zA-Z.\-:]","",str(d.get("brother_ip") or ""))[:60]
            if "relay_url" in d: c["relay_url"]=str(d.get("relay_url") or "").strip()[:200]
            if "relay_key" in d: c["relay_key"]=str(d.get("relay_key") or "").strip()[:80]
            if "ip" in d: c["ip"]=re.sub(r"[^0-9a-zA-Z.\-:]","",str(d.get("ip") or ""))[:60]
            if "port" in d:
                try: c["port"]=max(1,min(65535,int(d.get("port") or PRINTER_PORT)))
                except (TypeError,ValueError): pass
            if "format" in d: c["format"]=d.get("format") if d.get("format") in ("tspl","star","escpos") else "escpos"
            db["label_printer"]=c; save_data(db)
    c=_label_cfg()
    return jsonify({"ok":True,"mode":_label_mode(),"ip":c.get("ip",""),
                    "port":c.get("port") or PRINTER_PORT,"format":c.get("format") or "escpos",
                    "relay_url":c.get("relay_url",""),"relay_key":c.get("relay_key",""),"brother_ip":c.get("brother_ip","")})

@app.route("/api/label_relay",methods=["POST"])
def api_label_relay():
    """Print a label another dash rendered, on THIS machine's own label printer (the Brother QL, or the
    80mm network printer when that is the mode here). Never passes it on to another relay.
    Body = raw PNG, ?qty=N. LAN-only by design; set label_printer.relay_key on BOTH ends to lock it."""
    cfg=_label_cfg(); key=(cfg.get("relay_key") or "").strip()
    if key and request.headers.get("X-Label-Key","")!=key:
        return jsonify({"ok":False,"error":"bad relay key"}),403
    data=request.get_data() or b""
    if not data: return jsonify({"ok":False,"error":"no image sent"})
    try: qty=max(1,min(50,int(request.args.get("qty") or 1)))
    except (TypeError,ValueError): qty=1
    try:
        from PIL import Image; import io
        img=Image.open(io.BytesIO(data)); img.load()
    except Exception as e:
        return jsonify({"ok":False,"error":"unreadable image: %s"%str(e)[:80]})
    try:
        ok,err=(_network_label_print if _label_mode()=="network" else _brother_label_print)(img,qty)
        return jsonify({"ok":bool(ok),"error":None if ok else (str(err or "")[:160] or "the label printer didn't take it")})
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)[:140]})

@app.route("/api/label_printer_test",methods=["POST"])
def api_label_printer_test():
    """Print a real sample label to the NETWORK printer, so it can be proven without touching Bluetooth."""
    d=request.get_json(silent=True) or {}
    ip=(d.get("ip") or _label_cfg().get("ip") or "").strip()
    if not ip: return jsonify({"ok":False,"error":"Enter the printer's IP first."})
    now=datetime.now()
    img=_render_label_thermal("Test Label","Dashboard",_lbl_date(now,withtime=True),
                              _lbl_date(now+timedelta(days=2)))
    ok,err=_network_label_print(img,1,ip=ip,port=d.get("port"),fmt=d.get("format"))
    return jsonify({"ok":bool(ok),"error":err,"ip":ip})

@app.route("/api/print_labels",methods=["POST"])
def api_print_labels():
    d=request.get_json(silent=True) or {}
    item=str(d.get("item","")).strip()[:60]; staff=str(d.get("staff","")).strip()[:30]
    try: shelf=float(d.get("shelf_days",0) or 0)
    except (TypeError,ValueError): shelf=0.0
    try: qty=max(1,min(50,int(d.get("qty",1))))
    except (TypeError,ValueError): qty=1
    simple=bool(d.get("simple"))
    if not item: return jsonify({"ok":False,"error":"no item chosen"})
    now=datetime.now()
    useby_s=_lbl_date(now+timedelta(days=shelf),withtime=(0<shelf<1)) if shelf>0 else "-"
    prepped_s=_lbl_date(now,withtime=True)
    printed=0; note=""; first_img=None
    try:
        for i in range(qty):
            # each copy in a batch gets its own "1/4", "2/4"… so staff can see none went missing
            _render=(_render_label_thermal if _label_mode()=="network" else _render_label_png)
            img=_render(item,staff,prepped_s,useby_s,seq=i+1,total=qty,simple=simple)
            if first_img is None: first_img=img
            try:
                if _print_label(img,1): printed+=1      # routes to the Brother, the relay or the 80mm network printer
            except Exception as e: note="printer error: %s"%e; break
    except Exception as e: return jsonify({"ok":False,"error":"render: %s"%e})
    try:
        base=os.path.join(BASE_DIR,"labels"); os.makedirs(base,exist_ok=True)
        if first_img is not None: first_img.save(os.path.join(base,"last_label.png"))
    except Exception: pass
    if not printed and not note:
        # say what ACTUALLY failed — the old blanket "not paired" message pointed at Bluetooth even
        # when the real fault was the relay machine being off (cost an hour on 21 Aug)
        _m=_label_mode(); _why=(" — "+_LAST_PRINT_ERR) if _LAST_PRINT_ERR else ""
        if _m=="relay": note="Label relay didn't print%s. Is the relay machine switched on? Label saved (labels/last_label.png)."%_why
        elif _m=="network": note="Network printer didn't print%s. Label saved (labels/last_label.png)."%_why
        else: note="Brother QL-810W didn't print%s. Is it on and joined to the shop WiFi (Settings → Find Brother)? Label saved (labels/last_label.png)."%_why
    return jsonify({"ok":True,"printed":bool(printed),"printed_count":printed,"qty":qty,"note":note})

# ── DRY GOODS PACKAGING LABELS — compact tag (contents / packed date / by), saved for easy re-print ──
# ===== SAUCE BOTTLE LABELS (Marcel 31 Oct 2026) =====================================================
# Burger-station squeeze bottles look alike, so the LABEL is how staff tell them apart. Black-only Brother
# tape → each sauce gets its own big badge letter + its own border pattern (Vegan House is inverted, white on
# black). Sauce name is the big thing; who printed it + the date ride small along the bottom.
# 62 x 43 mm (Marcel 31 Oct: 30% smaller than the first 90x62): text runs ACROSS the tape, so no tape is wasted.
# Drawn at 1000x696 then scaled to the 696-dot tape width.
SAUCE_LABELS=[
    {"key":"house",   "lines":["HOUSE","SAUCE"],        "sub":"",            "badge":"H",  "pat":"plain",   "inv":False},
    {"key":"vegan",   "lines":["VEGAN","HOUSE SAUCE"],  "sub":"plant-based", "badge":"V",  "pat":"plain",   "inv":True},
    {"key":"ketchup", "lines":["KETCHUP"],              "sub":"tomato sauce","badge":"K",  "pat":"stripes", "inv":False},
    {"key":"mustard", "lines":["MUSTARD"],              "sub":"",            "badge":"M",  "pat":"dots",    "inv":False},
    {"key":"bulldog", "lines":["BULLDOG","SAUCE"],      "sub":"",            "badge":"B",  "pat":"tri",     "inv":False},
    {"key":"aioli",   "lines":["SPICY","AIOLI"],        "sub":"",            "badge":"A",  "pat":"zigzag",  "inv":False},
    {"key":"hot",     "lines":["HOT","SAUCE"],          "sub":"",            "badge":"HOT","pat":"checks",  "inv":False},
    {"key":"honey",   "lines":["HOT","HONEY"],          "sub":"",            "badge":"HH", "pat":"hex",     "inv":False},
    # salad dressings (Marcel 6 Nov) — same label, each with its own badge + border
    {"key":"hmustard","lines":["HONEY","MUSTARD"],      "sub":"salad dressing","badge":"HM","pat":"waves",  "inv":False},
    {"key":"lemonoil","lines":["LEMON","OIL"],          "sub":"salad dressing","badge":"LO","pat":"diamonds","inv":False},
    {"key":"hyoghurt","lines":["HONEY","YOGHURT"],      "sub":"salad dressing","badge":"HY","pat":"plus",   "inv":False},
]
def _render_sauce_png(key,staff,date_s):
    import math
    from PIL import Image,ImageDraw,ImageFont
    s=next((x for x in SAUCE_LABELS if x["key"]==key),None)
    if not s: return None
    W,H=1000,696
    def fnt(sz,black=True):
        for c in (["ariblk.ttf","arialbd.ttf","DejaVuSans-Bold.ttf"] if black else ["arialbd.ttf","DejaVuSans-Bold.ttf"]):
            for p in (c,os.path.join(r"C:\Windows\Fonts",c),"/Library/Fonts/"+c,"/usr/share/fonts/truetype/dejavu/"+c):
                try: return ImageFont.truetype(p,sz)
                except Exception: pass
        return ImageFont.load_default()
    bg,ink=(0,255) if s["inv"] else (255,0)
    im=Image.new("L",(W,H),bg); d=ImageDraw.Draw(im)
    def band(y0,y1):
        p=s["pat"]; my=(y0+y1)//2
        if p=="stripes":
            for x in range(-200,W+200,46): d.polygon([(x,y1),(x+23,y1),(x+23+(y1-y0),y0),(x+(y1-y0),y0)],fill=ink)
        elif p=="dots":
            for x in range(30,W,52): d.ellipse([x-11,my-11,x+11,my+11],fill=ink)
        elif p=="zigzag":
            pts=[(x,(y0+6) if (i%2==0) else (y1-6)) for i,x in enumerate(range(0,W+40,40))]; d.line(pts,fill=ink,width=10)
        elif p=="checks":
            sq=(y1-y0)//2
            for i,x in enumerate(range(0,W,sq)):
                d.rectangle([x,y0+(0 if i%2 else sq),x+sq,y0+(sq if i%2 else 2*sq)],fill=ink)
        elif p=="tri":
            tw=y1-y0
            for x in range(0,W,tw+14): d.polygon([(x,y1),(x+tw//2,y0),(x+tw,y1)],fill=ink)
        elif p=="waves":
            pts=[(x,my+18*math.sin(x/28.0)) for x in range(0,W+4,4)]; d.line(pts,fill=ink,width=10)
        elif p=="diamonds":
            r=(y1-y0)//2-4
            for x in range(r+8,W,2*r+16): d.polygon([(x,my-r),(x+r,my),(x,my+r),(x-r,my)],fill=ink)
        elif p=="plus":
            r=(y1-y0)//2-6
            for x in range(r+12,W,2*r+30): d.rectangle([x-r,my-7,x+r,my+7],fill=ink); d.rectangle([x-7,my-r,x+7,my+r],fill=ink)
        elif p=="hex":
            r=(y1-y0)//2-4
            for x in range(r+10,W,int(r*1.9)):
                pts=[(x+r*math.cos(math.radians(60*k)),my+r*math.sin(math.radians(60*k))) for k in range(6)]
                d.polygon(pts,outline=ink,width=6)
    bh=62
    band(14,14+bh); band(H-14-bh,H-14)
    d.rectangle([6,6,W-7,H-7],outline=ink,width=10 if s["pat"]=="plain" else 6)
    bx0,by0,bx1,by1=40,110,300,H-110
    d.rectangle([bx0,by0,bx1,by1],fill=ink)
    b=s["badge"]; fb=fnt(230 if len(b)==1 else 150 if len(b)==2 else 100)
    while d.textlength(b,font=fb)>bx1-bx0-24 and fb.size>40: fb=fnt(fb.size-8)
    bb=d.textbbox((0,0),b,font=fb)
    d.text(((bx0+bx1-(bb[2]-bb[0]))/2-bb[0],(by0+by1)/2-(bb[1]+bb[3])/2),b,font=fb,fill=bg)
    x0=340; maxw=W-x0-40
    def fit(t,start):
        f=fnt(start)
        while d.textlength(t,font=f)>maxw and f.size>30: f=fnt(f.size-4)
        return f
    sizes=[fit(l,190 if len(s["lines"])==1 else 140) for l in s["lines"]]
    fsub=fnt(50,False); ffoot=fnt(46,False)
    total=sum(f.size for f in sizes)+12*(len(sizes)-1)+(64 if s["sub"] else 0)
    y=(H-total)//2-30
    for l,f in zip(s["lines"],sizes):
        bb=d.textbbox((0,0),l,font=f); d.text((x0,y-bb[1]),l,font=f,fill=ink); y+=f.size+12
    if s["sub"]: d.text((x0+4,y),s["sub"].upper(),font=fsub,fill=ink)
    foot="PACKED "+date_s.upper()+(("  \u00b7  "+(staff or "").strip().upper()) if (staff or "").strip() else "")
    while d.textlength(foot,font=ffoot)>maxw and ffoot.size>24: ffoot=fnt(ffoot.size-2,False)
    d.text((x0+4,by1-ffoot.size+4),foot,font=ffoot,fill=ink)
    return im.resize((696,int(round(H*696/W))),Image.LANCZOS)   # 62 mm across the tape x ~43 mm long
@app.route("/api/sauce_labels")
def api_sauce_labels():
    return jsonify({"ok":True,"sauces":[{"key":x["key"],"name":" ".join(x["lines"])} for x in SAUCE_LABELS]})
@app.route("/api/sauce_label_preview")
def api_sauce_label_preview():
    img=_render_sauce_png(str(request.args.get("key","")),str(request.args.get("staff","")).strip()[:30],_lbl_date(datetime.now(),withtime=True))
    if img is None: return ("Unknown sauce",404)
    import io as _io
    buf=_io.BytesIO(); img.save(buf,format="PNG")
    return Response(buf.getvalue(),mimetype="image/png",headers={"Cache-Control":"no-store"})
@app.route("/api/sauce_label_print",methods=["POST"])
def api_sauce_label_print():
    d=request.get_json(silent=True) or {}
    try: qty=max(1,min(20,int(d.get("qty",1))))
    except (TypeError,ValueError): qty=1
    img=_render_sauce_png(str(d.get("key","")),str(d.get("staff","")).strip()[:30],_lbl_date(datetime.now(),withtime=True))
    if img is None: return jsonify({"ok":False,"error":"Pick a sauce first"})
    printed=0; note=""
    for _ in range(qty):
        try:
            if _print_label(img,1): printed+=1
        except Exception as e: note="printer error: %s"%e; break
    if not printed and not note:
        _why=(" — "+_LAST_PRINT_ERR) if _LAST_PRINT_ERR else ""
        note="Label didn't print%s. Is the Brother on + joined to the shop WiFi?"%_why
    return jsonify({"ok":True,"printed":bool(printed),"printed_count":printed,"qty":qty,"note":note})

@app.route("/api/drygoods",methods=["GET"])
def api_drygoods():
    """The saved list of dry-goods packs (most-recent first) for one-tap re-print."""
    return jsonify({"ok":True,"items":(db.get("drygoods_items") or [])})

@app.route("/api/drygoods_preview")
def api_drygoods_preview():
    contents=str(request.args.get("contents","")).strip()[:80] or "Contents"
    staff=str(request.args.get("staff","")).strip()[:30]
    try: qty=max(1,min(50,int(request.args.get("qty",1))))
    except (TypeError,ValueError): qty=1
    banner=str(request.args.get("banner","DRY GOODS")).strip()[:28] or "DRY GOODS"
    now=datetime.now()
    img=_render_drygoods_png(contents,staff,_lbl_date(now),1 if qty>1 else 0,qty,banner=banner)
    if img is None: return ("Pillow not installed on the server",500)
    import io as _io
    buf=_io.BytesIO(); img.convert("L").save(buf,format="PNG")
    return Response(buf.getvalue(),mimetype="image/png",headers={"Cache-Control":"no-store"})

@app.route("/api/drygoods_print",methods=["POST"])
def api_drygoods_print():
    d=request.get_json(silent=True) or {}
    contents=str(d.get("contents","")).strip()[:80]
    staff=str(d.get("staff","")).strip()[:30]
    try: qty=max(1,min(50,int(d.get("qty",1))))
    except (TypeError,ValueError): qty=1
    save=d.get("save",True)
    banner=str(d.get("banner","DRY GOODS")).strip()[:28] or "DRY GOODS"
    if not contents: return jsonify({"ok":False,"error":"Type what's in the pack first"})
    now=datetime.now(); packed_s=_lbl_date(now)          # PACKED = today's date (re-prints stamp today)
    printed=0; note=""; first_img=None
    try:
        for i in range(qty):
            img=_render_drygoods_png(contents,staff,packed_s,seq=i+1,total=qty,banner=banner)
            if first_img is None: first_img=img
            try:
                if _print_label(img,1): printed+=1
            except Exception as e: note="printer error: %s"%e; break
    except Exception as e: return jsonify({"ok":False,"error":"render: %s"%e})
    if save and contents:
        # keep a reusable list (dedup by contents, newest first) so the same pack re-prints in one tap
        try:
            with data_lock:
                items=[x for x in (db.get("drygoods_items") or []) if x.get("contents","").strip().lower()!=contents.lower()]
                items.insert(0,{"id":"dg%d"%int(time.time()*1000),"contents":contents.upper(),"by":staff,"ts":int(time.time())})   # saved packs are always CAPS (Marcel 21 Oct)
                db["drygoods_items"]=items[:80]; save_data(db)
        except Exception: pass
    try:
        base=os.path.join(BASE_DIR,"labels"); os.makedirs(base,exist_ok=True)
        if first_img is not None: first_img.save(os.path.join(base,"last_drygoods.png"))
    except Exception: pass
    if not printed and not note:
        _why=(" — "+_LAST_PRINT_ERR) if _LAST_PRINT_ERR else ""
        note="Label didn't print%s. Is the Brother on + joined to the shop WiFi? Label saved (labels/last_drygoods.png)."%_why
    return jsonify({"ok":True,"printed":bool(printed),"printed_count":printed,"qty":qty,"note":note})

# ── Catering labels (Marcel 1 Dec 2026): one style for every catering item, two sizes on the Brother.
#    100 = 100 x 62 mm (large trays), 62 = 62 x 62 mm square (small containers / dressings).
#    db["cater_labels"] (same shape) overrides this built-in list if it is ever set.
CATER_LABELS=[
 {"id":"greek","group":"Salads","name":"GREEK SALAD","desc":"Cos lettuce, cherry tomato, cucumber, capsicum, red onion, feta & kalamata olives","dressing":"Lemon & olive oil","diet":"GLUTEN FREE · VEGETARIAN","contains":"DAIRY","size":"100"},
 {"id":"slaw","group":"Salads","name":"SLAW","desc":"Red & white cabbage, green apple & whole-egg mayonnaise","dressing":"","diet":"GLUTEN FREE · VEGETARIAN","contains":"EGG","size":"100"},
 {"id":"pumpkin","group":"Salads","name":"PUMPKIN & BEETROOT","desc":"Roast pumpkin & beetroot, pearl couscous, feta, rocket & red onion","dressing":"Honey mustard","diet":"VEGETARIAN","contains":"GLUTEN · DAIRY","size":"100"},
 {"id":"broccoli","group":"Salads","name":"BROCCOLI & GREENS","desc":"Broccoli, edamame, chickpeas, sugar snap peas, kale, green apple & currants","dressing":"Honey mustard","diet":"GLUTEN FREE · VEGAN","contains":"SOY","size":"100"},
 {"id":"grains","group":"Salads","name":"ANCIENT GRAINS SALAD","desc":"Farro, tri-colour quinoa, parsley, red onion, almonds, pomegranate & capers","dressing":"Honey yoghurt","diet":"VEGETARIAN · VEGAN OPTION","contains":"GLUTEN · TREE NUTS","size":"100"},
 {"id":"chickavo","group":"Salads","name":"CHICKEN AVOCADO SALAD","desc":"Pulled BBQ chicken, avocado, cos lettuce, cucumber, cherry tomato & whole-egg mayonnaise","dressing":"","diet":"GLUTEN FREE","contains":"EGG","size":"100"},
 {"id":"mac","group":"Baked","name":"MAC & CHEESE","desc":"Macaroni baked in béchamel with cheddar, mozzarella & tasty cheese","dressing":"","diet":"VEGETARIAN","contains":"GLUTEN · DAIRY","size":"100"},
 {"id":"scallop","group":"Baked","name":"SCALLOPED POTATOES","desc":"Sliced potato, garlic, cheddar & mozzarella baked in béchamel","dressing":"","diet":"VEGETARIAN","contains":"GLUTEN · DAIRY","size":"100"},
 {"id":"roastveg","group":"Baked","name":"ROAST VEGETABLES","desc":"Roast potato, pumpkin & carrot with garlic & peri seasoning","dressing":"","diet":"GLUTEN FREE · VEGAN","contains":"","size":"100"},
 {"id":"bbq","group":"Chicken","name":"BBQ CHICKEN","desc":"Seasoned & stuffed in house with fresh herbs & spices","dressing":"","diet":"DAIRY FREE","contains":"GLUTEN (STUFFING)","size":"100"},
 {"id":"fried","group":"Chicken","name":"FRIED CHICKEN","desc":"Southern style, coated in our herb & spice mix","dressing":"","diet":"DAIRY FREE","contains":"GLUTEN","size":"100"},
 {"id":"butterfly","group":"Chicken","name":"BUTTERFLIED CHICKEN","desc":"Marinated in lemon, garlic, herbs & peri sauce","dressing":"","diet":"GLUTEN FREE · DAIRY FREE","contains":"","size":"100"},
 {"id":"gravy","group":"Chicken","name":"GRAVY","desc":"Rich house gravy, serve hot","dressing":"","diet":"DAIRY FREE","contains":"GLUTEN","size":"100"},
 {"id":"d_lemon","group":"Dressings","name":"LEMON & OLIVE OIL","kind":"DRESSING","forwhat":"Greek Salad","diet":"VEGAN · GLUTEN FREE","contains":"MUSTARD","size":"62"},
 {"id":"d_honeymus","group":"Dressings","name":"HONEY MUSTARD","kind":"DRESSING","forwhat":"Pumpkin & Beetroot · Broccoli & Greens","diet":"GLUTEN FREE · DAIRY FREE","contains":"MUSTARD","size":"62"},
 {"id":"d_yoghurt","group":"Dressings","name":"HONEY YOGHURT","kind":"DRESSING","forwhat":"Ancient Grains Salad","diet":"VEGETARIAN · GLUTEN FREE","contains":"DAIRY","size":"62"},
]
def _cater_items():
    x=db.get("cater_labels")
    return x if isinstance(x,list) and x else CATER_LABELS
def _render_cater_png(it,size="100"):
    """Catering label artwork (landscape for 100 mm, square for 62 mm). Black on white for the Brother."""
    from PIL import Image,ImageDraw,ImageFont
    DPMM=300/25.4; TAPE=732
    fdir="C:\\Windows\\Fonts"
    def bahn(sz,style="Bold Condensed"):
        for p in (os.path.join(fdir,"bahnschrift.ttf"),"bahnschrift.ttf"):
            try:
                f=ImageFont.truetype(p,sz)
                try: f.set_variation_by_name(style)
                except Exception: pass
                return f
            except Exception: pass
        for p in (os.path.join(fdir,"arialbd.ttf"),"DejaVuSans-Bold.ttf"):
            try: return ImageFont.truetype(p,sz)
            except Exception: pass
        return ImageFont.load_default()
    def seg(sz,bold=False):
        for c in (["segoeuib.ttf","arialbd.ttf","DejaVuSans-Bold.ttf"] if bold else ["segoeui.ttf","arial.ttf","DejaVuSans.ttf"]):
            for p in (os.path.join(fdir,c),c):
                try: return ImageFont.truetype(p,sz)
                except Exception: pass
        return ImageFont.load_default()
    def wrap(d,text,f,maxw):
        out=[];cur=""
        for w in (text or "").split():
            t=(cur+" "+w).strip()
            if d.textlength(t,font=f)<=maxw or not cur: cur=t
            else: out.append(cur); cur=w
        if cur: out.append(cur)
        return out
    def fit(d,text,ffn,maxw,maxh,start,lines_max):
        f=ffn(start);ls=[text];lh=start
        for s in range(start,10,-2):
            f=ffn(s); ls=wrap(d,text,f,maxw); lh=int(s*1.02)
            if len(ls)<=lines_max and len(ls)*lh<=maxh and all(d.textlength(l,font=f)<=maxw for l in ls): break
        return f,ls,lh
    def ctext(d,y,lines,f,lh,W):
        for l in lines:
            bb=d.textbbox((0,0),l,font=f); d.text(((W-(bb[2]-bb[0]))//2-bb[0],y-bb[1]+(lh-(bb[3]-bb[1]))//2),l,font=f,fill=0); y+=lh
        return y
    def bar(d,W,H,text,M):
        bh=int(9*DPMM); y0=H-M-bh
        d.rectangle([M,y0,W-M,H-M],fill=0)
        t=("CONTAINS: "+text) if text else "NO MAJOR ALLERGENS"
        f=bahn(70)
        for s in range(70,20,-2):
            f=bahn(s)
            if d.textlength(t,font=f)<=W-2*M-30: break
        bb=d.textbbox((0,0),t,font=f); d.text(((W-(bb[2]-bb[0]))//2-bb[0],y0+(bh-(bb[3]-bb[1]))//2-bb[1]),t,font=f,fill=255)
        return y0
    try: lgo=Image.open(os.path.join(BASE_DIR,"static","cater_logo.png")).convert("L")
    except Exception: lgo=None
    def logo(h):
        return lgo.resize((int(lgo.width*h/lgo.height),h),Image.LANCZOS) if lgo else None
    sq=(str(size)=="62")
    W=TAPE if sq else int(100*DPMM); H=TAPE; M=int(2.5*DPMM)
    im=Image.new("L",(W,H),255); d=ImageDraw.Draw(im)
    d.rectangle([4,4,W-5,H-5],outline=0,width=6)
    lg=logo(int((9 if sq else 11)*DPMM)); y=M+6
    if lg: im.paste(lg,((W-lg.width)//2,y)); y+=lg.height
    y+=int(1.5*DPMM)
    name=(it.get("name") or "").upper()
    y0=bar(d,W,H,it.get("contains") or "",M)
    if sq:
        f,ls,lh=fit(d,name,bahn,W-2*M-30,int(16*DPMM),150,2); y=ctext(d,y,ls,f,lh,W)
        if it.get("kind"): y=ctext(d,y,[it.get("kind")],bahn(70,"SemiBold Condensed"),int(8*DPMM),W)
        d.line([M+60,y+8,W-M-60,y+8],fill=0,width=4); y+=int(2.4*DPMM)
        sub=("For: "+it["forwhat"]) if it.get("forwhat") else (it.get("desc") or "")
        room=y0-int(7*DPMM)-y
        if sub and room>30:
            fs,lss,lhs=fit(d,sub,lambda s:seg(s,bool(it.get("forwhat"))),W-2*M-40,room,42,3)
            y=ctext(d,y,lss,fs,int(lhs*1.12),W)
        if it.get("diet"): ctext(d,y0-int(6*DPMM),[it["diet"]],bahn(44,"SemiBold Condensed"),int(5.5*DPMM),W)
    else:
        f,ls,lh=fit(d,name,bahn,W-2*M-40,int(14*DPMM),190,1 if len(name)<16 else 2); y=ctext(d,y,ls,f,lh,W)+int(1*DPMM)
        d.line([M+60,y,W-M-60,y],fill=0,width=4); y+=int(1.6*DPMM)
        desc=it.get("desc") or (((it.get("kind")+" · " if it.get("kind") else "")+"For: "+it["forwhat"]) if it.get("forwhat") else "")
        if desc:
            fd,ld,lhd=fit(d,desc,lambda s:seg(s),W-2*M-60,int(10*DPMM),44,2); y=ctext(d,y,ld,fd,int(lhd*1.15),W)+int(1.2*DPMM)
        if it.get("dressing"):
            t="DRESSING: "+it["dressing"].upper()+" (ON THE SIDE)"; fdr=seg(44,True)
            while d.textlength(t,font=fdr)>W-2*M-60 and fdr.size>20: fdr=seg(fdr.size-2,True)
            y=ctext(d,y,[t],fdr,int(fdr.size*1.25),W)
        if it.get("diet"):
            dh=int(4.6*DPMM); ctext(d,max(y+int(0.8*DPMM),y0-dh-int(1.2*DPMM)) if y+dh<y0 else y,[it["diet"]],bahn(44,"SemiBold Condensed"),dh,W)
    return im
def _cater_by_id(cid):
    return next((x for x in _cater_items() if str(x.get("id"))==str(cid)),None)
@app.route("/api/cater_labels")
def api_cater_labels():
    return jsonify({"ok":True,"items":[{k:x.get(k) for k in ("id","group","name","size")} for x in _cater_items()]})
@app.route("/api/cater_label_preview")
def api_cater_label_preview():
    it=_cater_by_id(request.args.get("id",""))
    if not it: return ("Not found",404)
    img=_render_cater_png(it,request.args.get("size") or it.get("size") or "100")
    import io as _io
    buf=_io.BytesIO(); img.save(buf,format="PNG")
    return Response(buf.getvalue(),mimetype="image/png",headers={"Cache-Control":"no-store"})
@app.route("/api/cater_label_print",methods=["POST"])
def api_cater_label_print():
    d=request.get_json(silent=True) or {}
    it=_cater_by_id(d.get("id",""))
    if not it: return jsonify({"ok":False,"error":"Pick a label first"})
    size="62" if str(d.get("size"))=="62" else "100"
    try: qty=max(1,min(30,int(d.get("qty",1))))
    except (TypeError,ValueError): qty=1
    try:
        img=_render_cater_png(it,size)
        if size=="100": img=img.rotate(90,expand=True)    # the tape is 62 mm wide: a 100 mm label runs along it
    except Exception as e: return jsonify({"ok":False,"error":"render: %s"%e})
    printed=0; note=""
    for _ in range(qty):
        try:
            if _print_label(img,1): printed+=1
        except Exception as e: note="printer error: %s"%e; break
    if not printed and not note:
        _why=(" — "+_LAST_PRINT_ERR) if _LAST_PRINT_ERR else ""
        note="Label didn't print%s. Is the Brother on + joined to the shop WiFi?"%_why
    return jsonify({"ok":True,"printed":bool(printed),"printed_count":printed,"qty":qty,"note":note})

def _recipe_by_id(rid):
    return next((r for r in (db.get("recipes") or []) if str(r.get("id"))==str(rid)),None)

@app.route("/api/recipe_tag_preview")
def api_recipe_tag_preview():
    r=_recipe_by_id(request.args.get("id",""))
    if not r: return ("Recipe not found",404)
    img=_render_recipe_png(*_recipe_tag_parts(r),xl=request.args.get("size")=="xl")
    import io as _io
    buf=_io.BytesIO(); img.convert("L").save(buf,format="PNG")
    return Response(buf.getvalue(),mimetype="image/png",headers={"Cache-Control":"no-store"})

@app.route("/api/recipe_tag_print",methods=["POST"])
def api_recipe_tag_print():
    d=request.get_json(silent=True) or {}
    r=_recipe_by_id(d.get("id",""))
    if not r: return jsonify({"ok":False,"error":"Recipe not found"})
    try: qty=max(1,min(10,int(d.get("qty",1))))
    except (TypeError,ValueError): qty=1
    try: img=_render_recipe_png(*_recipe_tag_parts(r),xl=d.get("size")=="xl")
    except Exception as e: return jsonify({"ok":False,"error":"render: %s"%e})
    printed=0; note=""
    for _ in range(qty):
        try:
            if _print_label(img,1): printed+=1
        except Exception as e: note="printer error: %s"%e; break
    try:
        base=os.path.join(BASE_DIR,"labels"); os.makedirs(base,exist_ok=True); img.save(os.path.join(base,"last_recipe.png"))
    except Exception: pass
    if not printed and not note:
        _why=(" — "+_LAST_PRINT_ERR) if _LAST_PRINT_ERR else ""
        note="Recipe tag didn't print%s. Is the Brother on + joined to the shop WiFi? Tag saved (labels/last_recipe.png)."%_why
    return jsonify({"ok":True,"printed":bool(printed),"printed_count":printed,"qty":qty,"note":note})

@app.route("/api/drygoods_delete",methods=["POST"])
def api_drygoods_delete():
    rid=str((request.get_json(silent=True) or {}).get("id",""))
    with data_lock:
        db["drygoods_items"]=[x for x in (db.get("drygoods_items") or []) if x.get("id")!=rid]
        save_data(db)
    return jsonify({"ok":True})

# ── LIVE ORDERS BOARD (KDS mirror) + catering/large-order popup ──
@app.route("/api/shadow_reset",methods=["POST"])
def api_shadow_reset():
    # re-baseline the TRIAL counter to match the real 'available', and clear its log — used after a
    # detector tweak so the shadow-vs-real comparison starts clean.
    with rot_lock: _rot_reset_if_needed(); ROT_LIVE["shadow"]=round(ROT_LIVE.get("available",0.0),2)
    _rot_save()
    try:
        with data_lock: db["shadow_credit_log"]=[]; save_data(db)
    except Exception: pass
    return jsonify({"ok":True,"shadow":ROT_LIVE.get("shadow"),"available":ROT_LIVE.get("available")})
@app.route("/api/orders")
def api_orders():
    return jsonify(ORDERS_LIVE)

# ── FRY STATION (26 Aug 2026) ─────────────────────────────────────────────────────────────────
# Turns the live order queue into dispense advice for the Franke F3D3 (two lanes parked on fixed
# frozen weights). Demand = unbumped chip items on the KDS board (sizes read from the item name,
# pack sides from the CHIPS modifier), converted to frozen grams by a yield factor. Staff tap
# DROPPED after pressing the machine; that batch counts as in-flight for cook_min minutes so the
# screen doesn't re-ask. Numbers behind the defaults: 3 months of Square sales (analysis 26 Aug).
FRY_W={"SML":230,"SIDE":230,"MED":370,"REGULAR":370,"LRG":680,"FAM":1000}
FRY_INFLIGHT=[]          # [(epoch_dropped, frozen_grams)] — runtime only
def _f3d3_cfg():
    # RENAMED from _fry_cfg (27 Aug): this shadowed the ORIGINAL _fry_cfg (line ~765, the fried-chicken
    # warmer counter, keys batch/open/low_at) — every /temps call then died with KeyError 'open' and
    # took every kitchen screen down. Two fry systems, two names.
    c=dict(db.get("fry_cfg") or {})
    c.setdefault("laneA",480); c.setdefault("laneB",700)
    c.setdefault("yield",1.10); c.setdefault("cook_min",4.0)
    return c
def _fry_combo(need,A,B):
    """Fewest presses whose total covers `need`; least overshoot wins, then fewer presses."""
    best=None
    for a in range(0,5):
        for b in range(0,5):
            if not 0<a+b<=4: continue
            tot=a*A+b*B
            if tot>=need:
                key=(tot-need,a+b)
                if best is None or key<best[0]: best=(key,a,b,tot)
    if best is None: return {"a":0,"b":4,"total":4*B,"partial":True}
    _,a,b,tot=best
    return {"a":a,"b":b,"total":tot,"partial":False}
@app.route("/api/dev_seen",methods=["POST"])
def api_dev_seen():
    # screens announce their devName every ~60s so the Alarm Center can say which entry is which
    d=request.get_json(silent=True) or {}
    name=str(d.get("name") or "").strip()[:24]
    if name:
        with data_lock:
            seen=db.setdefault("device_seen",{})
            seen[name]={"at":int(time.time()*1000),"ip":request.remote_addr or "",
                        "ua":(request.headers.get("User-Agent") or "")[:90]}
            if len(seen)>40:                      # oldest ghosts fall off
                for k,_ in sorted(seen.items(),key=lambda x:x[1].get("at",0))[:len(seen)-40]: seen.pop(k,None)
            # auto-prune identity-roulette ghosts: a device whose storage does not persist (e.g. an
            # iPad in a Private tab) mints a fresh Screen-XXXX every reload and something registers an
            # empty prefs entry for each (14 of 18 entries were empty, 2 Sep). Empty auto-named
            # entries not seen for 48h can go; named or configured screens are never touched.
            import re as _re
            prefs=db.get("device_prefs") or {}
            cutoff=int(time.time()*1000)-48*3600*1000
            for k in [k for k,v in prefs.items()
                      if _re.fullmatch(r"Screen-[A-Z0-9]{4}",k) and not v
                      and (seen.get(k,{}).get("at",0))<cutoff]:
                prefs.pop(k,None); seen.pop(k,None)
            save_data(db)
    return jsonify({"ok":True})
@app.route("/api/dev_forget",methods=["POST"])
def api_dev_forget():
    d=request.get_json(silent=True) or {}
    name=str(d.get("name") or "").strip()
    with data_lock:
        (db.get("device_prefs") or {}).pop(name,None)
        (db.get("device_seen") or {}).pop(name,None)
        save_data(db)
    return jsonify({"ok":True})
@app.route("/api/fry_status")
def api_fry_status():
    cfg=_f3d3_cfg(); now=time.time()
    global FRY_INFLIGHT
    FRY_INFLIGHT=[(t,g) for t,g in FRY_INFLIGHT if now-t<cfg["cook_min"]*60]
    counts={}; served=0
    for tk in (ORDERS_LIVE.get("board") or []):
        if tk.get("fulfilled"): continue
        if tk.get("sched"):                       # a scheduled order only counts when it is nearly due
            try:
                due=datetime.fromisoformat(str(tk.get("due")).replace("Z","+00:00")).timestamp()
                if due-now>20*60: continue
            except Exception: pass
        for it in tk.get("items") or []:
            n=(it.get("n") or "").upper(); q=int(it.get("q") or 1)
            if n in ("CHIPS","KIDS FRIES"):         # since 12 Nov combos ring a plain CHIPS / KIDS FRIES line = side portion
                counts["SIDE"]=counts.get("SIDE",0)+q; served+=FRY_W["SIDE"]*q
            elif "CHIP" in n and "SWEET" not in n and "CATER" not in n:
                size=next((z for z in ("SML","MED","LRG","FAM","REGULAR") if n.endswith(z)),"MED")
                size="MED" if size=="REGULAR" else size
                counts[size]=counts.get(size,0)+q; served+=FRY_W[size]*q
            for m in it.get("mods") or []:
                mu=str(m).upper()
                if "CHIP" in mu and "SWEET" not in mu:
                    counts["SIDE"]=counts.get("SIDE",0)+q; served+=FRY_W["SIDE"]*q
    frozen=served*float(cfg["yield"])
    inflight=sum(g for _,g in FRY_INFLIGHT)
    need=max(0.0,frozen-inflight)
    rec=_fry_combo(need,cfg["laneA"],cfg["laneB"]) if need>=120 else None
    return jsonify({"counts":counts,"served_g":round(served),"frozen_g":round(frozen),
                    "inflight_g":round(inflight),"need_g":round(need),"rec":rec,"cfg":cfg,
                    "ts":int(now*1000)})
@app.route("/api/fry_dropped",methods=["POST"])
def api_fry_dropped():
    d=request.get_json(silent=True) or {}
    try: g=float(d.get("grams") or 0)
    except (TypeError,ValueError): g=0
    if g>0: FRY_INFLIGHT.append((time.time(),min(g,6000.0)))
    return jsonify({"ok":True,"inflight_g":round(sum(x for _,x in FRY_INFLIGHT))})
@app.route("/api/fry_cfg",methods=["POST"])
def api_fry_cfg():
    d=request.get_json(silent=True) or {}
    c=_f3d3_cfg()
    for k,lo,hi in (("laneA",150,2000),("laneB",150,2000),("yield",1.0,1.4),("cook_min",1,15)):
        if k in d:
            try: c[k]=min(hi,max(lo,float(d[k])))
            except (TypeError,ValueError): pass
    with data_lock: db["fry_cfg"]=c; save_data(db)
    return jsonify({"ok":True,"cfg":c})
FRY_PAGE="""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Fry Station</title><style>
body{margin:0;background:#0a0d14;color:#e9edf5;font-family:-apple-system,'Segoe UI',Roboto,sans-serif;
display:flex;flex-direction:column;height:100vh;overflow:hidden}
header{display:flex;justify-content:space-between;align-items:center;padding:12px 20px;color:#8b93a3;
font-weight:700;letter-spacing:.06em}
#queue{display:flex;gap:12px;justify-content:center;flex-wrap:wrap;padding:0 16px;min-height:56px}
.qchip{background:#161b26;border:1px solid #252b38;border-radius:14px;padding:9px 16px;font-size:24px;font-weight:800}
.qchip small{color:#8b93a3;font-weight:600}
#mid{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;text-align:center}
#big{font-size:min(11vw,84px);font-weight:900;line-height:1.05}
#sub{font-size:22px;color:#8b93a3}
.hold #big{color:#34d399}
.go #big{color:#fb9b24}
#drop{margin:0 16px 16px;padding:22px;border-radius:20px;border:0;background:#fb9b24;color:#111;
font-size:30px;font-weight:900;letter-spacing:.04em;display:none}
#drop:active{transform:scale(.98)}
footer{display:flex;gap:14px;justify-content:center;padding:0 0 14px;color:#8b93a3;font-size:15px}
footer b{color:#e9edf5}
.lane{cursor:pointer;border-bottom:1px dashed #3a4152}
</style></head><body>
<header><span>FRY STATION</span><span id=clock></span></header>
<div id=queue></div>
<div id=mid><div id=big>&hellip;</div><div id=sub></div></div>
<button id=drop onclick=dropped()>DROPPED IN THE OIL</button>
<footer><span class=lane onclick=setLane('laneA')>Lane A <b id=la></b></span>
<span class=lane onclick=setLane('laneB')>Lane B <b id=lb></b></span>
<span>in-flight <b id=fl>0g</b></span></footer>
<script>
let ST=null;
function fmt(g){return g>=1000?(g/1000).toFixed(2).replace(/[.]?0+$/,'')+'kg':Math.round(g)+'g'}
function draw(d){ST=d;
 document.getElementById('la').textContent=fmt(d.cfg.laneA);
 document.getElementById('lb').textContent=fmt(d.cfg.laneB);
 document.getElementById('fl').textContent=fmt(d.inflight_g);
 const q=document.getElementById('queue');
 const order=['FAM','LRG','MED','SML','SIDE'];
 q.innerHTML=order.filter(k=>d.counts[k]).map(k=>'<div class=qchip>'+d.counts[k]+'&times; <small>'+k+'</small></div>').join('')
   ||'<div class=qchip><small>no chips in the queue</small></div>';
 const mid=document.getElementById('mid'),big=document.getElementById('big'),sub=document.getElementById('sub'),
       btn=document.getElementById('drop');
 if(!d.rec){mid.className='hold';big.textContent=d.inflight_g>0?'COOKING':'HOLD';
   sub.textContent=d.need_g>0?fmt(d.need_g)+' short \u2014 not worth a press yet':'nothing owed';btn.style.display='none';return}
 mid.className='go';
 const parts=[];if(d.rec.b)parts.push('LANE B \u00d7'+d.rec.b);if(d.rec.a)parts.push('LANE A \u00d7'+d.rec.a);
 big.textContent='PRESS '+parts.join('  +  ');
 sub.textContent='queue needs '+fmt(d.need_g)+' \u2192 dispenses '+fmt(d.rec.total)
   +(d.rec.total>d.need_g?' (+'+fmt(d.rec.total-d.need_g)+' over)':'')+(d.rec.partial?' \u2014 then more':'');
 btn.style.display='block';}
function dropped(){if(!ST||!ST.rec)return;
 fetch('/api/fry_dropped',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({grams:ST.rec.total})}).then(()=>poll());}
function setLane(k){const cur=ST?ST.cfg[k]:'';const v=prompt('Parked frozen grams for '+(k==='laneA'?'Lane A':'Lane B'),cur);
 if(!v)return;fetch('/api/fry_cfg',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({[k]:parseFloat(v)})}).then(()=>poll());}
function poll(){fetch('/api/fry_status').then(r=>r.json()).then(draw).catch(()=>{});}
setInterval(poll,2500);poll();
setInterval(()=>{document.getElementById('clock').textContent=new Date().toLocaleTimeString('en-AU',
 {hour:'numeric',minute:'2-digit'});},1000);
</script></body></html>"""
@app.route("/fry")
def fry_page():
    return Response(FRY_PAGE,mimetype="text/html")
FRYER_PAGE=r"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,user-scalable=no"><title>Fryer</title><style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;background:#0b0b0c;color:#f2f2f4;overflow:hidden;
font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text','Segoe UI',Roboto,Helvetica,Arial,sans-serif;user-select:none}
#top{height:22px;display:flex;gap:16px;align-items:center;padding:6px 16px 0;font-size:13px;color:#c7c7cc;font-weight:600}
#bar{height:54px;display:flex;align-items:center;padding:0 12px;gap:10px;position:relative}
.rb{width:38px;height:38px;border-radius:50%;background:#3a3a3c;display:flex;align-items:center;justify-content:center;color:#e5e5ea;font-size:19px}
#sync{font-size:12px;color:#8e8e93}
#seg{position:absolute;left:50%;transform:translateX(-50%);display:flex;background:#3a3a3c;border-radius:20px;padding:3px;width:380px}
#seg div{flex:1;text-align:center;padding:8px 0;border-radius:17px;font-size:14px;font-weight:600;color:#e5e5ea;cursor:pointer}
#seg div.on{background:#8e8e93;color:#fff}
#right{margin-left:auto;display:flex;gap:6px;align-items:center}
.pill{background:#3a3a3c;border-radius:14px;padding:5px 11px;font-size:12px;font-weight:600;color:#e5e5ea;display:flex;align-items:center;gap:5px}
.dot{width:8px;height:8px;border-radius:50%;background:#30d158}
#pager{display:flex;gap:4px;align-items:center;background:#3a3a3c;border-radius:16px;padding:3px 8px;font-size:14px;font-weight:700}
#pager span{padding:2px 8px;color:#8e8e93;cursor:pointer}#pager span.ok{color:#fff}
#grid{position:absolute;top:84px;left:8px;right:8px;bottom:8px;display:grid;gap:8px;
grid-template-columns:repeat(var(--cols),1fr);grid-template-rows:repeat(2,1fr)}
.card{background:#f2f2f7;border-radius:9px;overflow:hidden;display:flex;flex-direction:column;color:#1c1c1e;min-height:0}
.hd{padding:7px 10px 6px;display:grid;grid-template-columns:1fr auto;row-gap:1px;background:#d1d1d6;color:#1c1c1e}
.hd.warn{background:#ffb020;color:#1c1c1e}.hd.late{background:#ee2a24;color:#fff}.hd.done{background:#d1d1d6;color:#1c1c1e}
.nm{font-size:19px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ty{font-size:18px;font-weight:700;text-align:right}
.tm{font-size:13px;font-weight:600;opacity:.85;font-variant-numeric:tabular-nums}
.sr{font-size:12px;font-weight:600;text-align:right;opacity:.85;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:160px}
.pb{padding:8px 12px;color:#636366;font-size:15px;border-bottom:1px solid #d8d8dd}
.body{flex:1;overflow:hidden;position:relative}
.ln{display:grid;grid-template-columns:22px 1fr 22px;padding:9px 10px 9px 12px;border-bottom:1px solid #dcdce0;cursor:pointer}
.ln .q{font-size:16px;color:#3a3a3c}.ln .n{font-size:16px;font-weight:500;letter-spacing:.01em}
.ln .v{color:#d0303a;font-size:15px;margin-top:3px}.ln .m{color:#2c62c9;font-size:15px;margin-top:3px}
.ln .m.rm{color:#d0303a}.ln .m.ad{color:#1d8f3a}
.ln .f{color:#8e8e93;font-size:13px;font-style:italic;margin-top:3px}
.ln .nt{color:#636366;font-size:14px;font-style:italic;margin-top:3px}
.ln .ck{color:#8e8e93;font-size:16px;text-align:right}
.ln.x{opacity:.38}.ln.x .n{text-decoration:line-through}
.more{position:absolute;left:0;right:0;bottom:0;height:34px;background:linear-gradient(transparent,#f2f2f7);pointer-events:none}
.ft{padding:8px 10px 10px;display:flex;gap:8px}
.btn{flex:1;height:40px;border-radius:20px;background:#e5e5ea;display:flex;align-items:center;justify-content:center;
font-size:15px;font-weight:600;color:#3a3a3c;cursor:pointer}
.btn:active{background:#c7c7cc}
#empty{position:absolute;top:84px;left:0;right:0;bottom:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px}
#empty b{font-size:22px}#empty div{font-size:15px;color:#8e8e93}
#warnbar{position:absolute;bottom:10px;left:50%;transform:translateX(-50%);background:#ee2a24;color:#fff;padding:6px 14px;border-radius:14px;font-size:13px;font-weight:700;display:none}
</style></head><body>
<div id=top><span id=clock></span><span id=title>FRYER - Prep</span></div>
<div id=bar><div class=rb>&#9776;</div><div class=rb onclick="load(1)">&#8635;</div><span id=sync>Last synced just now</span>
<div id=seg><div id=sgD onclick="setView('done')">Completed</div><div id=sgO class=on onclick="setView('open')">0 Open</div></div>
<div id=right><span class=pill id=online><span class=dot></span>Online</span>
<div id=pager><span id=pp onclick="page(-1)">&lsaquo;</span><b id=pn>1</b><span id=pnx onclick="page(1)">&rsaquo;</span></div></div></div>
<div id=grid></div><div id=empty><b>FRYER</b><b>No Open Tickets</b><div>This station is online and accepting orders.</div></div>
<div id=warnbar></div>
<script>
let D={open:[],done:[],cfg:{warn_min:5,late_min:10,title:'FRYER - Prep'}},view='open',pg=0,lastSig='',seen=null,okAt=Date.now();
const SOUND=/[?&]sound=1/.test(location.search);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function cols(){return Math.max(2,Math.min(6,Math.floor(innerWidth/300)))}
function hm(ms){const d=new Date(ms);let h=d.getHours(),m=d.getMinutes();const ap=h>=12?'PM':'AM';h=h%12||12;return h+':'+String(m).padStart(2,'0')+' '+ap}
function el(ms){let s=Math.max(0,Math.floor((Date.now()-ms)/1000));const h=Math.floor(s/3600),m=Math.floor(s%3600/60);s%=60;
 return (h?h+':'+String(m).padStart(2,'0'):m)+':'+String(s).padStart(2,'0')}
function ago(ms){const m=Math.floor((Date.now()-ms)/60000);return m<60?m+' min. ago':Math.floor(m/60)+' hr. ago'}
function modCls(m){const u=m.toUpperCase();return /^(NO |REMOVE|WITHOUT|HOLD)/.test(u)?'m rm':/^(ADD|EXTRA|PLUS)/.test(u)?'m ad':'m'}
function card(t,done){
 const age=(Date.now()-(t.due||t.created))/60000;
 const cls=done?'done':age>=D.cfg.late_min?'late':age>=D.cfg.warn_min?'warn':'';
 let h=`<div class=card><div class="hd ${cls}"><div class=nm>${esc(t.name)}</div><div class=ty>${esc(t.type)}</div>`+
  `<div class=tm data-t="${done?'':t.due||t.created}">${done?hm(t.done_at)+', '+ago(t.done_at):el(t.due||t.created)}</div><div class=sr>${esc(t.src)}</div></div>`;
 if(t.due) h+=`<div class=pb>Prepare by ${hm(t.due)}</div>`;
 h+='<div class=body>';
 for(const l of t.lines){
  const x=(t.struck||[]).includes(l.k);
  h+=`<div class="ln${x?' x':''}" onclick="act('${t.id}','strike','${l.k}')"><div class=q>${l.q}</div><div><div class=n>${esc(l.n.toUpperCase())}</div>`;
  if(l.v) h+=`<div class=v>${esc(l.v.toUpperCase())}</div>`;
  for(const m of (l.mods||[])) h+=`<div class="${modCls(m)}">${esc(m.toUpperCase())}</div>`;
  if(l.for) h+=`<div class=f>for ${esc(l.for)}</div>`;
  if(l.note) h+=`<div class=nt>${esc(l.note)}</div>`;
  h+=`</div><div class=ck>${x?'&#10003;':''}</div></div>`;
 }
 h+='<div class=more></div></div><div class=ft>'+(done?`<div class=btn onclick="act('${t.id}','recall')">&#8634; Recall ticket</div>`
   :`<div class=btn onclick="act('${t.id}','bump')">&#10003; Done</div>`)+'</div></div>';
 return h}
function render(){
 const list=view==='open'?D.open:D.done,c=cols(),per=c*2,np=Math.max(1,Math.ceil(list.length/per));
 if(pg>=np)pg=np-1;
 document.getElementById('grid').style.setProperty('--cols',c);
 document.getElementById('grid').innerHTML=list.slice(pg*per,pg*per+per).map(t=>card(t,view==='done')).join('');
 document.getElementById('empty').style.display=(view==='open'&&!list.length)?'flex':'none';
 document.getElementById('sgO').textContent=D.open.length+' Open';
 document.getElementById('sgO').className=view==='open'?'on':'';document.getElementById('sgD').className=view==='done'?'on':'';
 document.getElementById('pn').textContent=pg+1;
 document.getElementById('pp').className=pg>0?'ok':'';document.getElementById('pnx').className=pg<np-1?'ok':'';
 document.getElementById('title').textContent=D.cfg.title||'FRYER - Prep';
 document.querySelectorAll('.body').forEach(b=>{b.querySelector('.more').style.display=b.scrollHeight>b.clientHeight+4?'block':'none'});
}
function setView(v){view=v;pg=0;render()}
function page(d){pg=Math.max(0,pg+d);render()}
function beep(){try{const a=new (window.AudioContext||window.webkitAudioContext)(),o=a.createOscillator(),g=a.createGain();
 o.connect(g);g.connect(a.destination);o.frequency.value=880;g.gain.value=.25;o.start();o.stop(a.currentTime+.25)}catch(e){}}
async function load(force){
 try{const r=await fetch('/api/fryer_board',{cache:'no-store'});const d=await r.json();okAt=Date.now();
  const ids=new Set(d.open.map(t=>t.id));
  if(seen&&SOUND&&[...ids].some(i=>!seen.has(i)))beep();seen=ids;
  const sig=JSON.stringify([d.open,d.done.map(t=>t.id),(d.totals||[]).map(t=>Math.floor((t.age||0)/60))]);D=d;
  if(force||sig!==lastSig){lastSig=sig;render()}
  const wb=document.getElementById('warnbar');
  if(d.board_age_s>60){wb.textContent='Orders feed delayed ('+d.board_age_s+'s)';wb.style.display='block'}
  else if(d.cat_err){wb.textContent='Menu lookup: '+d.cat_err;wb.style.display='block'}else wb.style.display='none';
 }catch(e){}
}
async function act(id,a,k){
 if(a==='strike'&&view==='done')return;
 const t=[...D.open,...D.done].find(x=>x.id===id);
 if(t&&a==='strike'){const s=new Set(t.struck||[]);s.has(k)?s.delete(k):s.add(k);t.struck=[...s];render()}
 if(t&&a==='bump'){D.open=D.open.filter(x=>x.id!==id);t.done_at=Date.now();D.done.unshift(t);render()}
 if(t&&a==='recall'){D.done=D.done.filter(x=>x.id!==id);D.open.push(t);view='open';render()}
 try{await fetch('/api/fryer_action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,act:a,k})})}catch(e){}
 lastSig='';load();
}
function tick(){
 document.getElementById('clock').textContent=hm(Date.now());
 document.querySelectorAll('.tm[data-t]').forEach(e=>{const t=+e.dataset.t;if(t)e.textContent=el(t)});
 const s=Math.floor((Date.now()-okAt)/1000);
 document.getElementById('sync').textContent=s<10?'Last synced just now':'Last synced '+s+'s ago';
 document.getElementById('online').innerHTML=s<30?'<span class=dot></span>Online':'<span class=dot style="background:#ee2a24"></span>Offline';
}
addEventListener('resize',()=>render());
setInterval(tick,1000);setInterval(load,2000);setInterval(()=>{lastSig='';load()},30000);
tick();load(1);
</script></body></html>"""


# /fried page (owner 8 Nov) = the /fryer tickets shown just as Square shows them, under three BIG total boxes
# (tenders / thigh fillets / wings for every open order added together).
def _fried_page():
    pg=FRYER_PAGE
    for a,b in [("<title>Fryer</title>","<title>Fried Chicken</title>"),
                ("'/api/fryer_board'","'/api/fried_board'"),("'/api/fryer_action'","'/api/fried_action'"),
                ("<b>FRYER</b><b>No Open Tickets</b>","<b>FRIED CHICKEN</b><b>Nothing to cook</b>"),
                ("#grid{position:absolute;top:84px;","#grid{position:absolute;top:calc(84px + 38vh);"),
                ("grid-template-rows:repeat(2,1fr)}","grid-template-rows:1fr}"),
                ("#empty{position:absolute;top:84px;","#empty{position:absolute;top:calc(84px + 38vh);"),
                ("</style>","""#tot{position:absolute;top:84px;left:8px;right:8px;height:calc(38vh - 8px);display:flex;gap:8px}
.tl{flex:1;border-radius:14px;background:#1c1c1e;display:flex;flex-direction:column;align-items:center;justify-content:center;min-width:0}
.tl b{font-size:min(6.2vw,22vh);line-height:1;font-weight:800;color:#ff9f0a;font-variant-numeric:tabular-nums}
.tl span{font-size:min(1.6vw,3.8vh);font-weight:700;letter-spacing:.04em;color:#e5e5ea;margin-top:4px;text-align:center;line-height:1.1}
.tl.fr0{margin-left:14px}
.tl i{font-style:normal;font-size:min(1.8vw,2.8vh);color:#8e8e93;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:95%}
.tl.z b{color:#48484a}.tl.z span{color:#636366 !important}
.tl.w{background:#3a2a00;box-shadow:inset 0 0 0 4px #ff9f0a}.tl.l{background:#4a0d0d;box-shadow:inset 0 0 0 4px #ff453a}.tl.l b{color:#fff}
</style>"""),
                ("<div id=grid></div>","<div id=tot></div><div id=grid></div>"),
                ("per=c*2,","per=c,"),
                ("document.getElementById('title').textContent=D.cfg.title||'FRYER - Prep';",
                 "document.getElementById('title').textContent=D.cfg.title||'FRYER - Prep';"
                 "const NM={beef:'BEEF',slider:'SLIDER',grilled:'GRILLED CHICKEN',pulled:'PULLED CHICKEN',vegan:'VEGAN',bacon:'BACON',chicken:'FRIED PIECES',fillet:'THIGH',tender:'TENDERS',wing:'WINGS',nugget:'NUGGETS',popcorn:'POPCORN'};"
                 "document.getElementById('tot').innerHTML=(D.totals||[]).map(t=>{const x=[];if(t.soon)x.push('+'+t.soon+' pre-order soon');"
                 "if(t.trays.length)x.push('+'+t.trays.join(', '));const lv=!t.n?'':t.age>=(D.cfg.late_min||10)*60?' l':t.age>=(D.cfg.warn_min||5)*60?' w':'';const fr0=t.kind=='tender'?' fr0':'';return `<div class=\"tl${t.n||x.length?'':' z'}${lv}${fr0}\"><b>${t.n}</b><span style=\"color:${['tender','fillet','wing'].includes(t.kind)?'#60A5FA':'#F59E0B'}\">${NM[t.kind]||t.kind}</span><i>${esc(x.join(' · '))||'&nbsp;'}</i></div>`}).join('');")]:
        assert pg.count(a)==1,a
        pg=pg.replace(a,b)
    return pg
FRIED_PAGE=_fried_page()
# 11 Dec 2026: protein board (Marcel) - totals bar + 12 order boxes, meat counts only
PROTEIN_PAGE=r"""<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Proteins</title><style>
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%;background:#000;color:#fff;font-family:"Segoe UI",Roboto,Arial,sans-serif;overflow:hidden;user-select:none}
.tot{height:21vh;background:#141414;display:flex;border-bottom:3px solid #333}
.st{display:flex;flex-direction:column;min-width:0}.st h5{font-size:1.5vh;letter-spacing:.2em;padding:1vh 1.6vh 0;color:#F59E0B}.st.f h5{color:#60A5FA}
.st .r{display:flex;flex:1}
.c{width:9.7vw;display:flex;flex-direction:column;align-items:center;justify-content:center}
.c b{font-size:min(10.5vh,6vw);line-height:.95;font-weight:800;color:#F59E0B;font-variant-numeric:tabular-nums}.st.f .c b{color:#60A5FA}
.c span{font-size:min(2vh,1.15vw);font-weight:800;letter-spacing:.06em;color:#ddd}
.c.z b{color:#333!important}.c.z span{color:#555}
.sep{width:3px;background:#333;margin:1.6vh .5vw}
.clock{margin-left:auto;padding:1.3vh 1.2vw;text-align:right;color:#888;font-size:1.9vh;font-weight:700;white-space:nowrap}.clock b{display:block;color:#fff;font-size:2.8vh}
.clock em{display:block;font-style:normal;color:#EF4444;font-size:1.6vh;margin-top:.6vh}
.grid{display:grid;grid-template-columns:repeat(6,1fr);grid-template-rows:repeat(2,1fr);gap:1vh;padding:1vh;height:79vh}
.o{background:#1c1c1e;border-radius:10px;overflow:hidden;display:flex;flex-direction:column;border:2px solid #2c2c2e;cursor:pointer}
.o.w{border-color:#F59E0B}.o.l{border-color:#EF4444}.o.pre{opacity:.5}
.h{display:flex;justify-content:space-between;align-items:center;padding:.8vh 1.1vh;background:#2c2c2e;font-size:2.1vh;font-weight:800;gap:6px}
.h>div:first-child{min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.o.w .h{background:#4a3500}.o.l .h{background:#5c1010}
.h i{font-style:normal;font-size:1.25vh;font-weight:700;color:#aaa;display:block}
.ls{padding:1vh 1.3vh;display:flex;flex-direction:column;gap:.6vh}
.p{font-size:3.2vh;font-weight:800;display:flex;gap:1.1vh;align-items:baseline}
.p b{min-width:4.2vh;text-align:right}.p span{font-size:2.4vh;letter-spacing:.04em}
.g{color:#FBBF24}.fr{color:#93C5FD}
.empty{background:#0d0d0d;border:2px dashed #1f1f1f;cursor:default}
#undo{position:fixed;left:50%;bottom:3vh;transform:translateX(-50%);background:#fff;color:#000;font-weight:800;font-size:2.4vh;padding:1.4vh 3vh;border-radius:40px;display:none;cursor:pointer}
</style></head><body>
<div class=tot id=tot></div><div class=grid id=grid></div><div id=undo></div>
<script>
const LB={beef:'BEEF',slider:'SLIDER',grilled:'GRILLED',pulled:'PULLED',vegan:'VEGAN',bacon:'BACON',tender:'TENDERS',fillet:'THIGH',wing:'WINGS'};
const FRY=new Set(['tender','fillet','wing']);
let D=null,okAt=0,fails=0,undoT=null,hide=new Set();
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const pad=n=>String(n).padStart(2,'0');
const hm=t=>{const d=new Date(t);let h=d.getHours()%12||12;return h+':'+pad(d.getMinutes())};
const el=t=>{const s=Math.max(0,Math.floor((Date.now()-t)/1000));return Math.floor(s/60)+':'+pad(s%60)};
const SRC=s=>{s=(s||'').toLowerCase();return s.includes('uber')?'Uber':s.includes('door')?'DoorDash':s.includes('kiosk')?'Kiosk':s.includes('online')||s.includes('app')?'Online':s.includes('point of sale')||s=='pos'?'Counter':(s||'')};
function start(t){return t.due?t.due-15*60000:t.created}
function render(){
 if(!D)return;
 const tt=D.totals||[],g=tt.filter(t=>!FRY.has(t.kind)),f=tt.filter(t=>FRY.has(t.kind));
 const cell=t=>`<div class="c ${t.n?'':'z'}"><b>${t.n}</b><span>${LB[t.kind]||t.kind.toUpperCase()}</span></div>`;
 const open=D.open.filter(t=>!hide.has(t.id));
 const lag=Math.floor((Date.now()-okAt)/1000);
 document.getElementById('tot').innerHTML=`<div class=st><h5>GRILL</h5><div class=r>${g.map(cell).join('')}</div></div><div class=sep></div><div class="st f"><h5>FRYER</h5><div class=r>${f.map(cell).join('')}</div></div>`+
  `<div class=clock>${open.length} order${open.length==1?'':'s'}<b>${hm(Date.now())}</b>${(fails>=3&&lag>30)||(D.board_age_s||0)>90?'<em>Not updating</em>':''}</div>`;
 const now=Date.now(),W=(D.cfg.warn_min||5)*60000,L=(D.cfg.late_min||10)*60000;
 const list=open.slice().sort((a,b)=>start(a)-start(b)).slice(0,12);
 document.getElementById('grid').innerHTML=list.map(t=>{
  const pre=t.due&&t.due-now>15*60000,age=now-start(t),cl=pre?'pre':age>=L?'l':age>=W?'w':'';
  const per={};for(const l of t.lines){if((t.struck||[]).includes(l.k))continue;for(const c of l.cook)per[c.kind]=(per[c.kind]||0)+c.n}
  const ks=tt.map(x=>x.kind).filter(k=>per[k]);
  return `<div class="o ${cl}" onclick="done('${t.id}')"><div class=h><div>${esc(t.name)}<i>${esc(SRC(t.src))}${t.due?' · Pre-order '+hm(t.due):''}</i></div><div>${pre?hm(t.due):el(start(t))}</div></div>`+
   `<div class=ls>${ks.map(k=>`<div class="p ${FRY.has(k)?'fr':'g'}"><b>${per[k]}</b><span>${LB[k]||k.toUpperCase()}</span></div>`).join('')}</div></div>`}).join('')+
  Array(Math.max(0,12-list.length)).fill('<div class="o empty"></div>').join('');
}
async function load(){try{const r=await fetch('/api/fried_board',{cache:'no-store'});D=await r.json();okAt=Date.now();fails=0;render()}catch(e){fails++;render()}}
async function done(id){
 hide.add(id);render();const u=document.getElementById('undo'),t=D.open.find(x=>x.id===id);
 u.textContent='Done: '+(t?t.name:'')+'  — tap to UNDO';u.style.display='block';u.onclick=()=>{hide.delete(id);u.style.display='none';clearTimeout(undoT);render()};
 clearTimeout(undoT);undoT=setTimeout(async()=>{u.style.display='none';if(!hide.has(id))return;
  try{await fetch('/api/fried_action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id,act:'bump'})})}catch(e){}
  await load();hide.delete(id);render()},5000);
}
load();setInterval(load,3000);setInterval(render,1000);
</script></body></html>
"""

# ── FRYER BOARD (/fryer) — our own prep screen for the chip fryer (25 Oct 2026) ───────────────────
# Square routes a MODIFIER with its parent item, so a chicken pack's CHIPS side lands on the Chicken KDS,
# never the Fryer one. This board rebuilds the fryer's work from the order data the dash already polls
# (_KDS_RAW): every line item in a fryer kitchen category (FRYER / FRYER FROZEN by default) PLUS any
# modifier on any other item whose name is a fryer item (CHIPS, SWEET POTATO CHIPS, ONION RINGS, ...).
# Read-only towards Square. Staff may tap items / bump tickets here (state in db["fryer_board_state"]);
# tickets also clear on their own: online/delivery when the Pass bumps (fulfillment PREPARED), counter (POS)
# tickets when the Pass screen-reader sees them bumped, else after pos_timeout_min.
_FRYER_DEFAULTS={"categories":["FRYER","FRYER FROZEN"],"exclude":["CATER"],"pos_timeout_min":30,
                 "sched_lead_min":20,"warn_min":5,"late_min":10,"completed_hours":3,"title":"FRYER - Prep"}
def _fryer_cfg():
    c=dict(_FRYER_DEFAULTS); c.update(db.get("fryer_board") or {}); return c
_FRYER_CAT={"ts":0,"var":set(),"names":set(),"err":""}
def _fryer_norm(s):
    s=re.sub(r'\s+',' ',(s or "").upper().replace("&"," AND ")).strip()
    return re.sub(r'^(SIDE|ADD|EXTRA)\s+','',s)
def _fryer_catalog():
    # variation ids + item names that belong to the fryer kitchen categories; refreshed every 30 min
    if time.time()-_FRYER_CAT["ts"]<1800 and _FRYER_CAT["names"]: return _FRYER_CAT
    try:
        want={x.strip().upper() for x in _fryer_cfg()["categories"]}
        cats={o["id"] for o in _sq_catalog_list("CATEGORY")
              if ((o.get("category_data") or {}).get("name") or "").strip().upper() in want}
        var=set(); names=set()
        for it in _sq_catalog_list("ITEM"):
            d=it.get("item_data") or {}
            if not any((c.get("id") in cats) for c in (d.get("categories") or [])): continue
            names.add(_fryer_norm(d.get("name")))
            for v in d.get("variations") or []: var.add(v.get("id"))
        if names: _FRYER_CAT.update({"ts":time.time(),"var":var,"names":names,"err":""})
        else: _FRYER_CAT.update({"ts":time.time()-1500,"err":"no fryer items found"})
    except Exception as e:
        _FRYER_CAT["err"]=str(e)[:160]; _FRYER_CAT["ts"]=time.time()-1500   # retry in ~5 min
    return _FRYER_CAT
def _fryer_state(key="fryer_board_state"):
    st=db.setdefault(key,{})
    for k in ("bumped","struck","recalled"): st.setdefault(k,{})
    return st
def _fryer_lines(o,cat,excl):
    out=[]
    for i,li in enumerate(o.get("line_items") or []):
        nm=(li.get("name") or "").strip()
        if not nm or any(x in nm.upper() for x in excl): continue
        var=(li.get("variation_name") or "").strip()
        if var.lower()=="regular": var=""
        try: q=int(float(li.get("quantity") or 1))
        except (TypeError,ValueError): q=1
        mods=[(m.get("name") or "").strip() for m in (li.get("modifiers") or []) if m.get("name")]
        note=(li.get("note") or "").strip()
        if li.get("catalog_object_id") in cat["var"] or _fryer_norm(nm) in cat["names"]:
            out.append({"k":"%d"%i,"q":q,"n":nm,"v":var,"mods":mods,"note":note,"for":""})
            continue
        sides=[m for m in mods if _fryer_norm(m) in cat["names"]]   # fryer sides chosen as modifiers on another item
        if sides:                                         # show it like Square does: the pack, with its fryer side(s) under it
            out.append({"k":"%d"%i,"q":q,"n":nm,"v":var,"mods":sides,"note":"","for":""})
    return out
def _fryer_payload():
    cfg=_fryer_cfg(); cat=_fryer_catalog(); excl=[x.upper() for x in cfg["exclude"] if x]
    p=_station_payload(cfg,_fryer_state(),lambda o:_fryer_lines(o,cat,excl))
    p.update({"cat_err":cat["err"],"cat_n":len(cat["names"])}); return p
_PASS_SEEN={}            # order id -> last time the Pass screen-reader saw its ticket open (runtime only)
def _station_payload(cfg,st,lines_of,burger=False):
    # shared ticket feed for our own station boards (/fryer, /fried): which orders are open / done, from _KDS_RAW
    now=time.time()
    hide={s.strip().lower() for s in (db.get("orders_hide_sources") or ["Payment Links"]) if str(s).strip()}
    pass_bumped={str(b.get("name","")).strip().lstrip('#') for b in (KDS_SCREEN.get("bumped") or {}).values()}
    # The Pass screen-reader can miss the moment of a bump (misread frame, Completed tab open...). So also:
    # a ticket we have SEEN on the Pass that is no longer there while the reader is healthy = cleared (8 Nov).
    pass_open=set((KDS_SCREEN.get("open") or {}).keys())
    reader_ok=now-(KDS_SCREEN.get("at") or 0)<30 and not KDS_SCREEN.get("err")
    for k in [k for k,v in _PASS_SEEN.items() if now-v>2*86400]: _PASS_SEEN.pop(k,None)
    open_t=[]; done_t=[]
    for o in (_KDS_RAW.get("orders") or []):
        oid=o.get("id")
        if not oid or not o.get("fulfillments"): continue
        src=((o.get("source") or {}).get("name") or "").strip()
        if src.lower() in hide: continue
        ff=[(f.get("state") or "").upper() for f in o.get("fulfillments") or []]
        if ff and all(s in ("CANCELED","CANCELLED","FAILED") for s in ff): continue
        created=_parse_dt(o.get("created_at"))
        if not created: continue
        if now-created.timestamp()>2*86400 and not any(s in ("PROPOSED","RESERVED") for s in ff): continue
        lines=lines_of(o)
        if not lines: continue
        due=None; rname=""; dtype=""
        for f in o.get("fulfillments") or []:
            pd=f.get("pickup_details") or {}; dd=f.get("delivery_details") or {}
            if not dtype:
                dtype=("Delivery" if (dd or (f.get("type") or "").upper()=="DELIVERY") else
                       "Takeaway" if src.lower() in ("point of sale","") else "Pickup")
            if (pd.get("schedule_type") or dd.get("schedule_type"))=="SCHEDULED":
                d=_parse_dt(pd.get("pickup_at") or dd.get("deliver_at"))
                if d and (due is None or d<due): due=d
            rec=pd.get("recipient") or dd.get("recipient") or {}
            rname=rname or (rec.get("display_name") or "")
        tname=(o.get("ticket_name") or "").strip()
        num=tname.lstrip('#') if re.fullmatch(r'#?\d+',tname) else ""
        name=num or tname or rname or ("#"+oid[-5:])
        if due and now<due.timestamp()-cfg["sched_lead_min"]*60: continue      # pre-order not due yet
        fulfilled=bool(ff) and all(s in ("PREPARED","COMPLETED","CANCELED","CANCELLED","FAILED") for s in ff)
        ispos=src.lower()=="point of sale"
        recalled=oid in st["recalled"] and oid not in st["bumped"]
        if _kds_key(name) in pass_open: _PASS_SEEN[oid]=now
        why=""
        if oid in st["bumped"]: why="fryer"
        elif burger and oid in ((db.get("cook_strip_state") or {}).get("bumped") or {}): why="burger"   # 11 Dec: bumped on the Burger KDS
        elif recalled: why="timeout" if now-st["recalled"][oid]>cfg["pos_timeout_min"]*60 else ""
        elif not ispos and fulfilled: why="pass"
        elif ispos and num and num in pass_bumped: why="pass"
        elif reader_ok and oid in _PASS_SEEN and _kds_key(name) not in pass_open and now-_PASS_SEEN[oid]>20: why="pass"
        elif ispos and now-created.timestamp()>cfg["pos_timeout_min"]*60: why="timeout"
        elif not due and now-created.timestamp()>18*3600: why="timeout"
        ref=(o.get("reference_id") or "").strip()
        sub=src if (not ref or len(ref)>14 or ispos) else src+" #"+ref.lstrip('#')
        t={"id":oid,"name":name,"type":dtype,"src":sub,"created":int(created.timestamp()*1000),
           "due":int(due.timestamp()*1000) if due else None,"lines":lines,
           "struck":st["struck"].get(oid) or []}
        if why:
            bt=st["bumped"].get(oid) or (_parse_dt(o.get("updated_at")) or created).timestamp()
            if why=="timeout": bt=max(bt,created.timestamp())
            if now-bt<cfg["completed_hours"]*3600: t["done_at"]=int(bt*1000); t["why"]=why; done_t.append(t)
        else:
            open_t.append(t)
    open_t.sort(key=lambda t:(t["due"] or t["created"]))
    done_t.sort(key=lambda t:t["done_at"],reverse=True)
    return {"open":open_t,"done":done_t[:60],"ts":int(now*1000),"board_age_s":int(now-(_KDS_RAW.get("ts") or 0)),
            "cfg":{k:cfg[k] for k in ("warn_min","late_min","title")}}
@app.route("/api/fryer_board")
def api_fryer_board():
    return jsonify(_fryer_payload())
@app.route("/api/fryer_action",methods=["POST"])
def api_fryer_action():
    return _station_action("fryer_board_state")
def _station_action(key):
    d=request.get_json(silent=True) or {}; oid=str(d.get("id") or ""); act=d.get("act")
    if not oid: return jsonify({"ok":False})
    with data_lock:
        st=_fryer_state(key); now=time.time()
        if act=="bump": st["bumped"][oid]=now; st["recalled"].pop(oid,None)
        elif act=="recall": st["bumped"].pop(oid,None); st["recalled"][oid]=now
        elif act=="strike":
            k=str(d.get("k") or ""); cur=set(st["struck"].get(oid) or [])
            cur.symmetric_difference_update({k}); st["struck"][oid]=sorted(cur)
        for b in ("bumped","recalled"):                      # forget state older than 2 days
            for k in [k for k,v in st[b].items() if now-v>172800]: st[b].pop(k,None)
        live={o.get("id") for o in (_KDS_RAW.get("orders") or [])}
        for k in [k for k in st["struck"] if k not in live and k!=oid]: st["struck"].pop(k,None)
        save_data(db)
    return jsonify({"ok":True})
@app.route("/fryer")
def fryer_page():
    return Response(FRYER_PAGE,mimetype="text/html")


# ── FRIED CHICKEN BOARD (/fried) — what the back-kitchen chicken fryer has to cook (8 Nov 2026) ──────────
# Same ticket feed as /fryer, but each line is turned into fried PIECES (bone-in pieces, burger fillets,
# tenders, wings, nuggets, popcorn) and the open tickets are added up in big tiles at the top, so the cook
# sees "drop 7 pieces + 4 tenders" at a glance. Piece counts come from the menu descriptions (TENDER BOX =
# 3 tenders, TINY TENDERS = 2, ...). "FRIED CHICKEN" chosen as the whole chicken in a pack = 9 pieces.
# Grilled tenders (Choose tenders: GRILLED) and the $1 hot-bar wings are not counted. Kinds shown and
# per-item counts can be changed in db["fried_board"] without a code change.
_FRIED_DEFAULTS={"kinds":["beef","slider","grilled","pulled","vegan","bacon","tender","fillet","wing"],"exclude":[],   # 11 Dec: all Burger proteins
                                   # owner 8 Nov: only these three for now
                 "pos_timeout_min":30,"sched_lead_min":45,"warn_min":5,"late_min":10,"completed_hours":3,
                 "title":"PROTEINS - Grill & Fryer","whole_fried_pcs":9,
                 "items":{"TENDER BOX":["tender",3],"4 CHICKEN TENDERS":["tender",4],"2 TENDERS + CHIPS":["tender",2],
                          "TINY TENDERS PACK":["tender",2],"FRIED CHICKEN BURGER":["fillet",1],
                          "BULLDOG CHICKEN SANDWICH":["fillet",1],"FRIED CHICKEN FAMILY PACK":["chicken",9],
                          "6 HOT WINGS":["wing",6],"MINI BRUNOS NUGGET PACK":["nugget",6],"POPCORN CHICKEN":["popcorn",1]}}
_FRIED_LABEL={"chicken":"piece","fillet":"thigh fillet","tender":"tender","wing":"wing","nugget":"nugget","popcorn":"popcorn",
              "beef":"beef patty","slider":"slider","grilled":"grilled chicken","pulled":"pulled chicken","vegan":"vegan patty","bacon":"bacon"}
_FRIED_PLURAL={"beef patty":"beef patties","vegan patty":"vegan patties","grilled chicken":"grilled chicken","pulled chicken":"pulled chicken","bacon":"bacon"}
def _fried_word(k,n):
    w=_FRIED_LABEL.get(k,k); return (w if n==1 else _FRIED_PLURAL.get(w,w+"s")).upper()
def _fried_cfg():
    c=dict(_FRIED_DEFAULTS); c.update(db.get("fried_board") or {}); return c
def _fried_pieces(nm,var,mods,cfg):
    """fried pieces in ONE of this line item: [(kind, count, 'tray' or '')]"""
    N=_fryer_norm(nm); V=(var or "").upper(); M=[(re.sub(r'\s+',' ',m.upper()).strip(),q) for m,q in mods]
    if "$1 WING" in N or any(m=="GRILLED" for m,_ in M): return []      # hot-bar wings / grilled tenders
    out=[]
    tray="CATERING TRAY" in V
    num=re.search(r'(\d+)',V)
    if tray and N in ("POPCORN CHICKEN","CHICKEN NUGGETS"):
        out.append(("popcorn" if "POPCORN" in N else "nugget",1,V.replace(" CATERING TRAY","").strip()+" tray"))
    elif N=="TENDER BOX" and any(re.fullmatch(r'(\d+) TENDERS?',m) for m,_ in M):   # 11 Dec: new single-item box, 3/4/5/6 chosen
        out.append(("tender",sum(int(m.split()[0])*q for m,q in M if re.fullmatch(r'(\d+) TENDERS?',m)),""))
    elif N in cfg["items"]:
        k,n=cfg["items"][N]; out.append((k,n,""))
    elif N=="FRIED CHICKEN":
        m=re.search(r'(\d+)\s*PC',V) or next((re.search(r'(\d+)\s*PC',m) for m,_ in M if re.search(r'(\d+)\s*PC',m)),None)
        out.append(("chicken",int(m.group(1)) if m else 1,""))
    elif re.fullmatch(r'(\d+) PCS FRIED CHICKEN(?: PACK)?',N):
        out.append(("chicken",int(N.split()[0]),""))
    elif re.fullmatch(r'(\d+) (?:TINY )?TENDERS?',N):          # combo parts since 12 Nov (Tender Box, kids, specials)
        out.append(("tender",int(N.split()[0]),""))
    elif re.fullmatch(r'(\d+) NUGGETS?',N):
        out.append(("nugget",int(N.split()[0]),""))
    elif N=="WINGS" and num: out.append(("wing",int(num.group(1)),""))
    elif N=="CHICKEN NUGGETS": out.append(("nugget",int(num.group(1)) if num else 6,""))
    for m,q in M:
        a=re.fullmatch(r'ADD (\d+) TENDERS?',m)
        if a: out.append(("tender",int(a.group(1))*q,""))
        elif m in ("ADD CHICKEN PATTY","ADD FRIED CHICKEN PATTY"): out.append(("fillet",q,""))
        elif m=="FRIED CHICKEN": out.append(("chicken",cfg["whole_fried_pcs"]*q,""))
    return [x for x in out if x[0] in cfg["kinds"]]
def _fried_lines(o,cfg):
    out=[]; excl=[x.upper() for x in cfg["exclude"] if x]
    for i,li in enumerate(o.get("line_items") or []):
        nm=(li.get("name") or "").strip()
        if not nm or any(x in nm.upper() for x in excl): continue
        var=(li.get("variation_name") or "").strip()
        try: q=int(float(li.get("quantity") or 1))
        except (TypeError,ValueError): q=1
        mods=[]
        for m in li.get("modifiers") or []:
            if not m.get("name"): continue
            try: mq=int(float(m.get("quantity") or 1))
            except (TypeError,ValueError): mq=1
            mods.append(((m.get("name") or "").strip(),mq))
        pcs=[({"thigh":"fillet"}.get(k,k),n,"") for k,n in _cook_line(nm,var,1,mods).items() if {"thigh":"fillet"}.get(k,k) in cfg["kinds"]]   # 11 Dec: same rules as the Burger cook strip
        if not pcs: continue
        cook=[{"kind":k,"n":n*q,"tray":t} for k,n,t in pcs]
        per={}                                            # one figure per kind: TENDER BOX + ADD 1 TENDER = "4 TENDERS"
        for c in cook:
            if not c["tray"]: per[c["kind"]]=per.get(c["kind"],0)+c["n"]
        say=", ".join(["%d %s"%(n,_fried_word(k,n)) for k,n in per.items()]+
                      ["%d × %s"%(q,c["tray"].upper()) for c in cook if c["tray"]])
        if var.lower()=="regular": var=""
        out.append({"k":"%d"%i,"q":q,"n":nm,"v":var,"mods":[m for m,_ in mods],
                    "note":(li.get("note") or "").strip(),"for":"","cook":cook,"say":say})
    return out
def _fried_payload():
    cfg=_fried_cfg(); p=_station_payload(cfg,_fryer_state("fried_board_state"),lambda o:_fried_lines(o,cfg),burger=True)
    tot={k:{"n":0,"trays":[],"soon":0,"age":0} for k in cfg["kinds"]}; now_ms=time.time()*1000
    for t in p["open"]:
        later=bool(t["due"] and t["due"]-now_ms>15*60000)          # pre-order more than 15 min away
        for l in t["lines"]:
            if l["k"] in (t["struck"] or []): continue
            for c in l["cook"]:
                d=tot[c["kind"]]
                if c["tray"]: d["trays"].append(c["tray"])
                elif later: d["soon"]+=c["n"]
                else:
                    d["n"]+=c["n"]
                    d["age"]=max(d["age"],int((now_ms-(t["due"]-15*60000 if t["due"] else t["created"]))/1000))   # oldest wait, seconds
    p["totals"]=[dict(kind=k,**tot[k]) for k in cfg["kinds"]]
    return p
@app.route("/api/fried_board")
def api_fried_board():
    return jsonify(_fried_payload())
@app.route("/api/fried_action",methods=["POST"])
def api_fried_action():
    return _station_action("fried_board_state")
# ---- Burger KDS cook strip (11 Dec 2026) ----
_COOK_CHIPS = [  # order on the strip: (key, label, station)
    ("beef", "BEEF", "grill"), ("slider", "SLIDER", "grill"), ("grilled", "GRILLED", "grill"),
    ("pulled", "PULLED", "grill"), ("vegan", "VEGAN", "grill"), ("bacon", "BACON", "grill"),
    ("tender", "TEND", "fryer"), ("thigh", "THIGH", "fryer"), ("wing", "WING", "fryer"),
]

# item name -> {kind: count} for ONE of the item, before add-ons
_COOK_ITEMS = {
    "BRUNO BURGER": {"beef": 1},
    "CLASSIC CHEESE BURGER": {"beef": 1},
    "DOUBLE BRUNO BURGER": {"beef": 2},
    "BIG BRUNO BURGER": {"beef": 2, "bacon": 1},
    "6 STAR BURGER": {"beef": 3, "bacon": 1},
    "BRUNO SLIDER": {"slider": 1},
    "SLIDER": {"slider": 1},
    "KIDS SLIDER BOX": {"slider": 1},
    "GRILLED CHICKEN BURGER": {"grilled": 1},
    "GRAVY CHICKEN ROLL": {"pulled": 1},
    "SLAW CHICKEN ROLL": {"pulled": 1},
    "VEGAN BURGER": {"vegan": 1},
    "FRIED CHICKEN BURGER": {"thigh": 1},
    "BULLDOG CHICKEN SANDWICH": {"thigh": 1, "bacon": 1},
    "4 CHICKEN TENDERS": {"tender": 4},
    "2 TENDERS + CHIPS": {"tender": 2},
    "TINY TENDERS PACK": {"tender": 2},
    "6 HOT WINGS": {"wing": 6},
}
_COOK_ADDS = {"ADD BEEF PATTY": ("beef", 1), "ADD CHICKEN PATTY": ("thigh", 1), "ADD FRIED CHICKEN PATTY": ("thigh", 1),
        "ADD VEGAN PATTY": ("vegan", 1), "ADD STREAKY BACON": ("bacon", 1), "ADD BACON": ("bacon", 1),
        "REMOVE BACON": ("bacon", -1)}


def _cook_norm(s):
    return re.sub(r"\s+", " ", (s or "").upper()).strip()


def _cook_line(name, variation, qty, mods):
    """mods = [(name, qty)]; returns {kind: n} for the whole line (qty included)."""
    N, V = _cook_norm(name), _cook_norm(variation)
    M = [(_cook_norm(m), int(q or 1)) for m, q in mods]
    one = {}

    def add(k, n):
        one[k] = one.get(k, 0) + n

    pack = re.search(r"(\d+)", V)
    if N == "$1 WING":
        return {}                                            # hot-bar wings, not cooked to order
    if N in _COOK_ITEMS:
        for k, n in _COOK_ITEMS[N].items(): add(k, n)
    elif N == "TENDER BOX":                                  # new single item: 3 unless 4/5/6 chosen
        pick = [int(re.match(r"(\d+) TENDERS?$", m).group(1)) * q for m, q in M if re.match(r"(\d+) TENDERS?$", m)]
        add("tender", sum(pick) if pick else 3)
    elif re.fullmatch(r"(\d+) (?:TINY )?TENDERS?", N):        # old Tender Box combo parts, kids, specials
        add("tender", int(N.split()[0]))
    elif N == "WINGS" and pack:
        add("wing", int(pack.group(1)))
    elif N == "SLIDERS" and pack:                            # catering packs: filling chosen as modifier
        size = int(pack.group(1))
        beef = sum(q for m, q in M if m == "BEEF SLIDER"); chick = sum(q for m, q in M if m == "CHICKEN SLIDER")
        if beef and chick:                                   # mixed pack: split evenly (beef gets the odd one)
            add("slider", size - size // 2); add("thigh", size // 2)
        elif chick: add("thigh", size)
        else: add("slider", size)
    for m, q in M:
        a = re.fullmatch(r"ADD (\d+) TENDERS?", m)
        if a: add("tender", int(a.group(1)) * q)
        elif m in _COOK_ADDS:
            k, n = _COOK_ADDS[m]; add(k, n * q)
    if one.get("bacon", 0) < 0: one["bacon"] = 0
    try: qn = int(float(qty or 1))
    except (TypeError, ValueError): qn = 1
    return {k: n * qn for k, n in one.items() if n > 0}


def _cook_order(o):
    tot = {}
    for li in o.get("line_items") or []:
        mods = [(m.get("name"), m.get("quantity") or 1) for m in li.get("modifiers") or [] if m.get("name")]
        for k, n in _cook_line(li.get("name"), li.get("variation_name"), li.get("quantity"), mods).items():
            tot[k] = tot.get(k, 0) + n
    return tot

_COOK_COLOR={"grill":"#F59E0B","fryer":"#60A5FA"}
_COOK_MAX_MIN=90                       # safety net: an order never stays on the strip longer than this
def _cook_state():
    st=db.setdefault("cook_strip_state",{}); st.setdefault("bumped",{}); st.setdefault("passed",{}); return st
def _cook_strip_scale():
    """Size of the Burger KDS bubble (Cook Strip app 1.1+). Change cook_strip_scale.txt to resize it, no restart needed."""
    try:
        with open(os.path.join(BASE_DIR,"cook_strip_scale.txt"),encoding="utf-8") as f: v=float(f.read().strip())
        if 0.5<=v<=3: return v
    except Exception: pass
    return 1.45          # 12 Dec (Marcel): larger; above ~1.45 it covers the top of the tickets
def _cook_strip_payload():
    """Burger KDS cook strip: proteins on orders still showing on the Burger KDS (bumped there = gone)."""
    now=time.time(); now_ms=now*1000; st=_cook_state()
    for k in [k for k,v in st["bumped"].items() if now-v>6*3600]: st["bumped"].pop(k,None)
    for k in [k for k,v in list(st["passed"].items()) if now-v>6*3600]: st["passed"].pop(k,None)
    # Pass bump slips, used for TILL orders only: ticket name -> when the Pass cleared it. (15 Dec 2026: every order used to be
    # matched to these slips by name alone. Two kiosk orders were both called "James"; the Pass cleared the Mac & Cheese one and
    # the Big Bruno on the other stopped counting while it was still on the Burger screen. One or two burger orders a day share a name.)
    pass_bumped={}
    for b in list((KDS_SCREEN.get("bumped") or {}).values()):         # list(): other threads add slips while we read
        if not isinstance(b,dict): continue
        if re.match(r"(kiosk|square online|uber|doordash|menulog|deliveroo)",str(b.get("source") or "").strip().lower()): continue   # not a till slip
        k=str(b.get("name","")).strip().lstrip('#').lower()
        try: t=float(b.get("ts") or 0)
        except (TypeError,ValueError,OverflowError): t=0
        if k: pass_bumped[k]=max(pass_bumped.get(k,0),t)
    hide={x.strip().lower() for x in (db.get("orders_hide_sources") or ["Payment Links"]) if str(x).strip()}
    tot={}; n_open=0; open_list=[]
    for o in (_KDS_RAW.get("orders") or []):
        oid=o.get("id")
        if not oid or oid in st["bumped"] or oid in st["passed"] or not o.get("fulfillments"): continue
        src=((o.get("source") or {}).get("name") or "").strip()
        if src.lower() in hide: continue
        ff=[(f.get("state") or "").upper() for f in o.get("fulfillments") or []]
        if ff and all(x in ("CANCELED","CANCELLED","FAILED") for x in ff): continue
        created=_parse_dt(o.get("created_at"))
        if not created: continue
        due=None
        for f in o.get("fulfillments") or []:
            pd=f.get("pickup_details") or {}; dd=f.get("delivery_details") or {}
            if (pd.get("schedule_type") or dd.get("schedule_type"))=="SCHEDULED":
                d=_parse_dt(pd.get("pickup_at") or dd.get("deliver_at"))
                if d and (due is None or d<due): due=d
        start=(due.timestamp()-15*60) if due else created.timestamp()
        if now<start or now-start>_COOK_MAX_MIN*60: continue          # pre-order not due yet / safety net
        ispos=src.lower()=="point of sale"
        # Safety net - already cleared at the Pass (for when the Burger bump slip is missed).
        # Kiosk / online / delivery apps: Square marks THAT order PREPARED when the Pass clears it - exact, per order, and the
        # same rule the /fryer and /fried boards use. Till orders are COMPLETED the moment they are paid, so Square cannot
        # tell us; for those the Pass bump slip decides, a few lines down.
        if not ispos and ff and all(x in ("PREPARED","COMPLETED","CANCELED","CANCELLED","FAILED") for x in ff): continue
        tname=(o.get("ticket_name") or "").strip()
        rec={}
        for f in o.get("fulfillments") or []:
            rec=rec or (f.get("pickup_details") or {}).get("recipient") or (f.get("delivery_details") or {}).get("recipient") or {}
        name=(tname.lstrip('#') or rec.get("display_name") or "").strip()
        if ispos and name and pass_bumped.get(name.lower(),0)>=created.timestamp():   # till order: its Pass slip was printed after it was rung up
            st["passed"][oid]=now; continue    # remember it by order id: the Pass slip list forgets after 60 min, this bar keeps orders 90 min
        c={}
        for li in o.get("line_items") or []:
            mods=[(m.get("name"),m.get("quantity") or 1) for m in li.get("modifiers") or [] if m.get("name")]
            for k,n in _cook_line(li.get("name"),li.get("variation_name"),li.get("quantity"),mods).items(): c[k]=c.get(k,0)+n
        if not c: continue
        n_open+=1; open_list.append({"id":oid,"name":name,"c":c})
        for k,n in c.items(): tot[k]=tot.get(k,0)+n
    chips=[{"key":k,"label":lab,"n":tot.get(k,0),"color":_COOK_COLOR[stn],"station":stn} for k,lab,stn in _COOK_CHIPS]
    return {"chips":chips,"scale":_cook_strip_scale(),"orders":n_open,"open":open_list,"ts":int(now_ms),"board_age_s":int(now-(_KDS_RAW.get("ts") or 0))}
@app.route("/api/cook_bump",methods=["POST"])
def api_cook_bump():
    """Called by the print catcher when the Burger KDS bumps an order (its bump slip reaches the Lenovo)."""
    if request.remote_addr not in ("127.0.0.1","::1"): return jsonify({"ok":False,"err":"local only"}),403
    d=request.get_json(silent=True) or {}; oid=str(d.get("id") or "").strip()
    if not oid: return jsonify({"ok":False,"err":"no id"}),400
    with data_lock:
        _cook_state()["bumped"][oid]=time.time(); save_data(db)
    return jsonify({"ok":True,"id":oid})
@app.route("/api/cook_strip")
def api_cook_strip():
    return jsonify(_cook_strip_payload())
# -- HOW TO bubble (15 Dec 2026, Marcel): one chart bubble for every KDS; he switches each chart group ON / LOCKED / OFF per screen on /howto.
#    Routes live in howto_bp.py (arrives with the same self-update); charts + settings live outside the repo in BrunosServer/how-to. --
try:
    from howto_bp import howto_bp as _howto_bp
    app.register_blueprint(_howto_bp)
except Exception as _howto_err: print("howto: not loaded -",_howto_err)
@app.route("/fried")
def fried_page():
    if request.args.get("old"): return Response(FRIED_PAGE,mimetype="text/html")
    return Response(PROTEIN_PAGE,mimetype="text/html")
@app.route("/api/orders_debug2")
def api_orders_debug2():
    """Board triage: every order Square returned, with its fulfillment verdict and whether the board
    kept it — to diagnose 'the dash only shows online orders' against the physical KDS. (Re-added in
    the right place this time — its first version sat above the app's creation and crashed startup.)"""
    cfg=db.get("square_config",{}) or {}
    try: board=_kds_fetch(cfg)
    except Exception as e: return jsonify({"ok":False,"error":str(e)[:200]})
    rows=[{"src":b.get("src"),"name":b.get("name"),"icount":b.get("icount"),"created":b.get("created"),
           "fulfilled":b.get("fulfilled"),"on_board":(not b.get("fulfilled")),"sched":b.get("sched")} for b in board]
    kept=[r for r in rows if r["on_board"]]
    return jsonify({"ok":True,"fetched":len(rows),"on_board":len(kept),
                    "kept_by_source":{s:len([r for r in kept if r["src"]==s]) for s in set(r["src"] for r in kept)} if kept else {},
                    "dropped_recent":[r for r in rows if not r["on_board"]][-25:],"kept":kept})
@app.route("/api/order_ack",methods=["POST"])
def api_order_ack():
    oid=str((request.get_json(silent=True) or {}).get("id","") or "")
    if oid:
        with data_lock:
            if any((a.get("ack") or a.get("id"))==oid and a.get("cater_alert") for a in (ORDERS_LIVE.get("alerts") or [])):
                cs=list(db.get("cater_seen") or [])          # catering has its own Got it list (see _cater_fire_at)
                if oid not in cs: cs.append(oid); db["cater_seen"]=cs[-300:]; save_data(db)
            else:
                seen=list(db.get("order_alert_seen") or [])
                if oid not in seen: seen.append(oid); db["order_alert_seen"]=seen[-200:]; save_data(db)
    return jsonify({"ok":True})
_TICKET_W=576          # 80 mm paper, 203 dpi
_TK_FONTS={"b":("C:/Windows/Fonts/arialbd.ttf","/System/Library/Fonts/Supplemental/Arial Bold.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
           "r":("C:/Windows/Fonts/arial.ttf","/System/Library/Fonts/Supplemental/Arial.ttf","/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")}
_TK_CACHE={}
def _tk_text(text,size,weight="m",maxw=None,minsize=22):
    """One line of ticket lettering as an image, drawn to match Square's printed ticket (Marcel 13 Dec 2026): r = plain,
    m = a little heavier (item names), b = bold (customer name). Letters sit close together like Square's. Always ONE
    line: lettering gets smaller, never wraps. Returns (image, offset of the capital-letter top)."""
    from PIL import Image,ImageDraw,ImageFont
    S=4; face="b" if weight=="b" else "r"; stroke=2 if weight=="m" else 0
    while True:
        key=(face,size)
        if key not in _TK_CACHE:
            f=None
            for p in _TK_FONTS[face]:
                try: f=ImageFont.truetype(p,size*S); break
                except Exception: pass
            _TK_CACHE[key]=f or ImageFont.load_default()
        f=_TK_CACHE[key]; track=-0.035*size*S
        xs=[]; x=0.0
        for i,c in enumerate(text):
            xs.append(x); x+=(f.getlength(text[i:i+2])-f.getlength(text[i+1:i+2]))+track
        w=int((x-track)*0.95/S)+2
        if maxw and w>maxw:
            if size>minsize: size-=1; continue
            if len(text)>4: text=text[:-2].rstrip()+"\u2026" if not text.endswith("\u2026") else text[:-3].rstrip()+"\u2026"; continue
        break
    h=int(size*1.3)
    im=Image.new("L",(int(x-track)+3*S,h*S),0); d=ImageDraw.Draw(im)
    for c,cx in zip(text,xs): d.text((cx+S,0),c,font=f,fill=255,stroke_width=stroke,stroke_fill=255)
    return im.resize((max(1,int(im.width*0.95/S)),h),Image.LANCZOS),size
def _ticket_image(order):
    """Order ticket laid out like Square's own printed ticket, measured off one (Marcel 13 Dec 2026): name, source, thick
    line, pickup between two lines, contact, then each item with its size and options underneath at the same size."""
    from PIL import Image,ImageDraw
    W=_TICKET_W; L=28; R=W-30; items=_ord_join(order.get("items"))
    H=1400+sum(140+56*(len(i.get("mods") or [])) for i in items)
    img=Image.new("L",(W,H),255); d=ImageDraw.Draw(img); y=24
    def clean(s): return " ".join(str(s or "").split())
    def put(text,size,weight="r",x=L,right=False,centre=False,maxw=None,at=None):
        text=clean(text)
        if not text: return 0
        t,_=_tk_text(text,size,weight,maxw or (R-x))
        tx=(R-t.width) if right else (L+(R-L-t.width)//2) if centre else x
        img.paste(0,(int(tx),int(y if at is None else at)+int((size-_)*0.8)),t); return t.width
    def rule(thick=False): d.rectangle((L,y,R,y+(5 if thick else 1)),fill=0)
    def wrap(text,size,weight="r"):                          # notes and addresses may take more than one line
        nonlocal y
        cur=""
        for w in clean(text).split()+[None]:
            t=(cur+" "+w).strip() if w else cur
            if w and _tk_text(t,size,weight)[0].width<=R-L: cur=t; continue
            if cur: put(cur,size,weight); y+=int(size*1.22)
            cur=w or ""
    cater=bool(order.get("cater")); owe=order.get("due_amt") or order.get("total") or 0
    put(order.get("cust") or order.get("name") or "",56,"b"); y+=64
    if order.get("src"): put(order["src"]+("  (%d orders combined)"%len(order["parts"]) if order.get("parts") else ""),29); y+=40
    y+=8; rule(True); y+=24
    cr=_parse_dt(order["created"]) if order.get("created") else None
    if cater or "paid" in order:
        left="CATERING" if cater else clean(order.get("reason")).upper()
        if not left and cr: c=cr.astimezone(); left=str(c.day)+c.strftime(" %b, ")+c.strftime("%I:%M %p").lstrip("0").lower()
        lw=put(left,32,"m",maxw=250)
        pt="PAID" if order.get("paid") else "NOT PAID  $%.2f"%owe
        put(pt,32,"b" if not order.get("paid") else "m",right=True,maxw=R-L-lw-16); y+=52
    du=_parse_dt(order["due"]) if order.get("due") else None
    ft="DELIVERY" if order.get("ftype")=="DELIVERY" else "PICKUP"
    if du:
        dl=du.astimezone(); ft+="  "+dl.strftime("%a ")+str(dl.day)+dl.strftime(" %b")+",  "+dl.strftime("%I:%M %p").lstrip("0").lower()
    rule(); y+=16; put(ft,36,"b",centre=True); y+=56; rule(); y+=18
    if order.get("phone") or order.get("addr") or order.get("note"):
        for k in ("phone","addr"):
            if order.get(k): wrap(order[k],29)
        if order.get("note"): wrap("Note: "+clean(order["note"]),32,"m")
        y+=14; rule(); y+=2
    y+=30
    NX=113                                                   # quantity column, then every name and option starts in line
    for it in items:
        q,_=_tk_text(clean(it.get("q",1))+" \u00d7",34,"m"); img.paste(0,(NX-20-q.width,y),q)
        put(clean(it.get("b") or it.get("n")).upper(),34,"m",x=NX); y+=51
        for m in ([it["v"]] if it.get("v") else [])+list(it.get("mods") or []): put(clean(m).upper(),34,x=NX); y+=51
        if it.get("note"): put(it["note"],34,x=NX); y+=51
        y+=25
    y+=6; rule(); y+=16; put("Total",32); put("$%.2f"%(order.get("total") or 0),32,"m",right=True); y+=56; rule(True); y+=16
    return img.crop((0,0,W,y)).point(lambda p:0 if p<140 else 255)
def _ticket_escpos(img):
    W,H=img.size; px=img.load(); wb=W//8; out=bytearray(b"\x1b\x40")
    for y0 in range(0,H,120):
        y1=min(H,y0+120); rows=bytearray()
        for yy in range(y0,y1):
            row=bytearray(wb)
            for x in range(W):
                if px[x,yy]==0: row[x>>3]|=0x80>>(x&7)
            rows+=row
        h=y1-y0; out+=b"\x1dv0\x00"+bytes([wb&0xff,wb>>8,h&0xff,h>>8])+bytes(rows)
    out+=b"\x1b\x64\x03"+b"\x1d\x56\x41\x05"                 # feed, cut
    return bytes(out)
def _print_order_ticket(order):
    import socket
    data=_ticket_escpos(_ticket_image(order))
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
        s.settimeout(8); s.connect((settings["printer_ip"],PRINTER_PORT)); s.sendall(data)
@app.route("/api/print_order",methods=["POST"])
def api_print_order():
    oid=str((request.get_json(silent=True) or {}).get("id","") or "")
    order=next((b for b in ((ORDERS_LIVE.get("cater") or [])+(ORDERS_LIVE.get("board") or [])+(ORDERS_LIVE.get("alerts") or [])) if b.get("id")==oid),None)
    if not order: return jsonify({"ok":False,"error":"order not found (it may have cleared)"})
    try: _print_order_ticket(order)
    except Exception as e: return jsonify({"ok":False,"error":str(e)})
    return jsonify({"ok":True})

# In-store orders for the "make an in-store order a catering order" list (last 31 days). Kept ready in the
# background (Marcel 3 Dec 2026: the list took ~20 s to open): one full fetch at start + every 6 h, then every
# minute only the orders Square changed since the last sync (new sales, newly paid ones). Opening the list is instant.
_POS_RECENT={"ts":0,"full":0,"sync":None,"by":{},"busy":False,"err":""}
def _pos_row(o):
    src=((o.get("source") or {}).get("name") or "").strip()
    if src.lower() in _SKIP_PICK_SRC: return None
    if (o.get("state") or "").upper() not in ("OPEN","COMPLETED"): return None
    items,n=_ord_items(o)
    if not items: return None
    try: total=round(float((o.get("total_money") or {}).get("amount") or 0)/100.0,2)
    except (TypeError,ValueError): total=0.0
    paid,owe=_ord_paid(o,total)
    rname=phone=""
    for fu in o.get("fulfillments") or []:
        rec=((fu.get("pickup_details") or {}).get("recipient") or (fu.get("delivery_details") or {}).get("recipient") or {})
        rname=rname or rec.get("display_name") or ""; phone=phone or rec.get("phone_number") or ""
    return {"id":o["id"],"label":(o.get("ticket_name") or "").strip() or rname or ("#"+o["id"][-5:]),
            "cust":rname,"phone":phone,"created":o.get("created_at"),"total":total,"paid":paid,"due_amt":owe,
            "items":items,"icount":n,"src":src or "Point of Sale"}
def _pos_sync(full=False):
    cfg=db.get("square_config",{}) or {}
    hdr,loc=_sq_hdr_loc(cfg)
    if not hdr: _POS_RECENT["err"]="Square not connected"; return
    now=datetime.now(timezone.utc)
    full=full or not _POS_RECENT["by"] or not _POS_RECENT["sync"]
    if full: fld,begin,states="created_at",now-timedelta(days=31),["OPEN","COMPLETED"]
    else: fld,begin,states="updated_at",_POS_RECENT["sync"]-timedelta(minutes=10),["OPEN","COMPLETED","CANCELED"]
    raw=[]; cursor=None
    for _pg in range(25):
        q={"location_ids":[loc],"query":{"filter":{"date_time_filter":{fld:{"start_at":begin.strftime("%Y-%m-%dT%H:%M:%SZ")}},"state_filter":{"states":states}},
           "sort":{"sort_field":fld.upper(),"sort_order":"DESC"}},"limit":500}
        if cursor: q["cursor"]=cursor
        req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(q).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        raw+=data.get("orders") or []; cursor=data.get("cursor")
        if not cursor: break
    by={} if full else dict(_POS_RECENT["by"])
    for o in raw:
        r=_pos_row(o)
        if r: by[o["id"]]=r
        else: by.pop(o.get("id"),None)
    cut=(now-timedelta(days=31)).isoformat()
    by={k:v for k,v in by.items() if (_parse_dt(v.get("created")) or now).isoformat()>=cut}
    _POS_RECENT.update({"by":by,"sync":now,"ts":time.time(),"err":""})
    if full: _POS_RECENT["full"]=time.time()
def pos_cache_loop():
    time.sleep(20)
    while True:
        try: _pos_sync(full=(time.time()-_POS_RECENT["full"]>6*3600))
        except Exception as e: _POS_RECENT["err"]=str(e)[:160]; print("pos_cache:",str(e)[:120])
        time.sleep(60)
@app.route("/api/pos_recent")
def api_pos_recent():
    """In-store orders (paid AND unpaid), last 31 days, newest first - served from the background copy."""
    if not _POS_RECENT["by"]:
        try: _pos_sync(full=True)                       # first open right after a restart
        except Exception as e: return jsonify({"ok":False,"error":str(e)[:160],"rows":[]})
    man=db.get("cater_manual") or {}
    online_cater={b["id"] for b in (ORDERS_LIVE.get("cater") or []) if not b.get("manual")}
    rows=sorted((r for r in _POS_RECENT["by"].values() if r["id"] not in online_cater),key=lambda r:r.get("created") or "",reverse=True)
    out=[{"id":r["id"],"label":r["label"],"cust":r["cust"],"phone":r["phone"],"created":r["created"],"total":r["total"],
          "paid":r["paid"],"due_amt":r["due_amt"],"it":", ".join("%s× %s"%(x.get("q",1),x.get("n","")) for x in r["items"]),
          "marked":r["id"] in man} for r in rows]
    return jsonify({"ok":True,"rows":out})
@app.route("/api/cater_mark",methods=["POST"])
def api_cater_mark():
    d=request.get_json(silent=True) or {}
    oid=str(d.get("id") or "").strip()
    name=str(d.get("name") or "").strip()[:60]; phone=str(d.get("phone") or "").strip()[:30]
    date=str(d.get("date") or "").strip(); tm=str(d.get("time") or "").strip()
    if not oid or not name or not phone or not date or not tm:
        return jsonify({"ok":False,"error":"Name, phone, date and time are all needed"})
    try: due=datetime.strptime(date+" "+tm,"%Y-%m-%d %H:%M").astimezone()
    except ValueError: return jsonify({"ok":False,"error":"Date or time not valid"})
    src=(_POS_RECENT.get("by") or {}).get(oid)
    with data_lock:
        man=dict(db.get("cater_manual") or {}); old=man.get(oid) or {}
        m=dict(old)
        if src: m.update({k:src[k] for k in ("items","icount","total","created","src","paid","due_amt")})
        m.update({"name":name,"phone":phone,"due":due.isoformat(),"ftype":"DELIVERY" if str(d.get("ftype")).upper()=="DELIVERY" else "PICKUP",
                  "addr":str(d.get("addr") or "").strip()[:120],"note":str(d.get("note") or "").strip()[:200]})
        if isinstance(d.get("items"),list):                        # typed-in build (orders with no POS ticket): show as item lines like any order
            its=[]
            for x in d["items"][:60]:
                n=str((x or {}).get("n") or "").strip()[:120]
                if not n: continue
                try: q=max(1,min(999,int(float((x or {}).get("q") or 1))))
                except (TypeError,ValueError): q=1
                its.append({"n":n,"q":q})
            m["items"]=its; m["icount"]=sum(i["q"] for i in its)
        if not old or old.get("due")!=m["due"]: m["marked"]=datetime.now(timezone.utc).isoformat()   # new time = alarms count again from now
        man[oid]=m; db["cater_manual"]=man
        if old and old.get("due")!=m["due"]:                       # time changed: let its alarms ring again
            db["cater_seen"]=[x for x in (db.get("cater_seen") or []) if x not in (oid,oid+"|eve")]
            fz=dict(db.get("cater_fired") or {}); fz.pop(oid,None); db["cater_fired"]=fz
        _cater_follow(oid,m["due"])
        save_data(db)
    try: _cater_manual_refresh(db.get("square_config",{}) or {},force=True); _orders_refresh(db.get("square_config",{}) or {})
    except Exception as e: print("cater_mark refresh:",str(e)[:120])
    return jsonify({"ok":True})
# The helpers below change db and must be called with data_lock held; the caller saves.
def _cater_realarm(oid):
    db["cater_seen"]=[x for x in (db.get("cater_seen") or []) if x not in (oid,oid+"|eve")]
    fz=dict(db.get("cater_fired") or {}); fz.pop(oid,None); db["cater_fired"]=fz
def _cater_set_edit(oid,e):
    ed=dict(db.get("cater_edits") or {}); e={k:v for k,v in (e or {}).items() if v not in (None,"")}
    if any(k in e for k in ("due","name","phone","ftype","addr","note")):
        if e.get("due"):
            e["off"]=datetime.now().date().isoformat() if oid in ROT_LIVE["seen"] else ""   # its chickens had already come off today
        ed[oid]=dict(e,at=datetime.now(timezone.utc).isoformat())
    else: ed.pop(oid,None)
    cut=time.time()-120*86400
    db["cater_edits"]={k:v for k,v in ed.items() if not (_parse_dt(v.get("at")) and _parse_dt(v.get("at")).timestamp()<cut)}
def _cater_follow(main,due):
    """Orders combined into this one take its pickup time."""
    if not due: return
    for c,l in (db.get("cater_links") or {}).items():
        if l.get("main")!=main: continue
        man=dict(db.get("cater_manual") or {})
        if c in man: man[c]=dict(man[c],due=due); db["cater_manual"]=man
        else: _cater_set_edit(c,dict((db.get("cater_edits") or {}).get(c) or {},due=due))
def _cater_split(child):
    """Take a combined order back out, with the pickup time it had before."""
    lk=dict(db.get("cater_links") or {}); l=lk.pop(child,None); db["cater_links"]=lk
    if not l: return
    man=dict(db.get("cater_manual") or {})
    if child in man:
        if l.get("due"): man[child]=dict(man[child],due=l["due"]); db["cater_manual"]=man
    else: _cater_set_edit(child,l.get("edit"))
def _cater_find(oid):
    return next((b for b in ((ORDERS_LIVE.get("cater") or [])+(ORDERS_LIVE.get("board") or [])) if b.get("id")==oid),None)
def _cater_redo():
    try: _cater_manual_refresh(db.get("square_config",{}) or {},force=True); _orders_refresh(db.get("square_config",{}) or {})
    except Exception as e: print("cater refresh:",str(e)[:120])
@app.route("/api/cater_edit",methods=["POST"])
def api_cater_edit():
    """Change the time, date, name, phone, pickup/delivery or note of an online order on the dash. {id,reset:true} = back to Square's."""
    d=request.get_json(silent=True) or {}; oid=str(d.get("id") or "").strip(); b=_cater_find(oid)
    if not b or b.get("manual"): return jsonify({"ok":False,"error":"That order is no longer on the list"})
    was=b.get("was") or {"due":b.get("due"),"name":b.get("cust"),"phone":b.get("phone"),"ftype":b.get("ftype")}
    e={}
    if not d.get("reset"):
        date=str(d.get("date") or "").strip(); tm=str(d.get("time") or "").strip()
        if date and tm:
            try: due=datetime.strptime(date+" "+tm,"%Y-%m-%d %H:%M").astimezone()
            except ValueError: return jsonify({"ok":False,"error":"Date or time not valid"})
            w=_parse_dt(was.get("due")) if was.get("due") else None; cur=_parse_dt(b.get("due")) if b.get("due") else None
            mins=lambda t: int(t.timestamp()//60) if t else None
            if mins(due)!=mins(cur) and due<datetime.now().astimezone(): return jsonify({"ok":False,"error":"That time has already passed"})
            if mins(due)!=mins(w): e["due"]=due.isoformat()
        elif date or tm or was.get("due"): return jsonify({"ok":False,"error":"Date and time are both needed"})
        ft="DELIVERY" if str(d.get("ftype")).upper()=="DELIVERY" else "PICKUP"
        for k,v in (("name",str(d.get("name") or "").strip()[:60]),("phone",str(d.get("phone") or "").strip()[:30]),("ftype",ft)):
            if v and v!=(was.get(k) or ""): e[k]=v
        e["addr"]=str(d.get("addr") or "").strip()[:120]; e["note"]=str(d.get("note") or "").strip()[:200]
    with data_lock:
        old=(db.get("cater_edits") or {}).get(oid) or {}
        moved=old.get("due")!=e.get("due")
        _cater_set_edit(oid,e)
        if moved: _cater_realarm(oid)
        elif old.get("at") and oid in (db.get("cater_edits") or {}):               # time not touched: alarms carry on as they were
            db["cater_edits"][oid]["at"]=old["at"]; db["cater_edits"][oid]["off"]=old.get("off") or ""
        _cater_follow(oid,e.get("due") or was.get("due"))
        save_data(db)
    _cater_redo(); return jsonify({"ok":True})
@app.route("/api/cater_link",methods=["POST"])
def api_cater_link():
    """Combine two orders on one card: {main,child}. The child takes the main order's pickup time. {split:child} undoes it."""
    d=request.get_json(silent=True) or {}; sp=str(d.get("split") or "").strip()
    if sp:
        with data_lock: _cater_split(sp); save_data(db)
        _cater_redo(); return jsonify({"ok":True})
    mid=str(d.get("main") or "").strip(); cid=str(d.get("child") or "").strip(); m=_cater_find(mid); c=_cater_find(cid)
    if not m or not c or mid==cid: return jsonify({"ok":False,"error":"One of those orders is no longer on the list"})
    if m.get("done") or c.get("done"): return jsonify({"ok":False,"error":"One of those orders is already completed"})
    with data_lock:
        lk=dict(db.get("cater_links") or {}); man=db.get("cater_manual") or {}
        if mid in lk or cid in lk: return jsonify({"ok":False,"error":"That order is already combined"})
        for k,l in list(lk.items()):
            if l.get("main")==cid: lk[k]=dict(l,main=mid)                         # it brings its own combined orders along
        lk[cid]={"main":mid,"at":time.time(),"due":(man.get(cid) or {}).get("due"),"edit":(db.get("cater_edits") or {}).get(cid)}
        db["cater_links"]={k:v for k,v in lk.items() if time.time()-(v.get("at") or 0)<120*86400}
        _cater_follow(mid,m.get("due")); save_data(db)
    _cater_redo(); return jsonify({"ok":True})
@app.route("/api/cam_diag",methods=["POST"])
def api_cam_diag():
    # probe-popup camera: each screen reports once whether the live video reached it (frames drawn / error)
    d=request.get_json(silent=True) or {}
    print("cam_diag:",request.remote_addr,str(d.get("dev"))[:24],"frames",d.get("frames"),str(d.get("err") or "")[:80])
    return jsonify({"ok":True})
@app.route("/api/cater_done",methods=["POST"])
def api_cater_done():
    """Done / Undo on a catering card (Marcel 6 Dec 2026). Done = greyed-out COMPLETED stamp, no more alarms, drops off the next day."""
    d=request.get_json(silent=True) or {}
    oid=str(d.get("id") or "").strip()
    if not oid: return jsonify({"ok":False,"error":"No order"})
    with data_lock:
        cd=dict(db.get("cater_done") or {})
        for x in [oid]+[c for c,l in (db.get("cater_links") or {}).items() if l.get("main")==oid]:   # a combined order is done as one
            if d.get("done",True): cd[x]=datetime.now(timezone.utc).isoformat()
            else: cd.pop(x,None)
        cut=time.time()-14*86400                                 # forget entries after a fortnight
        for k,v in list(cd.items()):
            t=_parse_dt(v)
            if t and t.timestamp()<cut: cd.pop(k,None)
        db["cater_done"]=cd; save_data(db)
    try: _orders_refresh(db.get("square_config",{}) or {})
    except Exception as e: print("cater_done refresh:",str(e)[:120])
    return jsonify({"ok":True,"done":oid in (db.get("cater_done") or {})})
@app.route("/api/cater_unmark",methods=["POST"])
def api_cater_unmark():
    oid=str((request.get_json(silent=True) or {}).get("id") or "").strip()
    with data_lock:
        man=dict(db.get("cater_manual") or {}); man.pop(oid,None); db["cater_manual"]=man
        for c,l in list((db.get("cater_links") or {}).items()):
            if oid in (c,l.get("main")): _cater_split(c)
        save_data(db)
    try: _cater_manual_refresh(db.get("square_config",{}) or {},force=True); _orders_refresh(db.get("square_config",{}) or {})
    except Exception as e: print("cater_unmark refresh:",str(e)[:120])
    return jsonify({"ok":True})

# Who may appear on a prep/food label. Only KITCHEN staff who are clocked in right now (open Square timecard),
# matched by first name, plus a standing morning slot (Marcel, 18 Oct: Mark 7:00-12:30 every day). Front-of-house
# names and the stale manual shift board are never offered: a label stamped with someone who wasn't there is a
# food-safety record that lies. Settings override: db["label_staff"] = {"kitchen":[...], "fixed":[{name,from,to}]}.
_LABEL_STAFF_DEFAULT={"kitchen":["bianca","leandro","deepak","dhruv","druv","lia"],
                      "fixed":[{"name":"Mark","from":"07:00","to":"12:30"}]}
_TM_NAME_CACHE={}
def _label_staff_cfg():
    cfg=db.get("label_staff") or {}
    return {"kitchen":[str(x).strip().lower() for x in (cfg.get("kitchen") or _LABEL_STAFF_DEFAULT["kitchen"]) if str(x).strip()],
            "fixed":cfg.get("fixed") if isinstance(cfg.get("fixed"),list) else _LABEL_STAFF_DEFAULT["fixed"]}
def _tm_name(tid,hdr):
    # Team-member display name straight from Square, for people clocked in who aren't in the dash staff list.
    if tid in _TM_NAME_CACHE: return _TM_NAME_CACHE[tid]
    nm=""
    try:
        req=urllib.request.Request(SQUARE_BASE+"/v2/team-members/"+urllib.parse.quote(tid),headers=hdr)
        with urllib.request.urlopen(req,timeout=10,context=SSL_CTX) as r: tm=(json.loads(r.read().decode()).get("team_member") or {})
        nm=(" ".join(x for x in [tm.get("given_name") or "",tm.get("family_name") or ""] if x)).strip()
    except Exception: pass
    _TM_NAME_CACHE[tid]=nm
    return nm

@app.route("/api/clocked_on")
def api_clocked_on():
    cfg=_label_staff_cfg(); kitchen=set(cfg["kitchen"])
    names=[]; hdr=_sq_headers(); sq=db.get("square_config",{}) or {}; loc=(sq.get("location_id") or "").strip()
    smap={}
    for s in (db.get("staff") or []):
        if s.get("square_id"): smap[s["square_id"]]=s.get("name") or ""
    ok=False
    if hdr:
        try:
            now=datetime.now().astimezone(); mid=now.replace(hour=0,minute=0,second=0,microsecond=0)
            body={"query":{"filter":{"start":{"start_at":(mid-timedelta(hours=18)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}}},"limit":200}
            if loc: body["query"]["filter"]["location_ids"]=[loc]
            req=urllib.request.Request(SQUARE_BASE+"/v2/labor/timecards/search",data=json.dumps(body).encode(),headers=hdr)
            with urllib.request.urlopen(req,timeout=15,context=SSL_CTX) as r: data=json.loads(r.read().decode())
            ok=True
            for tc in data.get("timecards") or []:
                if tc.get("end_at") is None and tc.get("start_at"):          # open shift = clocked in now
                    tid=tc.get("team_member_id") or ""
                    nm=smap.get(tid) or _tm_name(tid,hdr)
                    first=(nm.split() or [""])[0].lower()
                    if nm and first in kitchen and nm not in names: names.append(nm)
        except Exception: pass
    now=datetime.now()
    hm=now.strftime("%H:%M")
    for f in cfg["fixed"]:                                                   # standing slots, e.g. Mark 07:00-12:30
        try:
            nm=str(f.get("name") or "").strip(); fr=str(f.get("from") or "00:00"); to=str(f.get("to") or "23:59")
            days=f.get("days")                                               # optional list of weekday ints (Mon=0)
            if nm and fr<=hm<to and (not days or now.weekday() in days) and nm not in names: names.append(nm)
        except Exception: pass
    return jsonify({"names":names,"source":"square" if ok else "square-unreachable"})

_SQ_POKE=threading.Event(); _SQ_POKE_STAT={"n":0,"last":0,"type":"","again":False,"fetch_ms":None,"err":""}; _SQ_FAST_LOCK=threading.Lock()
def _sq_fast_fetch():
    """Fast path for the Burger cook strip: refresh the raw open-order list right now (two Square searches). One at a time; pokes that land meanwhile cause one more pass."""
    if not _SQ_FAST_LOCK.acquire(blocking=False): _SQ_POKE_STAT["again"]=True; return
    try:
        for _i in range(5):
            _SQ_POKE_STAT["again"]=False; time.sleep(0.3); t=time.time()
            try: _kds_fetch(db.get("square_config",{}) or {}); _SQ_POKE_STAT["fetch_ms"]=int((time.time()-t)*1000); _SQ_POKE_STAT["err"]=""
            except Exception as e: _SQ_POKE_STAT["err"]=str(e)[:80]
            if not _SQ_POKE_STAT["again"]: break
    finally: _SQ_FAST_LOCK.release()
@app.route("/api/sq_poke",methods=["POST"])
def api_sq_poke():
    """Called by the Square webhook relay on this PC (signature already checked there): fetch orders now instead of at the next poll."""
    if request.remote_addr not in ("127.0.0.1","::1"): return jsonify({"ok":False,"err":"local only"}),403
    d=request.get_json(silent=True) or {}
    _SQ_POKE_STAT.update(n=_SQ_POKE_STAT["n"]+1,last=time.time(),type=str(d.get("type") or "")[:60]); _SQ_POKE.set()
    threading.Thread(target=_sq_fast_fetch,daemon=True).start()
    return jsonify({"ok":True})
@app.route("/api/sq_poke_status")
def api_sq_poke_status():
    return jsonify({"pokes":_SQ_POKE_STAT["n"],"last_age_s":(int(time.time()-_SQ_POKE_STAT["last"]) if _SQ_POKE_STAT["last"] else None),"last_type":_SQ_POKE_STAT["type"],"fetch_ms":_SQ_POKE_STAT["fetch_ms"],"err":_SQ_POKE_STAT["err"]})
@app.route("/webhook/square",methods=["POST"])
def square_webhook():
    # Acknowledged so Square stops retrying; busy/quiet state is driven by square_poll_loop.
    return Response('{"ok":true}',mimetype="application/json")

@app.route("/api/square_activity")
def square_activity():
    return jsonify(square_status)

@app.route("/api/test_square",methods=["POST"])
def test_square():
    try:
        n=query_square_recent(db.get("square_config",{}) or {},30)
        return jsonify({"ok":True,"count":n})
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)})

@app.route("/api/cook_log")
def cook_log(): return jsonify(db.get("cook_log",[]))

@app.route("/api/rot_live")
def api_rot_live(): return jsonify(rot_state())

@app.route("/api/fry_live")
def api_fry_live(): return jsonify(fry_state())

@app.route("/api/sales_feed")
def api_sales_feed():
    items=list(reversed(SALES_FEED.get("items",[])))
    return jsonify({"items":items,"bbq_total":round(sum(i["bbq"] for i in items),2),"fried_total":round(sum(i["fried"] for i in items)),"count":len(items)})

@app.route("/api/sales_board")
def api_sales_board():
    st=db.get("sales_stats",{}) or {}; today=st.get("today") or {}; hist=st.get("history",{}) or {}
    items=today.get("items") or {}
    top=sorted(items.items(),key=lambda kv:-(kv[1] or 0))[:8]
    orders=int(today.get("orders",0) or 0); sales=float(today.get("sales",0) or 0)
    try: target=float(db.get("sales_target",0) or 0)
    except Exception: target=0.0
    now=datetime.now().astimezone(); week_start=(now.date()-timedelta(days=now.weekday()))   # Monday
    week_sales=sales; recent=[]
    for date in sorted(hist.keys(),reverse=True):
        day=hist.get(date) or {}; s=float(day.get("sales",0) or 0)
        try: dd=datetime.fromisoformat(str(date)).date()
        except Exception: dd=None
        if dd and dd>=week_start: week_sales+=s                       # this week's days in history (today added above)
        if len(recent)<14: recent.append({"date":date,"sales":round(s,2),"orders":int(day.get("orders",0) or 0)})
    return jsonify({"date":today.get("date"),"sales":round(sales,2),"week_sales":round(week_sales,2),"orders":orders,
        "avg":round(sales/orders,2) if orders else 0,"target":target,
        "bbq":round(float(today.get("bbq",0) or 0),1),"fried":round(float(today.get("fried",0) or 0),1),
        "hourly":today.get("hourly") or {},"top":[{"name":n,"qty":q} for n,q in top],"history":recent,
        "sos":_sos_summary(),"cook":_cook_plan(),
        "busy":square_status.get("busy"),"last30":square_status.get("sales_last_30min"),
        "configured":bool(square_status.get("configured"))})

@app.route("/api/delivery_gross")
def api_delivery_gross():
    # Uber/DoorDash GROSS sales from Square orders for a date window (UTC ISO start/end) — for the Weekly Books
    # 30% payout estimate. Split by order source.name (same field the live counting uses for delivery).
    cfg=db.get("square_config",{}) or {}; token=(cfg.get("access_token") or "").strip(); loc=(cfg.get("location_id") or "").strip()
    if not token or not loc: return jsonify({"ok":False,"error":"Square not configured"})
    start=request.args.get("start"); end=request.args.get("end")
    if not start or not end: return jsonify({"ok":False,"error":"start & end (ISO UTC) required"})
    out={"uber":0.0,"doordash":0.0,"uber_orders":0,"doordash_orders":0}; cursor=None
    try:
        for _ in range(20):
            q={"location_ids":[loc],"query":{"filter":{"date_time_filter":{"created_at":{"start_at":start,"end_at":end}},
               "state_filter":{"states":["OPEN","COMPLETED"]}}},"limit":500}
            if cursor: q["cursor"]=cursor
            req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(q).encode(),
                headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
            for o in data.get("orders") or []:
                src=((o.get("source") or {}).get("name") or "").lower()
                tot=float((o.get("total_money") or {}).get("amount") or 0)/100.0
                if "uber" in src: out["uber"]+=tot; out["uber_orders"]+=1
                elif "door" in src: out["doordash"]+=tot; out["doordash_orders"]+=1
            cursor=data.get("cursor")
            if not cursor: break
        out["uber"]=round(out["uber"],2); out["doordash"]=round(out["doordash"],2)
        return jsonify({"ok":True,**out})
    except Exception as e:
        try: return jsonify({"ok":False,"error":e.read().decode()[:200]})
        except Exception: return jsonify({"ok":False,"error":str(e)})

# ══════════════════════════════════════════════════════════════════════════════════════════
# STAFF TRAINING (Marcel 19 Dec 2026, phone only). One tick list per station; two ticks per job
# (Shown, then Can do it); staff from the Square team list; a manager/admin PIN to tick, assign or edit.
# Kept out of /api/data (_DATA_SKIP) — the phone fetches it from /api/training when the app opens.
#   training_lists  [{id,name,area,hidden,jobs:[{id,job,detail,section,hidden}]}]   (a hidden list keeps its data, shows nowhere)   seeded from static/training_seed.json
#   training_people {member_id:{name_cache,stations:[list ids],updated_at}}
#   training_ticks  {member_id:{job_id:{shown:{by,at}|None,can:{by,at}|None,note,note_at,note_by}}}
# Job ids are never reused; a rename keeps the id; hidden jobs keep their ticks but don't count.
_TR_ROLES=["admin","manager"]
# Marcel 19 Dec at go-live: "I only want it visible in my phone". Only a phone signed in (phone PIN sign-in,
# X-Who token) as one of these staff records can read or change training; every other screen gets 403.
_TR_ALLOW={"staff_marcel_admin"}
# WHAT EACH ROLE SEES (Marcel 19 Dec): db['role_pages'] = {role: {page: True=hidden / False=shown}}. Admin sees all.
# Only an Admin PIN may change it (managers can open Settings but not this). Screens read it via /api/data.
_RP_DEFAULT_HIDE={"training":("cashier","kitchen"),"settings":("cashier","kitchen"),"books":("cashier","kitchen")}
def _rp_hidden(role,page):
    role=str(role or "")
    if role=="admin": return False
    v=((db.get("role_pages") or {}).get(role) or {}).get(page)
    if v is None: return role in _RP_DEFAULT_HIDE.get(page,())
    return bool(v)
def _who_role(w):
    """Current role of the signed-in phone user (a role changed in Settings applies at once)."""
    if not w: return ""
    for st in (db.get("staff") or []):
        if isinstance(st,dict) and st.get("id") and st.get("id")==w.get("id"): return str(st.get("role") or "")
    return str(w.get("role") or "")
@app.route("/api/role_pages",methods=["POST"])
def api_role_pages():
    d=request.get_json(silent=True) or {}
    who=_pin_owner(d.get("pin"),["admin"])
    if not who: return jsonify({"ok":False,"error":"Needs an Admin PIN"}),403
    rp=d.get("role_pages")
    if not isinstance(rp,dict): return jsonify({"ok":False,"error":"bad data"}),400
    clean={}
    for r in ("cashier","kitchen","manager"):
        m=rp.get(r) or {}
        if isinstance(m,dict): clean[r]={str(k)[:24]:bool(v) for k,v in list(m.items())[:60]}
    with data_lock:
        db["role_pages"]=clean
        save_data(db)
    return jsonify({"ok":True,"role_pages":clean})
def _tr_ok():
    w=_who_now()
    if not w: return False
    return w.get("id") in _TR_ALLOW or not _rp_hidden(_who_role(w),"training")
_tr_team={"at":0,"list":[]}
def _tr_lists():
    tl=db.get("training_lists")
    if isinstance(tl,list) and tl: return tl
    try:
        with open(os.path.join(BASE_DIR,"static","training_seed.json"),encoding="utf-8") as f: seed=json.load(f)
        tl=[{"id":l["id"],"name":l["name"],"area":l.get("area") or "","hidden":bool(l.get("hidden")),
             "jobs":[{"id":j["id"],"job":j.get("job") or "","detail":j.get("detail") or "","section":j.get("section") or "","hidden":False} for j in l.get("jobs") or []]}
            for l in seed.get("lists") or []]
    except Exception as e:
        print("training seed:",e); tl=[]
    if tl: db["training_lists"]=tl
    return tl
def _tr_team_list():
    """Active Square team members [{id,name}], cached 30 min; falls back to the last good copy."""
    now=time.time()
    if _tr_team["list"] and now-_tr_team["at"]<1800: return _tr_team["list"]
    try:
        out=[];cursor=None
        for _ in range(5):
            body={"query":{"filter":{"status":"ACTIVE"}},"limit":200}
            if cursor: body["cursor"]=cursor
            j=_sq_sched("/v2/team-members/search",body)
            for t in j.get("team_members") or []:
                nm=((t.get("given_name") or "")+" "+(t.get("family_name") or "")).strip()
                if t.get("id") and nm: out.append({"id":t["id"],"name":nm})
            cursor=j.get("cursor")
            if not cursor: break
        out.sort(key=lambda x:x["name"].lower())
        if out:
            _tr_team.update(at=now,list=out); db["training_team_cache"]=out
            return out
    except Exception as e: print("training team:",str(e)[:120])
    _tr_team["at"]=now-1500   # retry in 5 min
    return _tr_team["list"] or list(db.get("training_team_cache") or [])
@app.route("/api/training")
def api_training():
    if not _tr_ok(): return jsonify({"ok":False,"error":"Not available"}),403
    with data_lock:
        lists=_tr_lists()
    team=_tr_team_list()
    people=db.get("training_people") or {}
    ids={t["id"] for t in team}
    # someone who has left Square but has training history stays visible (name from the cache)
    extra=[{"id":k,"name":(v or {}).get("name_cache") or "?","left":True} for k,v in people.items() if k not in ids and (v or {}).get("stations")]
    return jsonify({"ok":True,"lists":lists,"team":team+extra,"people":people,"ticks":db.get("training_ticks") or {}})
@app.route("/api/training_save",methods=["POST"])
def api_training_save():
    if not _tr_ok(): return jsonify({"ok":False,"error":"Not available"}),403
    d=request.get_json(silent=True) or {}
    st=_pin_owner(d.get("pin"),_TR_ROLES)
    if not st: return jsonify({"ok":False,"error":"Needs a manager PIN"}),403
    by=str(st.get("name") or "Manager")[:40]; now=int(time.time()*1000)
    act=d.get("action"); mid=str(d.get("member") or "")[:64]
    with data_lock:
        lists=_tr_lists()
        jobs={j["id"]:(l,j) for l in lists for j in l.get("jobs") or []}
        people=db.setdefault("training_people",{}); ticks=db.setdefault("training_ticks",{})
        if act in ("tick","note","assign") and not mid: return jsonify({"ok":False,"error":"No person"}),400
        if act=="tick":
            jid=d.get("job"); kind=d.get("kind")
            if jid not in jobs or kind not in ("shown","can"): return jsonify({"ok":False,"error":"Bad job"}),400
            rec=ticks.setdefault(mid,{}).setdefault(jid,{})
            if d.get("on"):
                if kind=="can" and not rec.get("shown"): rec["shown"]={"by":by,"at":now}   # Can do it implies Shown
                rec[kind]={"by":by,"at":now}
            else:
                rec[kind]=None
                if kind=="shown": rec["can"]=None
        elif act=="note":
            jid=d.get("job")
            if jid not in jobs: return jsonify({"ok":False,"error":"Bad job"}),400
            rec=ticks.setdefault(mid,{}).setdefault(jid,{})
            txt=str(d.get("note") or "").strip()[:500]
            if not txt: return jsonify({"ok":False,"error":"Empty note"}),400
            notes=rec.get("notes")
            if not isinstance(notes,list):   # older single-note records become the first entry
                notes=[{"text":rec["note"],"at":rec.get("note_at") or now,"by":rec.get("note_by") or ""}] if rec.get("note") else []
            notes.append({"text":txt,"at":now,"by":by})   # Marcel 19 Dec: keep and show EVERY note
            rec["notes"]=notes[-50:]; rec["note"]=txt; rec["note_at"]=now; rec["note_by"]=by
        elif act=="assign":
            valid={l["id"] for l in lists if not l.get("hidden")}
            p=people.setdefault(mid,{})
            keep=[s for s in (p.get("stations") or []) if s not in valid]   # a hidden list keeps its assignment (Induction hidden 19 Dec)
            p["stations"]=keep+[s for s in (d.get("stations") or []) if s in valid]
            p["name_cache"]=str(d.get("name") or p.get("name_cache") or "")[:60]; p["updated_at"]=now
        elif act=="job":
            lid=d.get("list"); lst=next((l for l in lists if l["id"]==lid),None)
            if not lst: return jsonify({"ok":False,"error":"Bad list"}),400
            jid=d.get("job_id")
            if jid:
                if jid not in jobs or jobs[jid][0] is not lst: return jsonify({"ok":False,"error":"Bad job"}),400
                j=jobs[jid][1]
                for f in ("job","detail","section"):
                    if f in d: j[f]=str(d.get(f) or "").strip()[:600]
                if "hidden" in d: j["hidden"]=bool(d.get("hidden"))
                if d.get("reset_can"):   # Marcel 19 Dec: a real how-to change -> everyone is retrained on this job
                    reset=[]
                    for m,tk in ticks.items():
                        r=tk.get(jid)
                        if r and r.get("can"): reset.append({"member":m,"can":r["can"]}); r["can"]=None
                    d["reset_from"]=reset
                if d.get("move") in (-1,1):
                    a=lst["jobs"]; i=a.index(j); k=i+d["move"]
                    if 0<=k<len(a): a[i],a[k]=a[k],a[i]
            else:
                name=str(d.get("job") or "").strip()[:200]
                if not name: return jsonify({"ok":False,"error":"Job name needed"}),400
                used=set(jobs)|set(db.get("training_used_ids") or [])
                n=len(lst["jobs"])+1
                while "%s-%02d"%(lid,n) in used: n+=1
                nid="%s-%02d"%(lid,n)
                lst["jobs"].append({"id":nid,"job":name,"detail":str(d.get("detail") or "").strip()[:600],"section":str(d.get("section") or "").strip()[:80],"hidden":False})
                db["training_used_ids"]=sorted(used|{nid})
        else: return jsonify({"ok":False,"error":"Unknown action"}),400
        ent={"ts":now,"by":by,"action":act}   # audit trail (ChatGPT review 19 Dec): every change, never shown on screen
        for f in ("member","job","kind","on","stations","list","job_id","hidden","move","reset_can","reset_from"):
            if f in d: ent[f]=d[f]
        if act=="note": ent["note"]=str(d.get("note") or "")[:500]
        if act=="job": ent.update({f:str(d.get(f))[:600] for f in ("job","detail","section") if f in d})
        log=db.setdefault("training_log",[]); log.append(ent); db["training_log"]=log[-5000:]
        save_data(db)
    return jsonify({"ok":True,"by":by,"at":now,"lists":lists,"people":people,"ticks":ticks})

@app.route("/api/import_square_team",methods=["POST"])
def api_import_square_team():
    # Pull ACTIVE team members + their hourly wage from Square. NOTE: Square does NOT expose POS passcodes via the
    # API (security), so access codes/PINs can't be imported — names + hourly rates only.
    hdr=_sq_headers()
    if not hdr: return jsonify({"ok":False,"error":"Square isn't connected (add the access token in Settings)."})
    cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    members=[]
    try:
        body={"query":{"filter":{"status":"ACTIVE"}},"limit":200}
        if loc: body["query"]["filter"]["location_ids"]=[loc]
        cursor=None
        for _ in range(6):
            if cursor: body["cursor"]=cursor
            req=urllib.request.Request(SQUARE_BASE+"/v2/team-members/search",data=json.dumps(body).encode(),headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
            members+=data.get("team_members") or []
            cursor=data.get("cursor")
            if not cursor: break
    except Exception as e:
        try: return jsonify({"ok":False,"error":"team fetch: "+e.read().decode()[:160]})
        except Exception: return jsonify({"ok":False,"error":"team fetch: "+str(e)})
    wages={}                                                  # team_member_id -> (hourly $, title)
    try:
        cursor=None
        for _ in range(8):
            u=SQUARE_BASE+"/v2/labor/team-member-wages?limit=200"+(("&cursor="+urllib.parse.quote(cursor)) if cursor else "")
            req=urllib.request.Request(u,headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: wd=json.loads(r.read().decode())
            for w in (wd.get("team_member_wages") or []):
                tid=w.get("team_member_id")
                if not tid: continue
                amt=float((w.get("hourly_rate") or {}).get("amount") or 0)/100.0
                if tid not in wages or amt>wages[tid][0]: wages[tid]=(amt,w.get("title") or "")   # keep the top wage as the rep rate
            cursor=wd.get("cursor")
            if not cursor: break
    except Exception: pass
    out=[]
    for m in members:
        nm=((m.get("given_name") or "")+" "+(m.get("family_name") or "")).strip() or (m.get("email_address") or "").split("@")[0]
        tid=m.get("id"); rate,title=wages.get(tid,(0.0,""))
        out.append({"square_id":tid,"name":nm,"email":m.get("email_address") or "",
                    "hourly_rate":round(rate,2),"title":title,"is_owner":bool(m.get("is_owner"))})
    out.sort(key=lambda x:x["name"].lower())
    return jsonify({"ok":True,"members":out,"count":len(out),"note":"Square doesn't share POS passcodes — set each person's dashboard PIN manually."})

def _sq_team_wage_map(hdr):
    wages={}
    try:
        cursor=None
        for _ in range(8):
            u=SQUARE_BASE+"/v2/labor/team-member-wages?limit=200"+(("&cursor="+urllib.parse.quote(cursor)) if cursor else "")
            req=urllib.request.Request(u,headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: wd=json.loads(r.read().decode())
            for w in (wd.get("team_member_wages") or []):
                tid=w.get("team_member_id")
                if tid:
                    amt=float((w.get("hourly_rate") or {}).get("amount") or 0)/100.0
                    if tid not in wages or amt>wages[tid]: wages[tid]=amt
            cursor=wd.get("cursor")
            if not cursor: break
    except Exception: pass
    return wages

@app.route("/api/labour_cost")
def api_labour_cost():
    # Labour cost from Square TIMECARDS (real clocked hours x wage): now / today / this week + labour % of sales.
    # Falls back to the dashboard shift board for the live "$/hr now" burn rate when there are no open clock-ins.
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    now=datetime.now().astimezone(); mid=now.replace(hour=0,minute=0,second=0,microsecond=0)
    week_start=mid-timedelta(days=now.weekday())
    smap={}
    for s in (db.get("staff") or []):
        if s.get("square_id"): smap[s["square_id"]]={"name":s.get("name") or "?","rate":float(s.get("hourly_rate") or 0)}
    today_sales=float(((db.get("sales_stats") or {}).get("today") or {}).get("sales",0) or 0)
    out={"ok":True,"configured":bool(hdr),"now":{"burn":0.0,"heads":0,"source":"none"},
         "today":{"cost":0.0,"hours":0.0},"week":{"cost":0.0,"hours":0.0},"pct_of_sales":None,
         "people":[],"sales_today":round(today_sales,2),"note":""}
    if hdr:
        wages=_sq_team_wage_map(hdr); cards=[]
        try:
            body={"query":{"filter":{"start":{"start_at":week_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}}},"limit":200}
            if loc: body["query"]["filter"]["location_ids"]=[loc]
            cursor=None
            for _ in range(12):
                if cursor: body["cursor"]=cursor
                req=urllib.request.Request(SQUARE_BASE+"/v2/labor/timecards/search",data=json.dumps(body).encode(),headers=hdr)
                with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
                cards+=data.get("timecards") or []
                cursor=data.get("cursor")
                if not cursor: break
        except Exception: out["note"]="Couldn't read Square timecards."
        people={}
        for tc in cards:
            tid=tc.get("team_member_id") or ""; s=_parse_dt(tc.get("start_at"))
            if not s: continue
            e=_parse_dt(tc.get("end_at")); open_=(e is None); end=e or now
            hrs=max(0.0,(end-s).total_seconds()/3600.0)
            for br in (tc.get("breaks") or []):
                bs=_parse_dt(br.get("start_at")); be=_parse_dt(br.get("end_at"))
                if bs and be and br.get("is_paid") is False: hrs-=max(0.0,(be-bs).total_seconds()/3600.0)
            hrs=max(0.0,hrs)
            rate=float((((tc.get("wage") or {}).get("hourly_rate")) or {}).get("amount") or 0)/100.0
            if rate<=0: rate=wages.get(tid) or smap.get(tid,{}).get("rate") or 0
            cost=hrs*rate; today=(s>=mid)
            out["week"]["hours"]+=hrs; out["week"]["cost"]+=cost
            if today: out["today"]["hours"]+=hrs; out["today"]["cost"]+=cost
            if open_: out["now"]["burn"]+=rate; out["now"]["heads"]+=1; out["now"]["source"]="square"
            nm=smap.get(tid,{}).get("name") or ("…"+tid[-4:] if tid else "?")
            p=people.setdefault(nm,{"name":nm,"hours":0.0,"cost":0.0,"open":False})
            if today: p["hours"]+=hrs; p["cost"]+=cost
            if open_: p["open"]=True
        out["people"]=sorted([p for p in people.values() if p["hours"]>0 or p["open"]],key=lambda x:-x["cost"])[:20]
    if out["now"]["heads"]==0:                                  # no open Square clock-ins → estimate live burn from the shift board
        on=(db.get("labour") or {}).get("on") or []
        rmap={(s.get("name") or "").lower():float(s.get("hourly_rate") or 0) for s in (db.get("staff") or [])}
        burn=sum(rmap.get((n or "").lower(),0) for n in on)
        if burn>0: out["now"]={"burn":round(burn,2),"heads":len(on),"source":"board"}
    for k in ("today","week"): out[k]["cost"]=round(out[k]["cost"],2); out[k]["hours"]=round(out[k]["hours"],1)
    out["now"]["burn"]=round(out["now"]["burn"],2)
    out["pct_of_sales"]=round(out["today"]["cost"]/today_sales*100,1) if today_sales>0 else None
    for p in out["people"]: p["cost"]=round(p["cost"],2); p["hours"]=round(p["hours"],1)
    return jsonify(out)

# ===== TIMECARD AUDIT — the Sunday-night tidy-up report ==========================================
# STRICTLY READ-ONLY. It reports what LOOKS wrong on the week's timecards; the owner decides and
# applies. Deliberately never writes to Square: rounding someone's clock-in is a pay cut, and an
# unattended job that only ever trims downward is exactly the pattern that gets employers in
# trouble (built 10 Aug 2026 after a manual pass found 45 early starts AND two Saturdays sitting
# on the weekday pay rate).
_TC_EARLY_CAP_MIN=15      # more than this early isn't a rounding case — it's a "why?" case
_TC_MIN_BREAK_MIN=30

def _tc_daytype(d):
    return "SAT" if d.weekday()==5 else ("SUN" if d.weekday()==6 else "WEEKDAY")

def _tc_title_daytype(t):
    tl=(t or "").lower()
    if "sun" in tl: return "SUN"
    if "sat" in tl: return "SAT"
    if "weekday" in tl or "mon-fri" in tl: return "WEEKDAY"
    return None

def _tc_audit(start_date,end_date):
    """Compare clocked times against the published roster for [start_date,end_date] (inclusive
    dates, Melbourne). Returns the three lists the owner actually acts on."""
    MEL=timezone(timedelta(hours=10))
    def _iso(t): return datetime.fromisoformat(t.replace("Z","+00:00"))
    s_iso=start_date.isoformat()+"T00:00:00+10:00"
    e_iso=(end_date+timedelta(days=1)).isoformat()+"T00:00:00+10:00"
    names={}
    try:
        j=_sq_sched("/v2/team-members/search",{"query":{},"limit":200})
        for t in j.get("team_members") or []:
            names[t.get("id")]=((t.get("given_name") or "")+" "+(t.get("family_name") or "")).strip()
    except Exception as e:
        return {"ok":False,"error":"Couldn't read the team list from Square: "+str(e)[:120]}
    cards=[];cursor=None
    try:
        while True:
            body={"query":{"filter":{"start":{"start_at":s_iso,"end_at":e_iso}}},"limit":200}
            if cursor: body["cursor"]=cursor
            j=_sq_sched("/v2/labor/timecards/search",body)
            cards+=j.get("timecards") or []
            cursor=j.get("cursor")
            if not cursor: break
    except Exception as e:
        return {"ok":False,"error":"Couldn't read timecards from Square: "+str(e)[:120]}
    sched=[];cursor=None
    try:
        while True:
            # scheduled-shifts caps at 50 a page (a bigger limit is a hard 400)
            body={"query":{"filter":{"start":{"start_at":s_iso,"end_at":e_iso}}},"limit":50}
            if cursor: body["cursor"]=cursor
            j=_sq_sched("/v2/labor/scheduled-shifts/search",body)
            sched+=j.get("scheduled_shifts") or []
            cursor=j.get("cursor")
            if not cursor: break
    except Exception as e:
        sched=[]        # no roster → we simply can't judge start times; breaks/rates still work
    rostered={}
    for s in sched:
        det=s.get("published_shift_details") or s.get("draft_shift_details") or {}
        if det.get("is_deleted"): continue
        tm,st=det.get("team_member_id"),det.get("start_at")
        if tm and st: rostered.setdefault(tm,[]).append(_iso(st))
    early=[];breaks=[];rates=[];checks=[]
    for c in cards:
        tm=c.get("team_member_id"); who=names.get(tm,"(unknown)")
        if not c.get("start_at"): continue
        a=_iso(c["start_at"]); aL=a.astimezone(MEL)
        day=aL.strftime("%a %d %b")
        match=None
        for st in rostered.get(tm,[]):
            if abs((st-a).total_seconds())<=4*3600: match=st; break
        if match and a<match:
            mins=int((match-a).total_seconds()//60)
            row={"who":who,"day":day,"clocked":aL.strftime("%H:%M"),
                 "rostered":match.astimezone(MEL).strftime("%H:%M"),"mins":mins}
            (early if mins<=_TC_EARLY_CAP_MIN else checks).append(row)
        for br in c.get("breaks") or []:
            if br.get("start_at") and br.get("end_at"):
                m=(_iso(br["end_at"])-_iso(br["start_at"])).total_seconds()/60
                if m<_TC_MIN_BREAK_MIN:
                    breaks.append({"who":who,"day":day,
                                   "at":_iso(br["start_at"]).astimezone(MEL).strftime("%H:%M"),
                                   "mins":int(round(m))})
        title=((c.get("wage") or {}).get("title") or "")
        want=_tc_daytype(aL.date()); got=_tc_title_daytype(title)
        if got and got!=want:
            rates.append({"who":who,"day":day,"worked":want,"selected":title})
    fmt="%a %d %b"
    return {"ok":True,"from":start_date.strftime(fmt),"to":end_date.strftime(fmt),
            "timecards":len(cards),"rostered_shifts":len(sched),
            "early":early,"breaks":breaks,"rates":rates,"checks":checks,
            "total":len(early)+len(breaks)+len(rates)+len(checks)}

@app.route("/api/timecard_audit")
def api_timecard_audit():
    """GET ?days=7 (default) or ?from=YYYY-MM-DD&to=YYYY-MM-DD. Read-only — reports only."""
    q=request.args
    try:
        if q.get("from") and q.get("to"):
            s=datetime.strptime(q["from"],"%Y-%m-%d").date(); e=datetime.strptime(q["to"],"%Y-%m-%d").date()
        else:
            e=datetime.now().date(); s=e-timedelta(days=max(1,int(q.get("days",7)))-1)
    except Exception:
        return jsonify({"ok":False,"error":"bad dates"})
    out=_tc_audit(s,e)
    if out.get("ok"):
        with data_lock:
            db["timecard_audit"]=dict(out,at=int(time.time()*1000)); save_data(db)
    return jsonify(out)

def timecard_audit_loop():
    """Sunday 23:00 — audit the week just finished and leave the result on the dashboard.
    Reports only; nothing is changed in Square."""
    done=None
    while True:
        try:
            now=datetime.now()
            key=now.strftime("%Y-%W")
            if now.weekday()==6 and now.hour>=23 and done!=key and (db.get("square_config") or {}).get("access_token"):
                e=now.date(); s=e-timedelta(days=6)
                out=_tc_audit(s,e)
                if out.get("ok"):
                    with data_lock:
                        db["timecard_audit"]=dict(out,at=int(time.time()*1000)); save_data(db)
                    print("timecard audit: %d thing(s) to look at for %s-%s"%(out["total"],out["from"],out["to"]))
                done=key
        except Exception as e:
            print("timecard_audit_loop:",str(e)[:120])
        time.sleep(600)

@app.route("/api/timesheets_csv")
def api_timesheets_csv():
    """Payroll-ready timesheet export from Square timecards. ?week=0 = this week (Mon-Sun), -1 = last
    week, etc. One row per shift (employee, date, start, end, unpaid break, hours) + per-person totals —
    made for entering into Xero payroll (Xero AU has no native timesheet file import), or for UpSheets."""
    hdr=_sq_headers(); cfg=db.get("square_config",{}) or {}; loc=(cfg.get("location_id") or "").strip()
    if not hdr: return Response("Square not configured",status=400)
    try: wk=int(request.args.get("week","0") or 0)
    except ValueError: wk=0
    now=datetime.now().astimezone(); mid=now.replace(hour=0,minute=0,second=0,microsecond=0)
    week_start=mid-timedelta(days=now.weekday())+timedelta(weeks=wk)
    week_end=week_start+timedelta(days=7)
    smap={}
    for s in (db.get("staff") or []):
        if s.get("square_id"): smap[s["square_id"]]={"name":s.get("name") or "?","rate":float(s.get("hourly_rate") or 0)}
    cards=[]
    try:
        body={"query":{"filter":{"start":{"start_at":week_start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                          "end_at":week_end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}}},"limit":200}
        if loc: body["query"]["filter"]["location_ids"]=[loc]
        cursor=None
        for _ in range(12):
            if cursor: body["cursor"]=cursor
            req=urllib.request.Request(SQUARE_BASE+"/v2/labor/timecards/search",data=json.dumps(body).encode(),headers=hdr)
            with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: data=json.loads(r.read().decode())
            cards+=data.get("timecards") or []
            cursor=data.get("cursor")
            if not cursor: break
    except Exception as e:
        return Response("Couldn't read Square timecards: %s"%e,status=502)
    wages=_sq_team_wage_map(hdr)
    rows=[];totals={}
    for tc in cards:
        tid=tc.get("team_member_id") or ""; s=_parse_dt(tc.get("start_at"))
        if not s: continue
        s=s.astimezone(); e=_parse_dt(tc.get("end_at")); e=e.astimezone() if e else None
        open_=(e is None); end=e or now
        brk_min=0.0
        for br in (tc.get("breaks") or []):
            bs=_parse_dt(br.get("start_at")); be=_parse_dt(br.get("end_at"))
            if bs and be and br.get("is_paid") is False: brk_min+=max(0.0,(be-bs).total_seconds()/60.0)
        hrs=max(0.0,(end-s).total_seconds()/3600.0-brk_min/60.0)
        rate=float((((tc.get("wage") or {}).get("hourly_rate")) or {}).get("amount") or 0)/100.0
        if rate<=0: rate=wages.get(tid) or smap.get(tid,{}).get("rate") or 0
        nm=smap.get(tid,{}).get("name") or ("Unknown …"+tid[-4:] if tid else "?")
        rows.append([nm,s.strftime("%Y-%m-%d"),s.strftime("%a"),s.strftime("%H:%M"),
                     (e.strftime("%H:%M") if e else "STILL CLOCKED ON"),int(round(brk_min)),round(hrs,2)])
        t=totals.setdefault(nm,{"hours":0.0,"rate":rate,"open":False})
        t["hours"]+=hrs; t["open"]=t["open"] or open_
        if rate>0: t["rate"]=rate
    rows.sort(key=lambda r:(r[0],r[1],r[3]))
    import io,csv as _csv
    buf=io.StringIO(); w=_csv.writer(buf)
    w.writerow(["Timesheets %s to %s"%(week_start.strftime("%d %b %Y"),(week_end-timedelta(days=1)).strftime("%d %b %Y"))])
    w.writerow([])
    w.writerow(["Employee","Date","Day","Start","End","Unpaid break (min)","Hours"])
    for r in rows: w.writerow(r)
    w.writerow([])
    w.writerow(["TOTALS"])
    w.writerow(["Employee","Total hours","Rate (dashboard)","Est. gross","Note"])
    for nm in sorted(totals):
        t=totals[nm]
        w.writerow([nm,round(t["hours"],2),(t["rate"] or ""),
                    (round(t["hours"]*t["rate"],2) if t["rate"] else ""),
                    ("has an OPEN shift — clock them out first" if t["open"] else "")])
    fn="timesheets_%s_to_%s.csv"%(week_start.strftime("%Y-%m-%d"),(week_end-timedelta(days=1)).strftime("%Y-%m-%d"))
    return Response(buf.getvalue(),mimetype="text/csv",
                    headers={"Content-Disposition":"attachment; filename=%s"%fn})

@app.route("/api/fry_put_on",methods=["POST"])
def api_fry_put_on():
    d=request.get_json(silent=True) or {};fry_put_on(int(d.get("batches",1) or 1));return jsonify(fry_state())

@app.route("/api/fry_adjust",methods=["POST"])
def api_fry_adjust():
    d=request.get_json(silent=True) or {}
    if "set" in d: fry_set(d.get("set",0))
    else: fry_adjust(float(d.get("delta",0) or 0))
    return jsonify(fry_state())

def _log_stock(kind,delta,avail_after,note=""):
    # Manual stock movements go in the SAME log as probe pulls, tagged with a kind. Rapid ±¼ taps
    # within 45s merge into one entry so eight quick taps don't spam eight rows.
    e={"ts":int(time.time()*1000),"kind":kind,"delta":round(float(delta),2),"avail_after":round(float(avail_after),2)}
    if note: e["note"]=str(note)[:60]
    try:
        with data_lock:
            log=db.setdefault("pull_log",[])
            if kind=="step" and log and log[-1].get("kind")=="step" and (e["ts"]-log[-1].get("ts",0))<45000:
                log[-1]["delta"]=round(log[-1]["delta"]+e["delta"],2)
                log[-1]["ts"]=e["ts"]; log[-1]["avail_after"]=e["avail_after"]
            else: log.append(e)
            db["pull_log"]=log[-300:]; save_data(db)
    except Exception as ex: print(f"log_stock:{ex}")

@app.route("/api/rot_put_on",methods=["POST"])
def api_rot_put_on():
    d=request.get_json(silent=True) or {}
    rows=int(d.get("rows",1) or 1)
    rot_put_on(rows)
    st=rot_state()
    bpr=_rot_cfg().get("bpr",4) or 4
    _log_stock("row_add" if rows>0 else "row_remove",rows*bpr,st["available"])
    return jsonify(st)

# ── SPIT SENSORS ── 6 inductive proximity sensors (one per spit) report a 6-char pattern, 1=spit present.
# Deterministic: when a spit that was loaded long enough to be a real cook then goes empty, credit a cooked row.
_SPIT_OFF_CONFIRM=4   # a slot must read EMPTY this long before we count it as removed (debounce)
def _spit_min_secs():
    try: return max(0,int((db.get("rotisserie") or {}).get("spit_min_min",20)))*60
    except Exception: return 20*60
_SPIT=db.get("spit_live") if isinstance(db.get("spit_live"),dict) else {}
if not (_SPIT.get("saved_at") and (time.time()-float(_SPIT.get("saved_at",0)))<1800): _SPIT={}
_SPIT.setdefault("loaded_at",[0,0,0,0,0,0]); _SPIT.setdefault("empty_at",[0,0,0,0,0,0])
def _spit_save():
    try:
        with data_lock: db["spit_live"]={"loaded_at":list(_SPIT["loaded_at"]),"empty_at":list(_SPIT["empty_at"]),"saved_at":time.time()}; save_data(db)
    except Exception: pass
def _spit_apply(pat):
    now=time.time(); la=_SPIT["loaded_at"]; ea=_SPIT["empty_at"]
    if len(la)!=6: la=_SPIT["loaded_at"]=[0,0,0,0,0,0]
    if len(ea)!=6: ea=_SPIT["empty_at"]=[0,0,0,0,0,0]
    mn=_spit_min_secs(); credit=0; changed=False
    for i in range(6):
        if pat[i]=="1":                       # spit present in this slot
            ea[i]=0
            if la[i]==0: la[i]=now; changed=True
        elif la[i]>0:                         # was present, now gone → candidate removal
            if ea[i]==0: ea[i]=now; changed=True
            elif now-ea[i]>=_SPIT_OFF_CONFIRM:
                if now-la[i]>=mn: credit+=1    # was up long enough to be a genuine cooked row
                la[i]=0; ea[i]=0; changed=True
    ROTCAM["spit_pat"]=pat                     # last sensor pattern (for display/debug)
    if credit>0: rot_put_on(credit)            # +birds_per_row per cooked row that came off the spit
    if changed or credit>0: _spit_save()
@app.route("/api/spit_state",methods=["POST"])
def api_spit_state():
    d=request.get_json(silent=True) or {}
    pat=str(d.get("pattern","")).strip()
    if not (len(pat)==6 and set(pat)<=set("01")): return jsonify({"ok":False,"error":"pattern must be 6 chars of 0/1"})
    _spit_apply(pat)
    return jsonify({"ok":True,"loaded":pat})

@app.route("/api/rot_adjust",methods=["POST"])
def api_rot_adjust():
    d=request.get_json(silent=True) or {}
    if "set" in d:
        prev=rot_state()["available"]
        rot_set(d.get("set",0))
        st=rot_state()
        _log_stock("set",st["available"]-prev,st["available"],note="set to %s"%d.get("set"))
        return jsonify(st)
    delta=float(d.get("delta",0) or 0)
    rot_adjust(delta)
    st=rot_state()
    if delta: _log_stock("step",delta,st["available"])
    return jsonify(st)

@app.route("/api/rot_ask",methods=["POST"])
def api_rot_ask():
    d=request.get_json(silent=True) or {}
    _rot_ask_answer(str(d.get("id","")),bool(d.get("yes")))
    return jsonify(rot_state())

@app.route("/api/rot_reset",methods=["POST"])
def api_rot_reset(): rot_reset_counts();return jsonify(rot_state())

@app.route("/api/fry_reset",methods=["POST"])
def api_fry_reset(): fry_reset_counts();return jsonify(fry_state())

@app.route("/api/rotisserie_upload",methods=["POST"])
def rotisserie_upload():
    try:
        text=request.get_data(as_text=True)
        rot=db.get("rotisserie") or {}
        mapping={**(rot.get("map") or DEFAULT_ROT_MAP),**ONE_LINE_ROT_MAP}
        profile,weeks,total=build_rotisserie_profile(text,mapping)
        if total<=0: return jsonify({"ok":False,"error":"No matching BBQ chicken sales found in that file."})
        with data_lock:
            rot.update({"profile":profile,"weeks":weeks,"total":total,"updated":datetime.now().strftime("%Y-%m-%d %H:%M")})
            for k,v in {"birds_per_row":4,"rows_max":6,"open_rows":2,"open_hour":10,"close_hour":21,"stop_load_hour":19,"safety":2,"cook_min":65}.items(): rot.setdefault(k,v)
            rot["map"]=mapping;db["rotisserie"]=rot;save_data(db)
        return jsonify({"ok":True,"weeks":weeks,"total":total})
    except Exception as e: return jsonify({"ok":False,"error":str(e)})

@app.route("/api/log_drop",methods=["POST"])
def log_drop():
    d=request.get_json(silent=True) or {};bt=d.get("type");mins=d.get("mins")
    if bt in ("bbq","fried") and isinstance(mins,(int,float)) and mins>0: record_batch(bt,mins)
    return Response('{"ok":true}',mimetype="application/json")



@app.route("/api/send_orders",methods=["POST"])
def send_orders():
    data=request.get_json(silent=True) or {};orders=data.get("orders",{});suppliers=data.get("suppliers",[])
    now=datetime.now().strftime("%A %d %B %Y, %H:%M");days_str=data.get("days","")
    delivery=(data.get("delivery") or "").strip()   # the real delivery date — suppliers differ on lead time
    errors=[];sent=0;sent_names=[];failed_names=[]
    if not isinstance(orders,dict): orders={}
    if not isinstance(suppliers,list): suppliers=[]
    for sup_id,items in orders.items():
      # one supplier's bad data or mail failure must never stop the rest of the batch
      _sn=str(sup_id)
      try:
        sup=next((s for s in suppliers if isinstance(s,dict) and s.get("id")==sup_id),None)
        if not sup: continue
        _sn=(sup.get("name") or "This supplier")
        items=[i for i in (items if isinstance(items,list) else []) if isinstance(i,dict)]
        _dbsup=next((x for x in (db.get("suppliers") or []) if isinstance(x,dict) and x.get("id")==sup.get("id")),{})
        # Text the order too (Marcel 6 Dec: G & W order texted to his mobile). Field order_sms = one or more mobiles.
        sms_to=[n.strip() for n in re.split(r"[,;/ ]+",str(sup.get("order_sms") or _dbsup.get("order_sms") or "")) if n.strip()]
        if not (sup.get("email") or "").strip() and not sms_to:   # email is optional now — no address = nothing to send to
            errors.append(f"{_sn} has no order email or mobile — add one in Setup, or just read/print the order.");failed_names.append(_sn)
            continue
        lines="\n".join(f"  - {i.get('qty','')} {i.get('unit') or ''}  {i.get('name') or ''}"+(f"  (code {i['code']})" if i.get('code') else "") for i in items)
        # No 'Order placed' time or 'please reply' line (Marcel 9 Dec: the date is in the subject, keep it short).
        # The supplier does not care which of OUR runs this covers — they need what, where and when
        # (owner, 13 Aug). Delivery details come from the shop settings so they stay correct.
        shop=(db.get("shop_name") or "Bruno's Chicken Shop").strip()
        addr=(db.get("shop_address") or "471 Main St, Mordialloc VIC 3195").strip()
        phone=(db.get("shop_phone") or "0413 271 104").strip()
        deliver=f"Delivery to:\n{shop}\n{addr}"+(f"\nPh: {phone}" if phone else "")
        # Lead times differ per supplier (United next day, Baiada 2 business days), so name the actual
        # delivery day rather than promising "next day" to everyone (owner, 13 Aug).
        when=f"for delivery on {delivery}" if delivery else "for your next available delivery"
        acct=(sup.get("account") or "").strip()
        nm=(sup.get("name") or "").strip(); nm=nm.title() if nm.isupper() else nm
        late=(f"This order is after your usual cut-off - please deliver {delivery} if you can, and call {phone} if you can't.\n\n" if (data.get("late") and delivery) else "")
        # standing note on every order for this supplier (Marcel 6 Dec: "pack in 5 kg bags"). Field is order_note, NOT note:
        # "note" on the ordering screen's catalog is a staff tip (cut-offs, "they don't do half kilos") and once leaked into an email.
        snote=(sup.get("order_note") or _dbsup.get("order_note") or "").strip()
        snote=(snote+"\n\n") if snote else ""
        body=(f"Hi {nm} team,\n\nPlease process the following order from {shop} {when}"+(f" (account {acct})" if acct else "")+":\n\n"
              f"{lines}\n\n{snote}{late}{deliver}\n\n"
              f"If anything is out of stock or unclear, call {phone}.\n\nThank you,\n{shop}")
        # CCs: the supplier's own extra address (e.g. Chefs Pantry accounts@) + a copy to the owner (Marcel 1 Dec)
        cc=[c for c in (sup.get("cc") or []) if isinstance(c,str)]+[c for c in (data.get("copy_to") or []) if isinstance(c,str)]
        okm=False
        if (sup.get("email") or "").strip():
            try: send_email(sup["email"],f"Order — {shop}"+(f" — delivery {delivery}" if delivery else ""),body,cc=cc); okm=True
            except Exception as e: errors.append(f"{_sn}: {e}")
        if sms_to:                                           # short form for a text: who, when, the lines, the note
            txt=f"{shop} order - {nm} - {when}:\n"+"\n".join((f"{i.get('qty','')} {i.get('unit') or ''} {i.get('name') or ''}".strip()+(f" ({i['code']})" if i.get('code') else "")) for i in items)+("\n"+snote.strip() if snote else "")
            for num in sms_to:
                try: oks,errs_=_clicksend_sms(num,txt)
                except Exception as e: oks,errs_=False,str(e)[:140]
                if oks: okm=True
                else: errors.append(f"{_sn}: text to {num} failed ({errs_ or 'send failed'})")
        if not okm: failed_names.append(_sn); continue
        sent+=1; sent_names.append(_sn)
        try: _order_log_add(sup,items,days_str)   # keep it: the dash had no memory of what was ordered
        except Exception as e: print("order log:",str(e)[:120])
      except Exception as e:
          errors.append(f"{_sn}: {e}"); failed_names.append(_sn)
    return jsonify({"ok":not errors,"error":"; ".join(errors),"sent":sent,"sent_suppliers":sent_names,"failed_suppliers":failed_names})

_ORDER_LOG_KEEP=400
def _order_log_add(sup,items,days_str):
    """Record a sent order so it can be reviewed or reloaded later (owner, 11 Aug: 'let me choose a
    past day and load what was ordered'). Stores the quantities in the units they were sent in."""
    ent={"id":"ord_%d"%int(time.time()*1000),"ts":int(time.time()*1000),
         "date":datetime.now().strftime("%Y-%m-%d"),"at":datetime.now().strftime("%a %d %b %Y, %H:%M"),
         "supplier_id":sup.get("id"),"supplier":sup.get("name"),"run":days_str or "",
         "by":((_who_now() or {}).get("name") or ""),   # who sent it, when a signed-in phone did (18 Dec 2026)
         "items":[{"code":i.get("code",""),"name":i.get("name",""),"qty":i.get("qty"),"unit":i.get("unit","")} for i in items]}
    try:
        with data_lock:
            log=list(db.get("order_log") or []); log.append(ent)
            db["order_log"]=log[-_ORDER_LOG_KEEP:]; save_data(db)
    except Exception as e:
        print("order_log:",e)
    _order_cart_clear(sup.get("id"))

# ---- Shared order cart (Marcel 3 Dec): ONE draft per supplier for every screen, kept on the server. Lines change
# one at a time (no screen overwrites another's whole cart) and the supplier's draft is cleared as soon as its
# order is emailed or marked as placed from ANY screen. db["order_cart"]={sid:{"t":ms started,"u":ms,"items":{key:{qty,uom}}}}
def _order_cart_clear(sid):
    if not sid: return
    try:
        with data_lock:
            c=dict(db.get("order_cart") or {})
            if sid in c: c.pop(sid); db["order_cart"]=c; save_data(db)
    except Exception as e: print("order_cart clear:",e)
@app.route("/api/order_cart",methods=["GET","POST"])
def api_order_cart():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        sid=str(d.get("sid") or "").strip()[:60]
        if not sid: return jsonify({"ok":False,"error":"no supplier"})
        now=int(time.time()*1000)
        with data_lock:
            c=dict(db.get("order_cart") or {}); old=dict(c.get(sid) or {}); its=dict(old.get("items") or {})
            had=any((v or {}).get("qty") for v in its.values())
            if d.get("clear"): its={}
            else:
                k=str(d.get("key") or "")[:300]
                if not k: return jsonify({"ok":False,"error":"no item"})
                try: q=round(float(d.get("qty") or 0),2)
                except Exception: q=0
                q=max(q,0); u=str(d.get("uom") or "")[:20]
                if q: its[k]={"qty":q,"uom":u}
                else: its.pop(k,None)
            if any((v or {}).get("qty") for v in its.values()):
                c[sid]={"items":its,"u":now,"t":(old.get("t") if had and old.get("t") else now)}
            else: c.pop(sid,None)
            db["order_cart"]=c; save_data(db)
    with data_lock: cart=copy.deepcopy(db.get("order_cart") or {})
    return jsonify({"ok":True,"cart":cart})

@app.route("/api/order_mark",methods=["POST"])
def api_order_mark():
    """An order placed outside the dash (supplier website / Fresho / phone) - logged so the order-due
    reminder knows it's done and the order history stays complete (Marcel 1 Dec 2026)."""
    d=request.get_json(silent=True) or {}
    sid=str(d.get("supplier_id") or "").strip()[:60]
    if not sid: return jsonify({"ok":False,"error":"no supplier"})
    items=[i for i in (d.get("items") or []) if isinstance(i,dict)][:300]
    _order_log_add({"id":sid,"name":str(d.get("supplier") or "")[:80]},items,"placed outside the dash")
    return jsonify({"ok":True})

@app.route("/api/order_log")
def api_order_log():
    """Past sent orders, newest first. ?supplier_id= filters to one supplier."""
    sid=(request.args.get("supplier_id") or "").strip()
    log=list(db.get("order_log") or [])
    if sid: log=[o for o in log if o.get("supplier_id")==sid]
    log=log[::-1]
    return jsonify({"ok":True,"count":len(log),"orders":log[:120]})


@app.route("/api/walkin_config",methods=["GET","POST"])
def api_walkin_config():
    if request.method=="POST":
        d=request.get_json(silent=True) or {}
        with data_lock:
            w=dict(db.get("walkin") or {})
            for k in ("customer_cam","staff_cam"):
                if k in d: w[k]=str(d.get(k) or "")
            if "enabled" in d: w["enabled"]=bool(d.get("enabled"))
            if "alarm_on" in d: w["alarm_on"]=bool(d.get("alarm_on"))   # off = quiet corner light only (test mode)
            for k,lo,hi in (("delay_secs",0,300),("interval",2,300),("start_hour",0,23),("end_hour",1,24)):
                if k in d:
                    try: w[k]=max(lo,min(hi,int(d.get(k))))
                    except (TypeError,ValueError): pass
            db["walkin"]=w; save_data(db)
        if not w.get("enabled"): WALKIN.update({"alert":False,"since":0.0})
    w=_walkin_cfg()
    return jsonify({"ok":True,"enabled":bool(w.get("enabled")),"alarm_on":bool(w.get("alarm_on")),
                    "customer_cam":w.get("customer_cam",""),
                    "staff_cam":w.get("staff_cam",""),"delay_secs":w.get("delay_secs",25),
                    "interval":w.get("interval",20),"start_hour":w.get("start_hour",10),
                    "end_hour":w.get("end_hour",21),
                    "has_key":bool((_rotcam_cfg().get("gemini_key") or "").strip()),
                    "state":{k:WALKIN.get(k) for k in ("person","staff","alert","err","checks")}})

@app.route("/api/walkin_ack",methods=["POST"])
def api_walkin_ack():
    WALKIN.update({"alert":False,"since":0.0})   # staff dealt with it; re-arms on the next fresh detection
    return jsonify({"ok":True})

@app.route("/api/walkin_log")
def api_walkin_log():
    log=list(db.get("walkin_log") or [])
    day=datetime.now().strftime("%Y%m%d")
    today=[e for e in log if datetime.fromtimestamp((e.get("ts") or 0)/1000).strftime("%Y%m%d")==day]
    served=[e for e in today if e.get("outcome")=="served" and e.get("waited")]
    avg=round(sum(e["waited"] for e in served)/len(served),1) if served else None
    return jsonify({"ok":True,"count":len(log),"entries":list(reversed(log))[:60],   # newest first
                    "today":{"customers":len(today),"served":len(served),
                             "left":sum(1 for e in today if e.get("outcome")=="left"),
                             "avg_wait_secs":avg}})

@app.route("/api/walkin_log",methods=["DELETE"])
def api_walkin_log_clear():
    with data_lock:
        for e in (db.get("walkin_log") or []):
            for k in ("cust_img","staff_img"):
                try:
                    if e.get(k): os.remove(os.path.join(WALKIN_DIR,e[k]))
                except Exception: pass
        db["walkin_log"]=[]; save_data(db)
    return jsonify({"ok":True})

@app.route("/walkin_img/<name>")
def serve_walkin_img(name):
    if not re.match(r'^[A-Za-z0-9_.-]+$',name or ""): return Response("bad name",status=400)
    p=os.path.join(WALKIN_DIR,name)
    if not os.path.exists(p): return Response("not found",status=404)
    return send_file(p,mimetype="image/jpeg")

@app.route("/api/walkin_test",methods=["POST"])
def api_walkin_test():
    """Run ONE check right now and report what each camera saw — so the owner can prove it works
    (and see the cost) without waiting for a real walk-in."""
    cfg=_walkin_cfg()
    if not (_rotcam_cfg().get("gemini_key") or "").strip():
        return jsonify({"ok":False,"error":"No AI key yet — set the Gemini key in the rotisserie camera settings first."})
    ccam=_cam_by_id(cfg.get("customer_cam") or ""); scam=_cam_by_id(cfg.get("staff_cam") or "")
    if not ccam or not scam: return jsonify({"ok":False,"error":"Pick both cameras first."})
    cj,ce=_snap_from(ccam); sj,se=_snap_from(scam)
    if ce or sj is None: pass
    person=_walkin_ask(cj); staff=_walkin_ask(sj)
    def _w(v): return "yes" if v is True else ("no" if v is False else "couldn't tell")
    return jsonify({"ok":True,"customer_seen":_w(person),"staff_seen":_w(staff),
                    "would_alert":bool(person is True and staff is False),
                    "cam_error":(ce or se or "")})

@app.route("/api/supplier_sms_test",methods=["POST"])
def supplier_sms_test():
    """Fire a one-off test text to the number(s) in a supplier's reminder field — so the owner can
    prove SMS works without waiting for the scheduled slot. Same multi-number split as the reminder."""
    d=request.get_json(silent=True) or {}
    numbers=[n.strip() for n in re.split(r"[,;\n]+",str(d.get("phone","") or "")) if n.strip()]
    if not numbers: return jsonify({"ok":False,"error":"Enter a mobile number first."})
    cs=db.get("clicksend") or {}
    if not (cs.get("user") and cs.get("key")):
        return jsonify({"ok":False,"error":"ClickSend isn't set up yet — add it under Comp/SMS settings."})
    msg="Bruno's test ✅ Order reminders are working. You'll get a text like this at your set time."
    okc=0;errs=[]
    for num in numbers:
        try: ok,err=_clicksend_sms(num,msg)
        except Exception as e: ok,err=False,str(e)[:140]
        if ok: okc+=1
        else: errs.append((num+": "+(err or "failed")))
    return jsonify({"ok":okc>0,"sent":okc,"error":("" if okc else "; ".join(errs) or "send failed")})

# ===== ROSTER SMS (tracker #8) — text staff their published Square shifts ==========================
def _sq_sched(path,body):
    cfg=db.get("square_config") or {}
    token=(cfg.get("access_token") or "").strip()
    if not token: raise Exception("Square not configured")
    req=urllib.request.Request(SQUARE_BASE+path,data=json.dumps(body).encode(),
        headers={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r:
        return json.loads(r.read().decode())

def _roster_fetch(which="next"):
    """Published (not draft) scheduled shifts for 'this' week (today→Sun) or 'next' week (Mon→Sun),
    grouped per team member with name + mobile from Square Team, ready-to-send message text included."""
    today=datetime.now().date()
    monday=today-timedelta(days=today.weekday())
    if which=="next": start,end=monday+timedelta(days=7),monday+timedelta(days=13)
    else: start,end=today,monday+timedelta(days=6)
    body={"query":{"filter":{"start":{"start_at":start.isoformat()+"T00:00:00+10:00",
                                      "end_at":end.isoformat()+"T23:59:59+10:00"}}},"limit":50}   # Square caps this search at 50/page; the cursor loop below pages through the rest
    shifts=[];cursor=None
    while True:
        if cursor: body["cursor"]=cursor
        j=_sq_sched("/v2/labor/scheduled-shifts/search",body)
        shifts+=j.get("scheduled_shifts") or []
        cursor=j.get("cursor")
        if not cursor: break
    tms={}
    j=_sq_sched("/v2/team-members/search",{"query":{"filter":{"status":"ACTIVE"}},"limit":200})
    for t in j.get("team_members") or []:
        tms[t.get("id")]={"first":(t.get("given_name") or "").strip(),
                          "full":((t.get("given_name") or "")+" "+(t.get("family_name") or "")).strip(),
                          "phone":(t.get("phone_number") or "").strip()}
    per={}
    for s in shifts:
        det=s.get("published_shift_details") or {}   # drafts are skipped — staff can't see them yet
        tmid=det.get("team_member_id")
        if not tmid: continue
        per.setdefault(tmid,[]).append((det.get("start_at") or "",det.get("end_at") or ""))
    DOW=["Mon","Tue","Wed","Thu","Fri","Sat","Sun"]
    out=[]
    for tmid,ss in per.items():
        ss.sort()
        tm=tms.get(tmid) or {"first":"","full":"(unknown)","phone":""}
        lines=[]
        for st_,en in ss:
            try:
                sdt=datetime.fromisoformat(st_);edt=datetime.fromisoformat(en)
                lines.append("%s %d/%d: %s-%s"%(DOW[sdt.weekday()],sdt.day,sdt.month,
                                                sdt.strftime("%I:%M%p").lstrip("0").lower(),
                                                edt.strftime("%I:%M%p").lstrip("0").lower()))
            except Exception:
                lines.append(st_[:16]+" - "+en[11:16])
        msg=("Hi "+(tm["first"] or "there")+", your Bruno's shifts"
             +(" next week" if which=="next" else " this week")+":\n"+"\n".join(lines))
        out.append({"tmid":tmid,"name":tm["full"] or tmid,"phone":tm["phone"],"shifts":len(ss),
                    "msg":msg,"hash":hashlib.sha1("|".join(a+b for a,b in ss).encode()).hexdigest()[:12]})
    out.sort(key=lambda x:(x["name"] or "").lower())
    return {"week":which,"start":start.isoformat(),"end":end.isoformat(),"staff":out}

@app.route("/api/roster_preview")
def api_roster_preview():
    try:
        data=_roster_fetch(request.args.get("week") or "next")
        sent=db.get("roster_sms_sent") or {}
        for st_ in data["staff"]:
            rec=sent.get(st_["tmid"]) or {}
            st_["sent_at"]=rec.get("at") if rec.get("hash")==st_["hash"] else None   # already texted THESE exact shifts
        return jsonify(data)
    except Exception as e:
        return jsonify({"error":str(e)[:220]}),500

@app.route("/api/roster_send",methods=["POST"])
def api_roster_send():
    p=request.get_json(silent=True) or {}
    which=p.get("week") or "next"
    only=set(p.get("tmids") or [])
    test_to=(p.get("test_to") or "").strip()   # set → every selected message goes to THIS number instead of staff
    try: data=_roster_fetch(which)
    except Exception as e: return jsonify({"ok":False,"error":str(e)[:220]}),500
    sent=db.setdefault("roster_sms_sent",{})
    results=[]
    for st_ in data["staff"]:
        if only and st_["tmid"] not in only: continue
        to=test_to or st_["phone"]
        if not to:
            results.append({"tmid":st_["tmid"],"name":st_["name"],"ok":False,"err":"no phone in Square"});continue
        try: ok,err=_clicksend_sms(to,st_["msg"])
        except Exception as e: ok,err=False,str(e)[:140]
        if ok and not test_to:
            sent[st_["tmid"]]={"hash":st_["hash"],"at":datetime.now().isoformat(timespec="seconds"),"week":data["start"]}
        results.append({"tmid":st_["tmid"],"name":st_["name"],"ok":ok,"err":err})
    save_data(db)
    return jsonify({"ok":all(r["ok"] for r in results) if results else False,
                    "sent":sum(1 for r in results if r["ok"]),"results":results,"test":bool(test_to)})

def _reminder_acks_today():
    day=time.strftime("%Y-%m-%d")
    return [k for k,v in (db.get("reminder_ack") or {}).items() if v==day]

def _popup_acks():
    """id -> seconds since it was dismissed (last 36 h). Ages, not times, so a wrong tablet clock doesn't matter."""
    now=time.time()
    return {k:int(max(0,now-t)) for k,t in list((db.get("popup_ack") or {}).items()) if now-t<129600}

@app.route("/api/popup_ack",methods=["POST"])
def api_popup_ack():
    """A popup was dismissed on some screen: remember it so a newly opened device doesn't replay it."""
    ids=(request.get_json(silent=True) or {}).get("ids")
    ids=[str(i)[:120] for i in ids if i][:40] if isinstance(ids,list) else []
    if not ids: return jsonify({"ok":False,"error":"no ids"})
    now=time.time()
    with data_lock:
        acks={k:t for k,t in (db.get("popup_ack") or {}).items() if now-t<129600}
        acks.update({i:now for i in ids}); db["popup_ack"]=acks; save_data(db)
    return jsonify({"ok":True})

@app.route("/api/reminder_ack",methods=["POST"])
def api_reminder_ack():
    """A reminder was actioned ('ordered', 'put away') — record it so EVERY screen stops showing it,
    and it can't come back after a page reload. Self-prunes to today."""
    k=str((request.get_json(silent=True) or {}).get("key") or "")[:120]
    if not k: return jsonify({"ok":False,"error":"no key"})
    day=time.strftime("%Y-%m-%d")
    with data_lock:
        acks={kk:vv for kk,vv in (db.get("reminder_ack") or {}).items() if vv==day}
        acks[k]=day; db["reminder_ack"]=acks; save_data(db)
    return jsonify({"ok":True,"acks":_reminder_acks_today()})

@app.route("/api/test_email",methods=["POST"])
def test_email_route():
    data=request.get_json(silent=True) or {}
    try:
        send_email(data.get("to") or db.get("email_config",{}).get("smtp_user",""),"Kitchen Dashboard — Test Email","Your Kitchen Operations Dashboard email is working correctly.")
        return jsonify({"ok":True})
    except Exception as e: return jsonify({"ok":False,"error":str(e)})

# ===== SONOS music control (local LAN, via the SoCo library) =======================
_SONOS={"dev":None}
def _sonos_coordinator():
    try:
        import soco
    except Exception:
        return None,"Sonos library not installed (run: pip install soco, then restart)"
    d=_SONOS.get("dev")
    if d is not None:
        try: _=d.player_name            # touch it — if it errors, re-discover
        except Exception: d=None
    if d is None:
        ip=(db.get("sonos_ip") or "").strip()
        if ip:
            try: cand=soco.SoCo(ip); _=cand.player_name; d=cand
            except Exception: d=None
        if d is None:
            try: d=soco.discovery.any_soco()
            except Exception: d=None
        if d is not None:
            _SONOS["dev"]=d
            try:
                with data_lock: db["sonos_ip"]=d.ip_address; save_data(db)
            except Exception: pass
    if d is None: return None,"No Sonos found on the network"
    try: return d.group.coordinator, None      # control the whole group together
    except Exception: return d, None
@app.route("/api/sonos/status")
def api_sonos_status():
    c,err=_sonos_coordinator()
    if err: return jsonify({"ok":False,"error":err})
    out={"ok":True}
    try:
        ti=c.get_current_track_info() or {}
        out["title"]=ti.get("title") or ""; out["artist"]=ti.get("artist") or ""
        out["album_art"]=ti.get("album_art") or ""
    except Exception: pass
    try: out["state"]=(c.get_current_transport_info() or {}).get("current_transport_state","")
    except Exception: out["state"]=""
    try: out["volume"]=c.group.volume
    except Exception:
        try: out["volume"]=c.volume
        except Exception: out["volume"]=None
    try:
        _fc=_SONOS.get("favs"); _now=time.time()
        if not _fc or (_now-_fc[0])>120:                      # refresh at most every 2 min
            _SONOS["favs"]=(_now,[f.title for f in c.music_library.get_sonos_favorites()])
        out["favorites"]=_SONOS["favs"][1]
    except Exception: out["favorites"]=(_SONOS.get("favs") or (0,[]))[1]
    return jsonify(out)
def _sonos_wifi(ip):
    # Best-effort: the speaker's own diagnostics page. Not every model/firmware reports a figure —
    # when it doesn't, the UI shows a dash rather than a made-up number.
    try:
        with urllib.request.urlopen("http://%s:1400/support/review"%ip,timeout=3) as r:
            t=r.read().decode("utf-8","ignore")
        m=re.search(r'(?:WifiStrength|WiFiStrength|SignalStrength|RSSI)\D{0,20}(-?\d{1,3})',t,re.I)
        if m:
            v=int(m.group(1))
            if -100<=v<=0 or 0<v<=100: return v
    except Exception: pass
    return None

@app.route("/api/sonos/speakers")
def api_sonos_speakers():
    try:
        import soco
    except Exception:
        return jsonify({"ok":False,"error":"Sonos library not installed"})
    zones=[]
    d=_SONOS.get("dev")
    try:
        if d is not None: zones=list(d.all_zones)
    except Exception: zones=[]
    if not zones:
        try: zones=list(soco.discover(timeout=4) or [])
        except Exception: zones=[]
    if not zones: return jsonify({"ok":False,"error":"No Sonos speakers found on the network"})
    info_cache=_SONOS.setdefault("info",{})
    out=[]
    for z in zones:
        ip=getattr(z,"ip_address","")
        e={"ip":ip}
        t0=time.time()
        try:
            e["name"]=z.player_name; e["online"]=True
            e["ms"]=int((time.time()-t0)*1000)                # how quickly it answered = link health proxy
        except Exception:
            e["name"]=ip or "speaker"; e["online"]=False; out.append(e); continue
        try: e["volume"]=z.volume
        except Exception: pass
        try: e["muted"]=bool(z.mute)
        except Exception: pass
        ic=info_cache.get(ip)
        if not ic or (time.time()-ic[0])>3600:
            try: info_cache[ip]=(time.time(),(z.get_speaker_info() or {}).get("model_name",""))
            except Exception: info_cache[ip]=(time.time(),"")
        e["model"]=info_cache[ip][1]
        try:
            co=z.group.coordinator
            e["group"]=co.player_name
            e["is_coordinator"]=(getattr(co,"uid",None)==getattr(z,"uid",""))
        except Exception: pass
        e["wifi"]=_sonos_wifi(ip)
        out.append(e)
    out.sort(key=lambda x:(not x.get("online"),str(x.get("name",""))))
    return jsonify({"ok":True,"speakers":out})

@app.route("/api/sonos/cmd",methods=["POST"])
def api_sonos_cmd():
    c,err=_sonos_coordinator()
    if err: return jsonify({"ok":False,"error":err})
    d=request.get_json(silent=True) or {}; a=str(d.get("action",""))
    def setvol(v):
        try: c.group.volume=max(0,min(100,int(v)))
        except Exception: c.volume=max(0,min(100,int(v)))
    def getvol():
        try: return c.group.volume
        except Exception: return c.volume
    try:
        if a=="play": c.play()
        elif a=="pause": c.pause()
        elif a=="next": c.next()
        elif a=="previous": c.previous()
        elif a=="vol_up": setvol(getvol()+5)
        elif a=="vol_down": setvol(getvol()-5)
        elif a=="set_volume": setvol(d.get("volume",30))
        elif a=="play_favorite":
            favs=c.music_library.get_sonos_favorites()
            i=int(d.get("index",0))
            if 0<=i<len(favs):
                fav=favs[i]
                meta=getattr(fav,"resource_meta_data","") or ""
                c.play_uri(uri=fav.reference.get_uri(), meta=meta)
                c.play()
        else: return jsonify({"ok":False,"error":"unknown action"})
        return jsonify({"ok":True})
    except Exception as e:
        return jsonify({"ok":False,"error":str(e)})
# ==================================================================================

# ===== COMBO BOX SLIPS — one slip per combo, auto-printed to the kitchen thermal printer =====
# A combo rings as its COMPONENT items: a chicken line followed by its 1-2 "SIDE ..." lines
# (the SIDE products exist ONLY inside combos, so any SIDE line is part of one). Two identical
# combos merge into quantity-2 lines in Square, so grouping is quantity-aware. Non-combo items
# (drinks, burgers, a la carte) are never printed. Runs ONLY on the production Windows server
# (or with DASH_SLIPS=1) so the Mac dev copy can't double-print. Layout tuned on paper with
# the owner: small chicken logo, big order number/name, items, tiny footer, minimal feed.
SLIP_STATE=os.path.join(BASE_DIR,"slip_state.json")
SLIP_POLL=10
_SLIP_ESC=b"\x1b";_SLIP_GS=b"\x1d"
_slip_logo_cache={}
def _slips_enabled(): return sys.platform=="win32" or os.environ.get("DASH_SLIPS")=="1"
def _slip_norm(s): return " ".join((s or "").upper().split())
def _slip_is_side(name): return _slip_norm(name).startswith("SIDE ")
def _slip_sideclean(name):
    n=_slip_norm(name);return n[5:] if n.startswith("SIDE ") else n
def _slip_label(li):
    n=_slip_norm(li.get("name"));v=(li.get("variation_name") or "").strip()
    return n+(" ("+v+")" if v and v.lower()!="regular" else "")
def _slip_group(order):
    # -> (combos, warnings). combo={"main":line_item|None,"sides":[line_item,...]}
    lines=[]
    for li in order.get("line_items") or []:
        try: q=max(1,int(float(li.get("quantity") or 1)))
        except Exception: q=1
        lines.append({"li":li,"qty":q,"side":_slip_is_side(li.get("name"))})
    combos=[];warn=[];j=0;n=len(lines)
    while j<n:
        p=lines[j]
        if p["side"]:   # side run with no chicken before it
            run=[];k=j
            while k<n and lines[k]["side"]: run+=[lines[k]["li"]]*lines[k]["qty"];k+=1
            combos.append({"main":None,"sides":run});warn.append("side(s) with no chicken before them - CHECK");j=k;continue
        k=j+1;sl=[]
        while k<n and lines[k]["side"]: sl.append(lines[k]);k+=1
        if not sl: j+=1;continue                    # plain item (drink/burger/...) -> not printed
        nch=p["qty"]
        if all(x["qty"]==nch for x in sl):          # N identical combos merged by Square
            for _ in range(nch): combos.append({"main":p["li"],"sides":[x["li"] for x in sl]})
            if len(sl)>2: warn.append("%s: combo shows %d sides (max 2) - CHECK"%(_slip_label(p["li"]),len(sl)))
        else:                                        # mixed qtys -> split side units across the chickens
            su=[]
            for x in sl: su+=[x["li"]]*x["qty"]
            if nch>=1 and len(su)%nch==0 and (len(su)//nch)<=2:
                per=len(su)//nch
                for c in range(nch): combos.append({"main":p["li"],"sides":su[c*per:(c+1)*per]})
            else:
                combos.append({"main":p["li"],"sides":su})
                warn.append("%s: %d chicken(s) with %d side(s) - couldn't split, CHECK"%(_slip_label(p["li"]),nch,len(su)))
        j=k
    return combos,warn
_SLIP_LOGO_B64=("HXYwABYAgAAAAAAAAAAAAAAYAAAAAAAAAAAAAAAAAAAAAAAAAAAAOAAAAAAAAAAAAAAAAAAAAAAAAAAAADwAAAAAAAAAAAAAAAAAAAAAAAAAAAA+AAAAAAAAAAAAAAAAAAAAAAAAAAAAHgAAAAAAAAAAAAAAAAAAAAAAAAAAAA8AAAAAAAAAAAAAAAAAAAAAAAAAAAAHAAAAAAAAAAAAAAAAAAAAAAAAAAAABwAAAAAAAAAAAAAAAAAAAAAAAAAAAAeAAAAAAAAAAAAAAAAAAAAAAAAAAAAHgAAAAAAAAAAAAAAAAAAAAAAAAAAABwAAAAAAAAAAAAAAAAAAAAAAAAAAAA8AAAAAAAAAAAAAAAAAAAAAAAAAAAAPAAAAAAAAAAAAAAAAAAAAAAAAAAAAHwAAAAAEAAAAAAAAAAAAAAAAAAAAAD4AAAAAHgAAAAAAAAAAAAAAAAAAAAA8AAAAAD4AAAAAAAAAAAAAAAAAAAAAfAAAAAA8AAAAAAAAAAAAAAAAAAAAAHwAAAAAfAAAAAAAAAAAAAAAAAAAAAB4AAAAAHgAAAAAAAAAAAAAAAAAAAAA+AAAAAD4AAAAAAAAAAAAAAAAAAAAAPgAAAAA8AAAAAAAAAAAAAAAAAAAAAD4AAAAAPAAAAAAAAAAAAAAAAAAAAAA8AAAAAHgAAAAAAAAAAAAAAAAAAAAAfAAAAAB4AAAAAAAAAAAAAAAAAAAAAHwAAAAAeAAAAAAAAAAAAAAAAAAAAAB8AAAAAHgAAAAAAAAAAAAAAAAAAAAAfAAAAABwAAAAAAAAAAAAAAAAAAAAAHwAAAAAeAAAAAAAAAAAAAAAAAAAAAB8AAAAAHgAAAAAAAAAAAAAAAAAAAAA/AAAAAA4AAAAAAAAAAAAAAAAAAAAAPwAAAAAGAAAAAAAAAAAAAAAAAAAAAB+AAAAABwAAAAAAAAAAAAAAAAAAAAAfgAAAAAOAAAAAAAAAAAACAAAAAAAAH8AAAAABwAAAAAAAAAAABwAAAAAAAB/wAAAAA+AAAAAAAAAAAAeAAAAAAAAP+AAAAAPgAAAAAAAAAAAHwAAAAAAAD/gAAAAD4AAAAAAAAAAAA8AAAAAAAAH8AAAAB+AAAAAAAAAAAAHgAAAAAAAAfAAAAAfgAAAAAAAAAAAB4AAAAAAAAHwAAAAHwAAAAAAAAAAAAOAAAAAAAAB8AAAAB8AAAAAAAAAAAADwAAAAAAAAfAAAAAfAAAAAAAAAAAAAcAAAAAAAAHwAAAAPgAAAAAAAAAAAAHAAAAAAAAB8AAAAD4AAAAAAAAAAAABwAAAAAAAA/AAAAA+AAAAAAAAAAAAAcAAAAAAAAPgAAAAfAAAAAAAAAAAAAHAAAAAAAAD4AAAAHwAAAAAAAAAAAAB4AAAAAAAB8AAAAB4AAAAAAAAAAAAAOAAAAAAAAfAAAAAeAAAHgAAAAAAAAD8AAAAAAAPgAAAAPgAAH8AAAAAAAAAf7gAAAAAAAAAAAHwAAD/AAAAAAAAAD/+AAAAAAAAAAAB4AAD/wAAAAAAAAAf/4AAAAAAAAAAAcAAA5/gAAAAAAAAB//AAAAAAAAAAAAAAAcf4AAAAAAAAAAPwAAAAAAAAAAAAAAeAfAAAAAAAAAAAeAAAAAAAAAAAAAePABwAAAAAAAAAADgAAAAAAAAAAAAf/h/8AAAAAAAAAAAcAAAAAAAAAAAAf/3/+AAAAAAAAAAAHAAAAAf/8AAAAP/z/+AAAAAAAAAAABwAAAA///+AAAPjz/8AAAAAAAAAAAAcAAAB////+AAHgb+AAAAAAAAAAAAAHAAAD/+AAP4AHwG+AAAAAAAAAAAAABwAAD/wAAAPgDwBmAAAAAAAAAAAAAAcAAA/gAAAAeD4AYAAAAAAAAAAAAAAHAAA/gAAAABx8AGAAAAAAAAAAAAAABwAAfgAAAAAH8ABAAAAAAAAAAAAAAAIAAHwAAAAAB8AAwAAAAAAAAAAAAAACAADwAAAAAI8AAYAAAAAAAAAAAAAAAAAB4AAAAA/8AAcAAAAAAAAAAAAAAAAAA8AAAAA/8AAOAAAAAAAAAAAAAAAAAAOAAAAA/gAAHAAAAAAAAAAAAAAAAAAHAAAAA8AAAHgAAAAAAAAAAAAAAAAADgAAAAeAAADwAAAAAAAAAAAAAAAAAA4AAAAOAAAB4AAAAAAAAAAAAAAAAAAcAAAADgAAB8AAAAAAAAAAAAAAAAAAeAAAABwAAA8AAAAAAAAAAAAAAAAAA/gAAAAcAAAfgAAAAAAAAAAAAAAAAB/gAAAAOAAAP/+AAAAAAAAAAAAAAAB/gAAAADgAAHh/4AAAAAAAAAAAAAAA/AAAAAA4AAB4B/wAAAAAAAAAAAAAAfgAAAAAeAAAcAB+AAAAAAAAAAAAAAPgAB4AAHgAAHAAH4AAAAAAAAAAAAADwAD+AAB4AABwAAfAAAAAAAAAAAAAA8AD/gAAeAAAcAAD7//+AAAAAAAAAAOAD/wAADgAAOAAAP///8AAAAAAAAAHAB/8AAA4AAPAAAD////wAAAAAAAADwB/+AAAPAAPgAAAf////AAAAAAAABwB/ngAABwAPgAAAD////4AAAAAAAA4A/jwAAAcACAAAAA8AAAfAAAAAAAAcAfx4AAADgAAAAAAOAAAB4AAAAAAAHAPw8AAAAYAAAAAADwAAAHAAAAAAADgHwOAAAAHAAAAAAA4AAAA4AAAAAAB4D4H/AAAA4AAAAAAOAAAAHAAAAAEP8A8B/+AAAHAAAAAADwAAAAwAAAA///AeAP/wAAA4GAAAAA4AAAAGAAAD///gPAAA8AAAHngAAAAOAAAABgAAB///4DgAADgAAAfwAAAADgAAAAMAAB///+B4AAAYAAADwAAAAA8AAAADgAA///nAcAAAGAAAAAAAAAAfgAAAA4AAf//BwHAAABgAAAAAAAAAP4AAAAGAAf/8AcBgAAAYAAAAAAAAAP3AAAABgAP/8AHAYAAAGAAAAAAAAAP5wAAAAcAH/4ABwHAAADgAAAAAAAAP88AAAAHAH/4AB+B4AAA4AAB///gB/8OAAAABwD/wAD/gOAAAOAf///////+HgAAAAYB/wAD/8BwAAHH////////+DwAAAAOAfwAB/n4YAAB/////////8A8AAAADgP4AA/g/+AAf///gAAABcAAfAAAAA4D8AAPgB/AB///AAAAAAAAA/wAAAAcA+AADwAAAH//wAAAAAAAB//8AAAAPAPAAAwAAAP/4AAAAAD/////+AAAAHgDwAAMAAAB+AAAAD////////AAAADwA8AACAAAAAAAC//////////wAAAD8AHAAAwAAAAA////////////4AAAD+AB4AAPwAAP/////////////wAAAH/AAOAAB////////////////wAAAAP/gADwAAP///////////gAAAAAAAA//wAAeAAB////////8AAAAAAAAAAH//4AAHwAAD/////IAAAAAAAAAAAB///8AAA+AAAAEAAAAAAAAAAAAAAD////4AAAP4AAAAAAAAAAAAAAAAf//////4AAAB/4AAAAAAAAAAAP//////////gAAAAP//AAAAe///////////////8AAAAAB//////////////////////wAAAAAAB////////////////////4AAAAAAAAD/////////////////+AAAAAAAAAAAA///////////92AAAAAAAAAAAAAAAAAH//uQcAAAAAAAAAAAAAAAAAAAA==")
def _slip_logo_bytes():
    # chicken logo pre-rendered to ESC/POS raster (170 dots wide) and embedded, so the server
    # needs neither Chicken.png nor Pillow — the original file-based render silently failed there
    if "img" not in _slip_logo_cache:
        try:
            import base64;_slip_logo_cache["img"]=base64.b64decode(_SLIP_LOGO_B64)
        except Exception as e:
            print(f"slip logo decode failed: {e}");_slip_logo_cache["img"]=b""
    return _slip_logo_cache["img"]
def _slip_number(order):
    tn=(order.get("ticket_name") or "").strip()
    if tn: return tn
    for f in order.get("fulfillments") or []:
        for key in ("pickup_details","delivery_details","shipment_details"):
            rec=((f.get(key) or {}).get("recipient") or {})
            if rec.get("display_name"): return rec["display_name"].strip()
    return "#"+(order.get("id") or "")[-4:].upper()
def _slip_src(order):
    src=((order.get("source") or {}).get("name") or "").strip() or "?"
    return {"Point of Sale":"POS","Square Online":"Online"}.get(src,src)
def _slip_time(order):
    try:
        dt=datetime.fromisoformat((order.get("created_at") or "").replace("Z","+00:00")).astimezone()
        return dt.strftime("%H:%M")
    except Exception: return ""
def _slip_bytes(number,src,tm,box,combo,warns):
    E=_SLIP_ESC;G=_SLIP_GS
    def t(s): return s.encode("ascii","replace")
    o=bytearray();o+=E+b"@"+E+b"\x61\x01"
    o+=_slip_logo_bytes()                                             # small chicken on top
    o+=G+b"\x21\x11"+E+b"\x45\x01"+t(number)+E+b"\x45\x00"+G+b"\x21\x00"+b"\n"   # big number OR name
    o+=E+b"\x61\x00"+t("-"*42)+b"\n"
    main=combo["main"]
    if main is not None:
        o+=G+b"\x21\x01"+E+b"\x45\x01"+t(_slip_label(main))+E+b"\x45\x00"+G+b"\x21\x00"+b"\n"
        for m in (main.get("modifiers") or []):
            if m.get("name"): o+=t("  - "+m["name"].lower())+b"\n"
        if (main.get("note") or "").strip(): o+=t("  ! "+main["note"].strip())+b"\n"
    else:
        o+=E+b"\x45\x01"+b"CHICKEN: (not found - check order)\n"+E+b"\x45\x00"
    for s in combo["sides"]:
        o+=E+b"J\x10"                                                  # small gap between items
        o+=G+b"\x21\x01"+E+b"\x45\x01"+t(_slip_sideclean(s.get("name")))+E+b"\x45\x00"+G+b"\x21\x00"+b"\n"
        for m in (s.get("modifiers") or []):
            if m.get("name"): o+=t("  - "+m["name"].lower())+b"\n"
        if (s.get("note") or "").strip(): o+=t("  ! "+s["note"].strip())+b"\n"
    for w in warns: o+=E+b"\x45\x01"+t("** "+w)+E+b"\x45\x00"+b"\n"
    # tiny footer: box counter + source + time, then minimal feed, cut, reverse-feed (if supported)
    o+=E+b"\x61\x01"+E+b"M\x01"+E+b"\x45\x01"+t(box)+E+b"\x45\x00"+t("  "+src+" "+tm)+E+b"M\x00"+b"\n"
    o+=E+b"J\x14"+G+b"\x56\x41\x00"+E+b"e\x06"
    return bytes(o)
def _slip_print(payload):
    last=None
    for attempt in range(1,4):
        try:
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
                s.settimeout(6);s.connect((settings["printer_ip"],PRINTER_PORT));s.sendall(payload)
            return True
        except Exception as e:
            last=e;print(f"slip print attempt {attempt}/3 failed: {e}");time.sleep(1.5*attempt)
    print(f"SLIP PRINTER UNREACHABLE ({settings['printer_ip']}): {last}")
    return False
def _slip_state_load():
    try:
        with open(SLIP_STATE,encoding="utf-8") as f: s=json.load(f)
        s.setdefault("printed",[]);return s
    except Exception: return {"printed":[]}
def _slip_state_save(st):
    st["printed"]=st["printed"][-5000:]
    pr=st.get("progress")
    if isinstance(pr,dict) and len(pr)>200: st["progress"]=dict(list(pr.items())[-200:])
    tmp=SLIP_STATE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f: json.dump(st,f)
    os.replace(tmp,SLIP_STATE)
def _slip_orders(minutes=15):
    cfg=db.get("square_config",{}) or {}
    token=(cfg.get("access_token") or "").strip();loc=(cfg.get("location_id") or "").strip()
    if not token or not loc: return []
    hdr={"Authorization":"Bearer "+token,"Square-Version":SQUARE_VERSION,"Content-Type":"application/json"}
    begin=(datetime.now(timezone.utc)-timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out=[];cursor=None
    for _ in range(6):
        q={"location_ids":[loc],"query":{"filter":{"date_time_filter":{"created_at":{"start_at":begin}},
            "state_filter":{"states":["OPEN","COMPLETED"]}},"sort":{"sort_field":"CREATED_AT","sort_order":"ASC"}},"limit":500}
        if cursor: q["cursor"]=cursor
        req=urllib.request.Request(SQUARE_BASE+"/v2/orders/search",data=json.dumps(q).encode(),headers=hdr)
        with urllib.request.urlopen(req,timeout=20,context=SSL_CTX) as r: d=json.loads(r.read().decode())
        out+=d.get("orders") or [];cursor=d.get("cursor")
        if not cursor: break
    return out
def _slip_process(order,start_at=1):
    # Returns (sent, last_ok_box, complete). If the printer dies mid-order we remember which box
    # we got to, so the retry resumes from there instead of reprinting BOX 1 — staff were otherwise
    # packing duplicate boxes every time the printer hiccupped.
    combos,warns=_slip_group(order)
    if not combos: return 0,0,True
    num=_slip_number(order);src=_slip_src(order);tm=_slip_time(order);total=len(combos);sent=0
    last_ok=start_at-1
    for i,c in enumerate(combos,1):
        if i<start_at: continue                       # already printed on an earlier attempt
        box=("BOX %d of %d"%(i,total)) if total>1 else "BOX 1 of 1"
        if _slip_print(_slip_bytes(num,src,tm,box,c,warns if i==1 else [])): sent+=1;last_ok=i
        else: return sent,last_ok,False
    return sent,last_ok,True
def slip_loop():
    st=_slip_state_load();printed=set(st["printed"]);first=True
    print(f"combo slip printer ON -> {settings['printer_ip']} (known orders: {len(printed)})")
    while True:
        try:
            paused=(db.get("slips_enabled") is False)   # owner switch: pause printing, keep tracking
            for o in _slip_orders(15):
                oid=o.get("id")
                if not oid or oid in printed: continue
                if first or paused:                    # startup/paused: mark seen, print nothing
                    printed.add(oid);continue
                prog=st.setdefault("progress",{})
                try:
                    n,last_ok,done=_slip_process(o,int(prog.get(oid,0))+1)
                    if n: print(f"slips: order {(_slip_number(o))} -> {n} slip(s)")
                except Exception as e:
                    print(f"slips: order {oid} FAILED: {e}");continue   # retry next pass
                if not done:                                  # printer died part-way
                    prog[oid]=last_ok                         # resume here, don't reprint what came out
                    print(f"slips: order {oid} partial — printed to box {last_ok}, will resume")
                    _slip_state_save(st);continue
                prog.pop(oid,None)
                printed.add(oid)
                st["printed"]=list(printed);_slip_state_save(st)
            if first:
                st["printed"]=list(printed);_slip_state_save(st);first=False
        except Exception as e: print(f"slip_loop: {e}")
        time.sleep(SLIP_POLL)
# ===== CHICKEN SLIPS =====================================================================================
# Staff clear a whole ticket on the Square Chicken KDS, then pack. Square exposes no per-screen "cleared" signal,
# so this reads the Chicken tablet's Screen Stream: a ticket gone for a few seconds, with the "N Open" count
# agreeing it left (not just moved to another page), prints that order's slips once on the cash drawer printer.
# Packs (one box) = one slip with chicken + its sides. Family packs / specials / chicken on its own = chicken only.
CK_STATE_FILE=os.path.join(BASE_DIR,"ck_slip_state.json")
CK_PACK_CHICKEN={"NIVQXPSXYQOKYSVCE7MR6JFJ","W2XQMQQTJSFHF3QSZQHM4NO2","YA7FNXU3WMC6NMTGQ5NRIWZB","U4JS765EGUOXQXXXQPVSKFI7",
                 "65NQWXI7RWOH22VBV6E653DI","72BJ7RN5EO2XTGW7QIU7TIMB","NPTYJEMQLNFZJAVDTH7DVHDA"}
CK_PACK_SIDE={"DDIY6UHAQXNBUWKCSNJGWSJ7","DE3Y27AII4YR5DO6MMER3TBR","VUC4GH6SLYOWE5TBODZ3VM66","5SVD53XYU6R3RQ5PDQH4XZSF","V4IHL5YFJBR6EHPVENPWRCYO",
              "P6X2IG7KZGSWDE6ICYZHCSMH","SDVLOI32NDZIYW76UFLXRJJO","YZYCWTE5GEB4ONZHYWVS7CJ3","WAO3EJVXOVYXTJGSPMYLFIBJ","JGT7B6AVGGXGFBYAVNXPUUZX",
              "U7L33ZUGJZRVZ6SIDSMZGLYZ","5FGD6DCZGLT5FIKA2SI6BH5D","TCYXZJAQEU74BRMXF7DCUWDH"}
CK_MAIN_NAMES={"BBQ CHICKEN","BUTTERFLIED CHICKEN (GF)","GLUTEN FREE BUTTERFLIED CHICKEN","FRIED CHICKEN","WHOLE CHICKEN","WHOLE BUTTERFLIED CHICKEN"}
CK={"open":{},"pending":{},"offpage":{},"count":None,"ready":False,"at":0.0,"err":"","sig":None,"raw":"","log":[]}
_ck_lock=threading.Lock()
def _ck_cfg():
    c=dict(db.get("chicken_slips") or {})
    c.setdefault("enabled",True);c.setdefault("url","http://192.168.0.3:8080");c.setdefault("printer_ip","192.168.0.62")
    c.setdefault("interval",1);c.setdefault("confirm_secs",2);c.setdefault("lookback_min",240)
    return c
def _ck_log(msg):
    print("chicken slips:",msg)
    CK["log"]=([{"t":int(time.time()),"m":str(msg)[:200]}]+CK["log"])[:60]
def _ck_state():
    try:
        with open(CK_STATE_FILE,encoding="utf-8") as f: s=json.load(f)
        return {"printed":list(s.get("printed") or []),"progress":dict(s.get("progress") or {})}
    except Exception: return {"printed":[],"progress":{}}
def _ck_save(s):
    s["printed"]=s["printed"][-3000:];tmp=CK_STATE_FILE+".tmp"
    with open(tmp,"w",encoding="utf-8") as f: json.dump(s,f)
    os.replace(tmp,CK_STATE_FILE)
def _ck_qty(li):
    try: return max(1,int(float(li.get("quantity") or 1)))
    except Exception: return 1
def _ck_chicken_label(li):
    n=_slip_norm(li.get("name"));v=(li.get("variation_name") or "").strip()
    return n+(" "+v.upper() if v and v.lower()!="regular" else "")
def _ck_cents(li):
    try: return int(((li.get("base_price_money") or {}).get("amount")) or 0)*_ck_qty(li)
    except Exception: return 0
def _ck_whole(lines):
    # a pack's pieces always add up to a whole-dollar pack price ($15/$20/$22/$26...), even on the kiosk where
    # Square spreads the price over the pieces (e.g. 6.92 + 6.92 + 6.16 = 20.00)
    t=sum(_ck_cents(x) for x in lines);return t>0 and t%100==0
def _ck_slips(order):
    # -> [{"chicken":line,"sides":[lines],"label":str}], one per box/chicken to pack
    # POS/online/Uber ring a pack as chicken THEN its sides. The KIOSK often rings the sides FIRST (14 Nov Ally:
    # CHIPS, 3 PCS FRIED CHICKEN; Liam: SCALLOPED, SLAW, 1/4 BUTTERFLY, CHIPS, ONION RINGS, 1/4 BUTTERFLY).
    # So each pack chicken takes either the sides waiting before it or the sides right after it - whichever
    # makes a whole-dollar pack price; if that can't tell, kiosk = before, everything else = after (old rule).
    lines=order.get("line_items") or [];out=[];n=len(lines);pend=[];j=0
    kiosk="KIOSK" in ((order.get("source") or {}).get("name") or "").upper()
    def emit(li,sides):
        q=_ck_qty(li);units=[]
        if q>1 and sides and all(_ck_qty(s)%q==0 for s in sides):
            # 2x pack rung as 2x chicken, 2x pumpkin, 2x chips: each box gets 1 pumpkin + 1 chips
            # (Aurora 18 Nov got 2 pumpkin in box 1 and 2 chips in box 2)
            for c in range(q):
                box=[]
                for s in sides: box+=[s]*(_ck_qty(s)//q)
                out.append({"chicken":li,"label":_ck_chicken_label(li),"sides":box})
            return
        for s in sides: units+=[s]*_ck_qty(s)
        per=(len(units)//q) if q and len(units)%q==0 else 0
        for c in range(q):
            out.append({"chicken":li,"label":_ck_chicken_label(li),"sides":units[c*per:(c+1)*per] if per else (units if c==0 else [])})
    while j<n:
        li=lines[j];vid=li.get("catalog_object_id") or ""
        if vid in CK_PACK_SIDE:
            pend.append(li);j+=1;continue
        if vid in CK_PACK_CHICKEN:
            k=j+1;after=[]
            while k<n and (lines[k].get("catalog_object_id") or "") in CK_PACK_SIDE: after.append(lines[k]);k+=1
            before=list(pend)
            if before and after:
                b_ok=_ck_whole(before+[li]);a_ok=_ck_whole([li]+after)
                use_before=(b_ok and not a_ok) or (b_ok==a_ok and kiosk)
            else: use_before=bool(before)
            if use_before:
                pend=[];emit(li,before);j+=1          # the sides after it stay for the next chicken
            else:
                emit(li,after);j=k
            continue
        if _slip_norm(li.get("name")) in CK_MAIN_NAMES:
            for _ in range(_ck_qty(li)): out.append({"chicken":li,"label":_ck_chicken_label(li),"sides":[]})
        j+=1
    if pend:   # sides with no chicken after them: give them to the last pack chicken still without sides
        for s in reversed(out):
            if not s["sides"] and (s["chicken"].get("catalog_object_id") or "") in CK_PACK_CHICKEN:
                s["sides"]=pend;break
        else: _ck_log("order %s: %d pack side(s) with no chicken to go with"%(_slip_number(order),len(pend)))
    return out
def _ck_is_dine_in(order):
    return any((f.get("type") or "").upper() in ("IN_STORE","DINE_IN") for f in (order.get("fulfillments") or []))
def _ck_font(sz,bold=True):
    from PIL import ImageFont
    for p in ((r"C:\Windows\Fonts\arialbd.ttf",r"C:\Windows\Fonts\arial.ttf") if bold else (r"C:\Windows\Fonts\arial.ttf",)):
        try: return ImageFont.truetype(p,sz)
        except Exception: pass
    return ImageFont.load_default()
def _ck_pack_name(slip):
    # Orders API has only the pack's pieces, so rebuild the pack name: "1/4 CHICKEN PACK 2 SIDES"
    if not slip.get("sides") or (slip.get("chicken") or {}).get("catalog_object_id") not in CK_PACK_CHICKEN: return ""
    n=_slip_norm((slip.get("chicken") or {}).get("name"));k=len(slip["sides"])
    # 2 PCS PACK SPECIAL ($12) rings as the SAME 2 PCS chicken + pack CHIPS as FRIED CHICKEN PACK 1 SIDE ($15+);
    # Square leaves no combo marker, so the price tells them apart (13 Nov: slips said FRIED CHICKEN PACK 1 SIDE)
    if k==1 and n.startswith("2 PCS") and "CHIP" in _slip_norm(slip["sides"][0].get("name")):
        try:
            tot=sum(int(((x or {}).get("base_price_money") or {}).get("amount") or 0) for x in (slip.get("chicken"),slip["sides"][0]))
            if 0<tot<1400: return "2 PCS PACK SPECIAL"
        except Exception: pass
    base="1/4 CHICKEN PACK" if n.startswith("1/4") else "1/2 CHICKEN PACK" if n.startswith("1/2") else "FRIED CHICKEN PACK" if "FRIED" in n else ""
    return (base+(" %d SIDE%s"%(k,"" if k==1 else "S"))) if base else ""
# Kitchen names for the slip (Marcel 15 Nov: "PUMPKIN & BEETROOT", not "... SALAD"). Square item kitchen_name,
# refreshed in the background every 30 min; this fallback covers a cold start or Square being down.
CK_KITCHEN_FALLBACK={"DDIY6UHAQXNBUWKCSNJGWSJ7":"POTATO & PUMPKIN","5SVD53XYU6R3RQ5PDQH4XZSF":"ANCIENT GRAIN",
    "V4IHL5YFJBR6EHPVENPWRCYO":"BROCCOLI & GREENS","WAO3EJVXOVYXTJGSPMYLFIBJ":"PUMPKIN & BEETROOT","5FGD6DCZGLT5FIKA2SI6BH5D":"CHICKEN AVOCADO"}
_CK_KN={"map":{},"at":0.0,"busy":False}
def _ck_kitchen_refresh():
    try:
        m={}
        for o in _sq_catalog_list("ITEM"):
            d=o.get("item_data") or {};kn=(d.get("kitchen_name") or "").strip()
            if kn:
                for v in d.get("variations") or []: m[v.get("id")]=kn
        if m: _CK_KN["map"]=m
    except Exception as e: print("ck kitchen names:",str(e)[:120])
    finally: _CK_KN["busy"]=False
def _ck_kitchen_name(li):
    if time.time()-_CK_KN["at"]>1800 and not _CK_KN["busy"]:
        _CK_KN["at"]=time.time();_CK_KN["busy"]=True
        threading.Thread(target=_ck_kitchen_refresh,daemon=True).start()
    vid=li.get("catalog_object_id") or ""
    return (_CK_KN["map"].get(vid) or CK_KITCHEN_FALLBACK.get(vid) or _slip_sideclean(li.get("name"))).upper()
def _ck_chicken_short(li):
    # "3 PCS FRIED CHICKEN" -> "3 PCS FRIED", "1/4 BBQ CHICKEN" -> "1/4 BBQ", "1/4 BUTTERFLIED CHICKEN (GF)" -> "1/4 BUTTERFLY (GF)"
    t=_slip_norm(li.get("name"));v=(li.get("variation_name") or "").strip().upper()
    if v in ("1/4","1/2"): t=v+" "+t                      # BBQ CHICKEN 1/4 -> 1/4 BBQ
    elif v and v!="REGULAR": t+=" "+v
    fried="FRIED" in t
    t=t.replace("BUTTERFLIED","BUTTERFLY").replace("FRIED CHICKEN","").replace("CHICKEN","")
    m=re.search(r"(\d+)\s*PCS?\b",t)
    if m: t=m.group(1)+(" PC" if m.group(1)=="1" else " PCS")+(" FRIED" if fried else "")+" "+(t[:m.start()]+t[m.end():])
    t=" ".join(t.split())
    if t.startswith("WHOLE ") or " WHOLE" in t: t="WHOLE "+" ".join(t.replace("WHOLE","").split())
    return t or _slip_norm(li.get("name"))
def _ck_first_line(slip):
    chk=slip.get("chicken") or {};short=_ck_chicken_short(chk)
    if not slip.get("sides") or chk.get("catalog_object_id") not in CK_PACK_CHICKEN: return short
    if _ck_pack_name(slip)=="2 PCS PACK SPECIAL": return "2 PCS PACK SPECIAL"
    return short+" PACK"
def _ck_mod_lines(li):
    out=[str(m["name"]).strip().upper() for m in (li.get("modifiers") or []) if (m.get("name") or "").strip()]
    if (li.get("note") or "").strip(): out.append("NOTE: "+li["note"].strip().upper())
    return out
def _ck_stamp(order):
    # "Nov 15, 6:00 PM" - same as Square's own prep slips
    try:
        dt=datetime.fromisoformat((order.get("created_at") or "").replace("Z","+00:00")).astimezone()
        return dt.strftime("%b ")+str(dt.day)+", "+str(dt.hour%12 or 12)+dt.strftime(":%M %p")
    except Exception: return ""
CK_SLIP_H=352      # 44 mm of print + the 6 mm feed = every slip ~50 mm (Marcel 15 Nov); only a very long one grows
def _ck_slip_image(number,src,tm,box,slip,dine_in):
    # Marcel 15 Nov (2nd go): look like Square's own prep slips - big bold number, TAKEAWAY small under it,
    # rule, "1x  ITEM" with its sides indented under it ("1x  CHIPS"), options in grey under their item,
    # rule, "1 of 2" left + "Nov 15, 6:00 PM" right. Same length every time.
    from PIL import Image,ImageDraw
    W=576;P=36;F=_ck_font(28,False);FB=_ck_font(44,True);FS=_ck_font(20,False);step=38;GREY=110
    X1=P+14;X2=P+64;X3=P+78;X4=P+128   # qty / name, then the same one level in for sides
    im=Image.new("L",(W,1600),255);d=ImageDraw.Draw(im);y=4
    def put(x,text,fill=0):
        nonlocal y
        cur=""
        for w in str(text).split():
            t=(cur+" "+w).strip()
            if d.textlength(t,font=F)<=W-P-x or not cur: cur=t
            else: d.text((x,y),cur,font=F,fill=fill);y+=step;cur=w
        if cur: d.text((x,y),cur,font=F,fill=fill);y+=step
    name=str(number).upper()
    while len(name)>1 and d.textlength(name,font=FB)>W-2*P: name=name[:-1]
    d.text((P,y),name,font=FB,fill=0);y+=54
    tag="EAT IN" if dine_in else "TAKEAWAY"
    if dine_in:   # eat in still stands out: white on a black box, same place
        tw=d.textlength(tag,font=FS);d.rectangle((P-4,y-3,P+tw+6,y+25),fill=0);d.text((P+1,y),tag,font=FS,fill=255)
    else: d.text((P,y),tag,font=FS,fill=0)
    y+=36;d.line((P,y,W-P,y),fill=0,width=2);y+=14
    chk=slip.get("chicken") or {}
    d.text((X1,y),"1\u00d7",font=F,fill=0);put(X2,_ck_first_line(slip))
    for m in _ck_mod_lines(chk): put(X2,m,GREY)
    sides=[];cnt={}
    for sd in slip.get("sides") or []:
        k=(_ck_kitchen_name(sd),tuple(_ck_mod_lines(sd)))
        if k in cnt: cnt[k]+=1
        else: cnt[k]=1;sides.append(k)
    for k in sides:
        d.text((X3,y),"%d\u00d7"%cnt[k],font=F,fill=0);put(X4,k[0])
        for m in k[1]: put(X4,m,GREY)
    y=max(y+8,CK_SLIP_H-40);d.line((P,y,W-P,y),fill=0,width=2);y+=12
    bx=str(box);bx=bx[4:] if bx.lower().startswith("box ") else bx
    d.text((P,y),bx.lower(),font=FS,fill=0);d.text((W-P-d.textlength(str(tm),font=FS),y),str(tm),font=FS,fill=0);y+=28
    return im.crop((0,0,W,max(y,CK_SLIP_H)))
def _ck_slip_bytes(number,src,tm,box,slip,dine_in):
    E=_SLIP_ESC;G=_SLIP_GS
    # dithered, so the grey options print lighter like Square's
    im=_ck_slip_image(number,src,tm,box,slip,dine_in).convert("L").point(lambda v:255-v).convert("1")
    w,h=im.size;rb=(w+7)//8
    o=bytearray();o+=E+b"@"+G+b"v0\x00"+bytes((rb&255,rb>>8,h&255,h>>8))+im.tobytes()
    o+=E+b"J\x30"+G+b"\x56\x41\x00"
    return bytes(o)
def _ck_send(payload):
    ip=_ck_cfg()["printer_ip"];last=None
    for attempt in range(3):
        try:
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
                s.settimeout(6);s.connect((ip,PRINTER_PORT));s.sendall(payload)
            return True
        except Exception as e:
            last=e;time.sleep(1.5)
    _ck_log("printer failed: %s"%str(last)[:100]);return False
def _ck_print_order(order,force=False,dine_in=False):
    # prints any boxes not yet out; resumes after a printer failure and never repeats unless force=True
    with _ck_lock:
        oid=order.get("id");st=_ck_state()
        if not force and oid in st["printed"]: return 0
        slips=_ck_slips(order)
        if not slips:
            st["printed"].append(oid);_ck_save(st);return 0
        num=_slip_number(order);src=_slip_src(order);tm=_ck_stamp(order);dine=_ck_is_dine_in(order) or bool(dine_in)
        start=0 if force else int(st["progress"].get(oid,0));n=0
        for i,s in enumerate(slips):
            if i<start: continue
            if not _ck_send(_ck_slip_bytes(num,src,tm,"Box %d of %d"%(i+1,len(slips)),s,dine)):
                st["progress"][oid]=i;_ck_save(st);return n
            n+=1
        st["progress"].pop(oid,None)
        if oid not in st["printed"]: st["printed"].append(oid)
        _ck_save(st);_ck_log("order %s: printed %d slip(s)%s"%(num,n," DINE IN" if dine else ""))
        return n
def _ck_step(st,tickets,count,now,confirm):
    # pure tracker: tickets=[{"name":..}], count=the screen's "N Open". Returns the names to print now.
    cur={}
    for t in tickets:
        k=_kds_key(t["name"])
        if k: cur[k]=t["name"]
    if not st["ready"]:
        st.update({"ready":True,"open":{k:n for k,n in cur.items()},"count":count,"pending":{},"offpage":{}});return []
    prev=st["open"];gone=[k for k in prev if k not in cur];new=[k for k in cur if k not in prev]
    pc=st["count"]
    left=(count is not None and pc is not None and count<=pc+len(new)-len(gone))
    for k in gone:
        if left: st["pending"][k]={"since":now,"name":prev[k]}
        else: st["offpage"][k]=prev[k]
    for k in cur:
        st["pending"].pop(k,None);st["offpage"].pop(k,None)
    st["open"]=dict(cur);st["count"]=count
    # every open ticket is visible, so a ticket parked as off-page has really been cleared (10 Nov: 11 missed in the rush)
    allseen=(count is not None and len(cur)>=count)
    if allseen:
        for k,n in list(st["offpage"].items()):
            st["pending"][k]={"since":now,"name":n,"was_off":True};st["offpage"].pop(k,None)
    fire=[]
    for k,p in list(st["pending"].items()):
        if p.get("was_off") and not allseen:
            st["offpage"][k]=p["name"];st["pending"].pop(k,None);continue
        if now-p["since"]>=confirm:
            fire.append(p["name"]);st["pending"].pop(k,None)
    return fire
_CK_PROMPT=("This is a kitchen order-display screen. The FIRST output line must be 'OPEN_COUNT: N' where N is the number in the "
  "selected pill at the top that reads like 'N Open'; if you cannot read it, output 'OPEN_COUNT: ?'. Then ")+_KDS_PROMPT[0].lower()+_KDS_PROMPT[1:]
def _ck_read(jpeg):
    cfg=_rotcam_cfg();key=(cfg.get("gemini_key") or "").strip()
    if not key or not jpeg: return None,None,"no key/frame"
    img=_downscale_jpeg(jpeg,1100);_gem_count_call()
    model=(cfg.get("model") or "gemini-2.5-flash").strip();gencfg={"temperature":0,"maxOutputTokens":400}
    if "2.5" in model or "thinking" in model.lower(): gencfg["thinkingConfig"]={"thinkingBudget":0}
    body={"contents":[{"parts":[{"text":_CK_PROMPT},{"inline_data":{"mime_type":"image/jpeg","data":base64.b64encode(img).decode()}}]}],"generationConfig":gencfg}
    url="https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"%(model,urllib.parse.quote(key))
    try:
        req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=25,context=SSL_CTX) as r: data=json.loads(r.read().decode())
        parts=(((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        txt="".join(p.get("text","") for p in parts if isinstance(p,dict)).strip()
    except Exception as e: return None,None,"error: "+str(e)[:120]
    return _ck_parse(txt)+(txt,)
def _ck_parse(txt):
    if "COMPLETED_VIEW" in txt.upper(): return "COMPLETED_VIEW",None
    m=re.search(r'OPEN_COUNT:\s*(\d+)',txt);count=int(m.group(1)) if m else None
    out=[]
    for line in txt.splitlines():
        line=line.strip().lstrip("-*• ").strip()
        if "|" not in line: continue
        nm=line.partition("|")[0].strip()
        if nm and not _kds_ticket_junk(nm): out.append({"name":nm})
    return out,count
def _ck_find_order(name,lookback):
    key=_kds_key(name);st=_ck_state();hit=None
    for o in _slip_orders(lookback):
        if _kds_key(_slip_number(o))==key and _ck_slips(o) and o.get("id") not in st["printed"]: hit=o
    return hit
# 11 Nov (Marcel): clearing an order on the PASS also takes it off the Chicken screen, and that printed
# slips. Slips are only for tickets cleared ON the Chicken screen, so a ticket that left the Chicken screen
# is held until the Pass reader has looked again; if the Pass cleared that order at about the same moment,
# no slip. (Pass clear first, Chicken clear minutes later = still a Chicken clear, still prints.)
def _ck_pass_cleared(name,since,before=15,after=30):
    b=(KDS_SCREEN.get("bumped") or {}).get(_kds_key(name))
    return bool(b and since-before<=b.get("ts",0)<=since+after)
def _ck_release(cfg,now=None):
    now=now or time.time()
    passchk=bool(cfg.get("pass_check",True))
    for k,h in list((CK.get("hold") or {}).items()):
        if k in (CK.get("open") or {}):                      # came back on the next read: a misread, not a clear
            CK["hold"].pop(k,None);continue
        if CK.get("read_at",0)<h["since"]+0.5: continue      # wait for ONE more Chicken read showing it gone
        if passchk:
            if _ck_pass_cleared(h["name"],h["since"]):
                CK["hold"].pop(k,None);CK.setdefault("passed",{})[k]=now
                _ck_log("ticket %s cleared on the Pass: no slip"%h["name"]);continue
            fresh=KDS_SCREEN.get("at",0)>=h["since"]+4 and not KDS_SCREEN.get("err")
            if not (fresh or now-h["since"]>=20): continue
        CK["hold"].pop(k,None)
        o=_ck_find_order(h["name"],int(cfg.get("lookback_min",480)))
        if o: _ck_print_order(o)
        else: _ck_log("ticket %s cleared: no chicken order to print"%h["name"])
    for k,t in list((CK.get("passed") or {}).items()):
        if now-t>7200: CK["passed"].pop(k,None)
def ck_loop():
    while True:
        cfg=_ck_cfg();iv=max(1,int(cfg.get("interval",2) or 2))
        try:
            if not cfg.get("enabled") or not (_rotcam_cfg().get("gemini_key") or "").strip():
                time.sleep(iv);continue
            jpeg,err=_kds_frame({"url":cfg["url"]})
            if err or not jpeg:
                CK["err"]=err or "no frame";time.sleep(max(iv,5));continue
            # Compare with the LAST FRAME WE ACTUALLY READ, not the previous grab: a read caught mid-clear
            # (ticket still fading) then saw a settled, "unchanged" screen and skipped re-reading for 1-2 min
            # (Marcel 11 Nov: slips 90-120 s late). Also re-read every 15 s while tickets are open.
            sig=_frame_sig(jpeg);prev=CK.get("read_sig");CK["sig"]=sig;moved=True
            if prev is not None and sig is not None and len(prev)==len(sig):
                moved=(sum(abs(a-b) for a,b in zip(prev,sig))/float(len(sig)))>=6.0
            stale=bool(CK["open"]) and time.time()-CK.get("read_at",0)>=15
            if not moved and not stale and CK["ready"] and not CK["pending"] and not CK.get("hold"):
                CK["at"]=time.time();time.sleep(iv);continue
            tickets,count,raw=_ck_read(jpeg);CK["raw"]=raw;CK["at"]=time.time();CK["read_at"]=CK["at"]
            if tickets is not None: CK["read_sig"]=sig
            if tickets=="COMPLETED_VIEW" or tickets is None:
                CK["err"]="" if tickets else str(raw)[:120];time.sleep(iv);continue
            CK["err"]=""
            conf=float(cfg.get("confirm_secs",6))
            for name in _ck_step(CK,tickets,count,time.time(),conf):
                CK.setdefault("hold",{})[_kds_key(name)]={"name":name,"since":time.time()}
            _ck_release(cfg)
        except Exception as e: print("ck_loop:",str(e)[:160])
        try: _ck_release(cfg)
        except Exception as e: print("ck_release:",str(e)[:160])
        time.sleep(iv)
@app.route("/api/ck_status")
def api_ck_status():
    cfg=_ck_cfg();st=_ck_state();rows=[]
    try:
        bumped=KDS_SCREEN.get("bumped") or {}
        for o in _slip_orders(240):
            sl=_ck_slips(o)
            if not sl: continue
            k=_kds_key(_slip_number(o));done=o.get("id") in st["printed"]
            rows.append({"id":o.get("id"),"number":_slip_number(o),"time":_slip_time(o),"src":_slip_src(o),"boxes":len(sl),"printed":done,
                         "dine_in":_ck_is_dine_in(o),"missed":(not done and k in bumped and k not in CK["open"] and k not in (CK.get("passed") or {}))})
    except Exception as e: CK["err"]=str(e)[:120]
    return jsonify({"ok":True,"cfg":cfg,"open":list(CK["open"].values()),"count":CK["count"],"pending":list(CK["pending"].values()),"offpage":list(CK["offpage"].values()),
                    "ready":CK["ready"],"age":int(time.time()-CK["at"]) if CK["at"] else None,"err":CK["err"],"log":CK["log"][:25],"orders":rows[-40:][::-1]})
@app.route("/api/ck_print",methods=["POST"])
def api_ck_print():
    body=request.get_json(silent=True) or {}
    oid=str(body.get("id") or "")
    # Kiosk eat-in orders reach the Orders API as DELIVERY/ASAP with no dining info, so the print catcher
    # reads EAT IN off the printed ticket and sends dine_in=true (13 Nov 2026). The manual Print button sends none.
    _di=body.get("dine_in") is True
    for o in _slip_orders(720):
        if o.get("id")==oid:
            return jsonify({"ok":True,"printed":_ck_print_order(o,force=True,dine_in=_di)})
    return jsonify({"ok":False,"error":"order not found"})
@app.route("/api/ck_test",methods=["POST"])
def api_ck_test():
    side={"name":"CHIPS","modifiers":[{"name":"NO SALT"}]}
    a=_ck_send(_ck_slip_bytes("TEST","POS","--:--","Box 1 of 1",{"label":"1/4 BUTTERFLIED CHICKEN (GF)","chicken":{},"sides":[side]},False))
    b=_ck_send(_ck_slip_bytes("TEST","POS","--:--","Box 1 of 1",{"label":"BBQ CHICKEN WHOLE","chicken":{"modifiers":[{"name":"CUT IN 4"}]},"sides":[]},True))
    return jsonify({"ok":bool(a and b),"printer":_ck_cfg()["printer_ip"]})
@app.route("/api/ck_config",methods=["POST"])
def api_ck_config():
    d=request.get_json(silent=True) or {};cur=dict(_ck_cfg())
    if "enabled" in d: cur["enabled"]=bool(d["enabled"])
    for k in ("url","printer_ip"):
        if d.get(k): cur[k]=str(d[k]).strip()
    if "pass_check" in d: cur["pass_check"]=bool(d["pass_check"])
    if "confirm_secs" in d:
        try: _cs=float(d["confirm_secs"])
        except (TypeError,ValueError): return jsonify({"ok":False,"error":"confirm_secs must be a number"}),400
        if _cs!=_cs: return jsonify({"ok":False,"error":"confirm_secs must be a number"}),400
        cur["confirm_secs"]=max(0.0,min(10.0,_cs))
    with data_lock: db["chicken_slips"]=cur;save_data(db)
    return jsonify({"ok":True,"cfg":cur})
@app.route("/chickenslips")
def chickenslips_page():
    return Response('''<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>Chicken slips</title>
<style>body{font:17px system-ui;margin:16px;background:#111;color:#eee}h1{font-size:22px}.r{display:flex;gap:10px;align-items:center;padding:10px;border-bottom:1px solid #333}.g{flex:1}.m{background:#7a1414}button{font:inherit;padding:8px 14px}small{color:#aaa}</style>
<h1>Chicken slips</h1><div id=s></div><div id=o></div><script>
async function p(id){await fetch('/api/ck_print',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});l()}
async function l(){const d=await (await fetch('/api/ck_status',{cache:'no-store'})).json();
s.innerHTML='<p>'+(d.err?'Chicken screen feed problem: '+d.err:'Watching Chicken screen: '+d.open.length+' tickets')+'</p>';
o.innerHTML=d.orders.map(x=>'<div class="r '+(x.missed?'m':'')+'"><div class=g><b>'+x.number+'</b> '+(x.dine_in?'DINE IN ':'')+'<small>'+x.time+' '+x.src+' - '+x.boxes+' slip(s)'+(x.missed?' - MISSED':x.printed?' - printed':' - waiting')+'</small></div><button onclick="p(\\''+x.id+'\\')">Print</button></div>').join('')}
l();setInterval(l,8000)</script>''',mimetype="text/html")
# ===== SELF-UPDATE — the app pulls its own updates straight from GitHub ============
# The Windows scheduled task kept stalling, and the app folder on the server is not a git
# checkout — so this uses plain HTTPS to GitHub (no git needed): read the branch head, and
# when it moves, download the changed files and swap them in. UI files apply instantly; if
# dashboard_app.py changed, exit so the watchdog batch relaunches us on the new code.
# Windows-only (the Mac dev copy must never be overwritten); DASH_SELFUPDATE=1 forces on.
_SELFUP_REPO="mssyawish-oss/kitchen-deploy"
_SELFUP_BRANCH="main"
_SELFUP_STATE=os.path.join(BASE_DIR,"selfupdate.json")
def _selfup_on(): return (sys.platform=="win32" or os.environ.get("DASH_SELFUPDATE")=="1") and os.environ.get("DASH_NO_SELFUPDATE")!="1"
def _gh(url):
    req=urllib.request.Request(url,headers={"User-Agent":"brunos-dashboard","Accept":"application/vnd.github+json"})
    with urllib.request.urlopen(req,timeout=30,context=SSL_CTX) as r: return json.loads(r.read().decode())
def _gh_raw(sha,path):
    url="https://raw.githubusercontent.com/%s/%s/%s"%(_SELFUP_REPO,sha,urllib.parse.quote(path))
    req=urllib.request.Request(url,headers={"User-Agent":"brunos-dashboard"})
    with urllib.request.urlopen(req,timeout=60,context=SSL_CTX) as r: return r.read()
def _relaunch_self():
    import subprocess
    if os.environ.get("KDASH_WATCHDOG")=="1": os._exit(0)     # watchdog loop relaunches us
    try:
        script=os.path.join(BASE_DIR,"dashboard_app.py")
        if os.name=="nt":
            DETACHED=0x00000008|0x00000200
            subprocess.Popen('ping -n 3 127.0.0.1 >nul & "%s" "%s"'%(sys.executable,script),
                             cwd=BASE_DIR,shell=True,creationflags=DETACHED,close_fds=True)
            time.sleep(0.4); os._exit(0)
        else:
            os.execv(sys.executable,[sys.executable,script])
    except Exception: os._exit(0)
def _self_update_once():
    """One check. Returns 'restart' | 'updated' | 'clean' | 'error:<msg>'."""
    br=_gh("https://api.github.com/repos/%s/branches/%s"%(_SELFUP_REPO,_SELFUP_BRANCH))
    sha=br["commit"]["sha"];msg=(br["commit"]["commit"]["message"] or "").split("\n")[0]
    try:   # on-screen deploy health (same file the old pipeline wrote)
        with open(os.path.join(BASE_DIR,"deploy-status.json"),"w",encoding="utf-8") as fh:
            json.dump({"last_run":int(time.time()),"head":sha[:7],"head_msg":msg[:150]},fh)
    except Exception: pass
    st={}
    try:
        with open(_SELFUP_STATE,encoding="utf-8") as fh: st=json.load(fh)
    except Exception: pass
    if st.get("sha")==sha: return "clean"
    tree=_gh("https://api.github.com/repos/%s/git/trees/%s?recursive=1"%(_SELFUP_REPO,sha))
    backend_changed=False;wrote=0
    for it in tree.get("tree") or []:
        if it.get("type")!="blob": continue
        path=it.get("path") or ""
        if not path or path.startswith(".git") or path.startswith("__pycache__") or ".." in path or path=="deploy-status.json": continue
        try: data=_gh_raw(sha,path)
        except Exception as e: return "error:download %s: %s"%(path,e)
        dest=os.path.join(BASE_DIR,path)
        try:
            with open(dest,"rb") as fh:
                if fh.read()==data: continue                   # unchanged — don't touch it
        except Exception: pass
        d=os.path.dirname(dest)
        if d and not os.path.isdir(d): os.makedirs(d,exist_ok=True)
        tmp=dest+".selfup"
        with open(tmp,"wb") as fh: fh.write(data)
        os.replace(tmp,dest);wrote+=1
        if path=="dashboard_app.py": backend_changed=True
        print("self-update: wrote",path)
    with open(_SELFUP_STATE,"w",encoding="utf-8") as fh: json.dump({"sha":sha},fh)
    if wrote: print(f"self-update: now on {sha[:7]} ({wrote} file(s))")
    return "restart" if backend_changed else ("updated" if wrote else "clean")
def _http_date_skew():
    """Local clock minus real time, in seconds, measured from HTTPS Date headers (median of
    whichever of these big, always-on hosts answer). Positive = this machine runs fast."""
    skews=[]
    for u in ("https://www.google.com","https://www.cloudflare.com","https://www.microsoft.com"):
        try:
            t0=time.time()
            req=urllib.request.Request(u,method="HEAD",headers={"User-Agent":"brunos-dashboard"})
            with urllib.request.urlopen(req,timeout=10,context=SSL_CTX) as r:
                dh=r.headers.get("Date")
            if not dh: continue
            import email.utils as _eu
            server=_eu.parsedate_to_datetime(dh).timestamp()
            skews.append(((t0+time.time())/2)-server)      # compare against the midpoint of the request
        except Exception: continue
    if not skews: return None
    skews.sort(); return skews[len(skews)//2]

def clock_guard_loop():
    """Windows-only: keep the system clock honest. The ORDERMATE server (2012 R2, workgroup, years
    powered off) booted 37 minutes fast on 7 Aug 2026 — every RFX cloud reading then looked stale and
    the dash showed no probe temps, and use-by labels printed 37 min ahead. A workgroup box like this
    has no domain time source, so the dash — which runs with admin rights there — corrects it itself."""
    if sys.platform!="win32": return
    time.sleep(30)
    while True:
        try:
            skew=_http_date_skew()
            if skew is not None and abs(skew)>90:
                import subprocess
                r=subprocess.run(["powershell","-NoProfile","-Command",
                    "Set-Date -Date (Get-Date).AddSeconds(%.1f)"%(-skew)],
                    capture_output=True,text=True,timeout=30)
                ok=(r.returncode==0)
                print("clock_guard: clock was %+.0fs -> %s"%(skew,"corrected" if ok else ("FAILED: "+(r.stderr or "")[:120])))
            elif skew is not None:
                pass                                        # within tolerance — say nothing
        except Exception as e: print("clock_guard:",e)
        time.sleep(3600)

def photo_restore_once():
    """One-shot after a server migration: kitchen_data.json travels over the API but the task_photos
    FILES don't. If db['photo_restore_url'] is set (only ever pushed to the NEW server), fetch the
    manifest + every photo from the old server's relay instance over the LAN, then clear the key."""
    time.sleep(20)
    src=(db.get("photo_restore_url") or "").strip().rstrip("/")
    if not src: return
    try:
        man=json.loads(urllib.request.urlopen(src+"/photos/photo_manifest.json",timeout=30).read())
        names=[n for n in man.get("files",[]) if re.match(r'^[A-Za-z0-9_.-]+$',n or "")]
        got=skip=fail=0
        for n in names:
            dest=os.path.join(PHOTOS_DIR,n)
            if os.path.exists(dest): skip+=1; continue
            try:
                data=urllib.request.urlopen(src+"/photos/"+urllib.parse.quote(n),timeout=60).read()
                if data[:3] in (b"\xff\xd8\xff",b"\x89PN"):     # JPEG / PNG only
                    with open(dest,"wb") as fh: fh.write(data)
                    got+=1
                else: fail+=1
            except Exception: fail+=1
        print("photo_restore: %d fetched, %d already here, %d failed (of %d)"%(got,skip,fail,len(names)))
        if fail==0:
            with data_lock: db.pop("photo_restore_url",None); save_data(db)   # done — never runs again
    except Exception as e:
        print("photo_restore:",e)                            # key stays set → retried on next restart

def self_update_loop():
    if not _selfup_on():
        print("self-update: off on this machine");return
    time.sleep(20)                                             # let the app finish starting first
    while True:
        try:
            r=_self_update_once()
            if r=="restart":
                print("self-update: backend changed - restarting to apply");time.sleep(1)
                _relaunch_self()
            elif r.startswith("error:"): print("self-update:",r)
        except Exception as e: print(f"self_update_loop: {e}")
        time.sleep(180)
@app.route("/api/selfupdate_status")
def api_selfupdate_status():
    st={}
    try:
        with open(_SELFUP_STATE,encoding="utf-8") as fh: st=json.load(fh)
    except Exception: pass
    return jsonify({"enabled":_selfup_on(),"applied_sha":(st.get("sha") or "")[:7],"repo":_SELFUP_REPO})
# ==================================================================================

@app.route("/api/slips_test",methods=["POST"])
def api_slips_test():
    # remote sanity check: prints one demo combo slip from THIS machine (the server)
    demo={"ticket_name":"TEST","created_at":datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "source":{"name":"Point of Sale"},
          "line_items":[{"name":"BBQ CHICKEN","variation_name":"1/2","quantity":"1"},
                        {"name":"SIDE CHIPS","variation_name":"Regular","quantity":"1"},
                        {"name":"SIDE SLAW","variation_name":"Regular","quantity":"1","modifiers":[{"name":"HONEY MUSTARD"}]}]}
    if db.get("slips_enabled") is False: return jsonify({"ok":True,"paused":True,"note":"combo slip printing is switched OFF (slips_enabled=false)"})
    try: return jsonify({"ok":True,"slips":_slip_process(demo)[0],"enabled":_slips_enabled(),"printer":settings["printer_ip"]})
    except Exception as e: return jsonify({"ok":False,"error":str(e),"enabled":_slips_enabled()})
# ==================================================================================

def _kill_sibling_instances():
    # The app relaunches itself on every update, which on Windows leaves the OLD black console window behind →
    # they pile up on the server. On startup, close any OTHER python running dashboard_app.py (not us) so only
    # the newest window survives ("auto-close old when a new one pops up"). Best-effort; never blocks startup.
    if os.name!="nt": return
    try:
        import subprocess
        ps=("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
            "Where-Object { $_.CommandLine -like '*dashboard_app.py*' -and $_.ProcessId -ne %d } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }") % os.getpid()
        subprocess.run(["powershell","-NoProfile","-Command",ps],capture_output=True,timeout=15,
                       creationflags=0x08000000)   # CREATE_NO_WINDOW → the cleanup itself doesn't flash a window
        print("startup: closed any stale dashboard windows")
    except Exception as e:
        print("sibling-cleanup:",e)

if __name__=="__main__":
    import webbrowser
    _kill_sibling_instances()            # close leftover console windows from previous relaunches
    print("="*55)
    print("  Kitchen Operations Dashboard v2")
    print("="*55)
    print("  Local:  http://127.0.0.1:8080")
    print("  Tablet: http://<YOUR-IP>:8080")
    print("  Ctrl+C to stop")
    print("="*55)
    try:
        if _migrate_pins(): save_data(db); print("staff PINs: migrated plaintext -> hashed")
    except Exception as _e: print("pin migrate:",_e)
    threading.Thread(target=lambda:app.run(host="0.0.0.0",port=8080,debug=False,use_reloader=False,threaded=True),daemon=True).start()
    threading.Thread(target=square_poll_loop,daemon=True).start()
    threading.Thread(target=pl_report_loop,daemon=True).start()
    threading.Thread(target=pos_cache_loop,daemon=True).start()   # in-store orders list kept ready (catering picker)
    if _slips_enabled(): threading.Thread(target=slip_loop,daemon=True).start()   # combo box slips (server only)
    if _slips_enabled(): threading.Thread(target=ck_loop,daemon=True).start()                      # chicken slips when a Chicken KDS ticket is cleared
    # morning auto-switch-on writes to LIVE Square — server only, never a dev copy
    if sys.platform=="win32" or os.environ.get("DASH_AUTOON")=="1":
        threading.Thread(target=prodoff_auto_loop,daemon=True).start()
    threading.Thread(target=self_update_loop,daemon=True).start()                 # pull our own updates (no-op off the server)
    threading.Thread(target=rfx_poll_loop,daemon=True).start()
    threading.Thread(target=_rotbuf_loop,daemon=True).start()   # rotisserie-camera buffer for the pull verify
    threading.Thread(target=rotcam_local_loop,daemon=True).start()   # local (no-Gemini) oven watcher: shadow pull count on the rotisserie card
    threading.Thread(target=dock_watch_loop,daemon=True).start()                   # camera look at the probe docks while a probe is quiet                     # ThermoWorks RFX cloud probes (only acts when probe_source=='rfx')
    threading.Thread(target=clock_guard_loop,daemon=True).start()                  # ORDERMATE booted 37 min fast → probe readings all "stale"; keeps the clock honest
    threading.Thread(target=photo_restore_once,daemon=True).start()                # one-shot: pull task_photos from the old server after a migration (gated on a db key)
    threading.Thread(target=walkin_loop,daemon=True).start()                       # "customer waiting, nobody serving" watch (only acts when db['walkin'].enabled)
    threading.Thread(target=display_loop,daemon=True).start()                       # hot/cold display food-level watch (only acts when db['display_watch'].enabled)
    threading.Thread(target=foodwatch_loop,daemon=True).start()                     # salad+hot bar whole-display AI read, SHADOW (logs only; db['foodwatch'].enabled)
    threading.Thread(target=foodwatch_rec_loop,daemon=True).start()                 # training photos of both displays every minute (db['foodwatch'].record)
    threading.Thread(target=tables_loop,daemon=True).start()
    threading.Thread(target=_packev_prune,daemon=True).start()   # drop pack-evidence frames older than keep_days
    threading.Thread(target=packrec_loop,daemon=True).start()    # continuous bench recording
    threading.Thread(target=_packrec_prune_clips,daemon=True).start()
    threading.Thread(target=gem_health_loop,daemon=True).start() # Gemini key/billing ping every 6 h + email on failure/recovery
    threading.Thread(target=oven_loop,daemon=True).start()                        # UNOX oven step alerts (only acts when db['oven_watch'].enabled)
    threading.Thread(target=intables_loop,daemon=True).start()
    threading.Thread(target=noprobe_loop,daemon=True).start()
    threading.Thread(target=_psrch_build,daemon=True).start()   # ITEMS search ready before the first tap
    # Cook Guide removed from every screen (Marcel 11 Dec 2026: nobody uses it, hard to understand): its nightly rebuild no longer runs.
    try: _archive_backfill()
    except Exception as e: print("archive backfill:",e)
    threading.Thread(target=frontdoor_loop,daemon=True).start()                      # front-door customer-arrival watch (db.frontdoor_watch.enabled)
    threading.Thread(target=kds_loop,daemon=True).start()                            # KDS-screen reader for in-store ready (db.kds_reader.enabled)                      # inside-tables abandoned-food watch (db.intables_watch.enabled)                        # outside-tables abandoned-food watch (db.tables_watch.enabled)
    threading.Thread(target=timecard_audit_loop,daemon=True).start()                 # Sunday 11pm timecard tidy-up REPORT (read-only; never edits Square)
    threading.Thread(target=dialpad_poll_loop,daemon=True).start()                  # phone-order text-back (only acts when db['dialpad'].enabled)
    threading.Thread(target=backup_loop,daemon=True).start()                       # nightly local backup of kitchen_data.json
    # (3 Dec) no longer opens a browser tab on the server at every start - it piled up tabs on the Lenovo after each update; the server needs no page open
    # Nothing left to run on the main thread (the old Bluetooth probe-dock scan lived here): just keep the
    # process alive while the worker threads above do the work.
    while True: time.sleep(3600)
