#!/usr/bin/env python3
"""Aggregator for the Glance Focus + Home pages. Background refresh every 60s; instant snapshots."""
import os, json, ssl, time, threading, subprocess, urllib.request, urllib.parse, re, sys
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import siteconf as site

CTX=ssl.create_default_context()        # normal certificate checks; Proxmox uses its own CA (site.proxmox_ssl)
PROX_CTX=site.proxmox_ssl()
HA_ENT=site.HA
PROX_URL=os.environ.get("PROXMOX_URL",""); PROX_TOK=os.environ.get("PROXMOX_TOKEN","")
SYN_IP=os.environ.get("SYNOLOGY_IP",""); SYN_PORT=os.environ.get("SYNOLOGY_PORT","5000")
SYN_USER=os.environ.get("SYNOLOGY_USER",""); SYN_PASS=os.environ.get("SYNOLOGY_PASS","")
HA_URL=os.environ.get("HA_URL") or site.S["lan"]["home_assistant"]; HA_TOK=os.environ.get("HA_TOKEN","")
_cache={}
def cached(key,ttl,fn):
    now=time.time(); v=_cache.get(key)
    if v and now-v[0]<ttl: return v[1]
    val=fn(); _cache[key]=(now,val); return val
def get(url,headers=None,timeout=6):
    ctx=PROX_CTX if PROX_URL and url.startswith(PROX_URL) else CTX
    return urllib.request.urlopen(urllib.request.Request(url,headers=headers or {}),timeout=timeout,context=ctx)
def ha_states():
    return json.load(get(HA_URL+"/api/states",{"Authorization":"Bearer "+HA_TOK},8))

def proxmox():
    try:
        d=json.load(get(PROX_URL+"/api2/json/cluster/resources",{"Authorization":PROX_TOK},6))["data"]
        n=[x for x in d if x.get("type")=="node"][0]; gb=1073741824
        return dict(ok=True,cpu=round(n["cpu"]*100),ram=round(n["mem"]/n["maxmem"]*100),
                    ram_used="%.1f"%(n["mem"]/gb),ram_total="%.0f"%(n["maxmem"]/gb))
    except Exception as e: return dict(ok=False,err=str(e)[:80])
def synology():
    try:
        base=f"http://{SYN_IP}:{SYN_PORT}/webapi/entry.cgi"
        au=json.load(get(base+"?"+urllib.parse.urlencode(dict(api="SYNO.API.Auth",version="6",method="login",
            account=SYN_USER,passwd=SYN_PASS,session="FileStation",format="sid")),None,15))
        sid=au["data"]["sid"]
        st=json.load(get(base+"?"+urllib.parse.urlencode(dict(api="SYNO.Core.System",method="info",type="storage",version="1",_sid=sid)),None,15))
        ut=json.load(get(base+"?"+urllib.parse.urlencode(dict(api="SYNO.Core.System.Utilization",method="get",version="1",_sid=sid)),None,15))
        vol=st["data"]["vol_info"][0]; tot=float(vol["total_size"]); used=float(vol["used_size"]); tb=1099511627776
        return dict(ok=True,storage=round(used/tot*100),used_tb="%.2f"%(used/tb),total_tb="%.2f"%(tot/tb),
                    cpu=ut["data"]["cpu"]["user_load"],ram=ut["data"]["memory"]["real_usage"])
    except Exception as e: return dict(ok=False,err=str(e)[:80])
CRIT=[tuple(x) for x in site.get("critical",[])]
def probe(item):
    name,url=item
    try:
        r=get(url,timeout=4); return (name,r.status) if r.status>=500 else None
    except urllib.error.HTTPError as e: return (name,e.code) if e.code>=500 else None
    except Exception: return (name,"unreachable")
def down_services():
    with ThreadPoolExecutor(max_workers=6) as ex: return [r for r in ex.map(probe,CRIT) if r]
def glance_update():
    try:
        cur=subprocess.run(["/opt/glance/glance","--version"],capture_output=True,text=True,timeout=5).stdout.strip()
        cur=re.search(r"v?[\d.]+",cur).group(0).lstrip("v")
        latest=cached("gh_glance",21600,lambda: json.load(get(
            "https://api.github.com/repos/glanceapp/glance/releases/latest",
            {"Accept":"application/vnd.github+json","User-Agent":"glance-agent"},6))["tag_name"].lstrip("v"))
        t=lambda v: tuple(int(x) for x in re.findall(r"\d+",v))
        if t(latest)>t(cur): return f"Glance v{cur} → v{latest}"
    except Exception: pass
    return None
def ha_flags(d):
    out=[]
    for s in d:
        if s["entity_id"].startswith("update.") and s["state"]=="on":
            a=s.get("attributes",{}); out.append(("update",f'{a.get("title") or a.get("friendly_name")}: {a.get("installed_version")} → {a.get("latest_version")}'))
    for s in d:
        a=s.get("attributes",{})
        if a.get("device_class")=="problem" and s["state"]=="on": out.append(("down",f'HA: {a.get("friendly_name",s["entity_id"])}'))
        if a.get("device_class")=="battery" and s["state"] not in ("unavailable","unknown") and not any(k in (a.get("friendly_name") or s["entity_id"]).lower() for k in ("iphone","ipad")):
            try:
                if float(s["state"])<20: out.append(("warn",f'Low battery: {a.get("friendly_name",s["entity_id"])} {s["state"]}%'))
            except: pass
    pn=[s for s in d if s["entity_id"].startswith("persistent_notification.")]
    if pn: out.append(("warn",f'{len(pn)} HA notification(s)'))
    return out
def build_status(states,ha_ok=True):
    with ThreadPoolExecutor(max_workers=4) as ex:
        fp=ex.submit(proxmox); fs=ex.submit(synology); fd=ex.submit(down_services); fg=ex.submit(glance_update)
        prox,syn,downs,g=fp.result(),fs.result(),fd.result(),fg.result()
    att=[dict(sev="down",text=f"{n} — {c}") for n,c in downs]
    if not prox["ok"]: att.append(dict(sev="down",text="Proxmox API unreachable"))
    if not syn["ok"]: att.append(dict(sev="down",text="Synology API unreachable"))
    if not ha_ok: att.append(dict(sev="down",text="Home Assistant API unreachable (alerts below may be missing)"))
    if g: att.append(dict(sev="update",text=g))
    for sev,text in ha_flags(states): att.append(dict(sev=sev,text=text))
    try:
        su=json.load(open(site.data_file("selfhosted-updates.json")))
        for it in su.get("items",[]): att.append(dict(sev=it.get("sev","update"),text=it["text"]))
        if time.time()-su.get("generated",0)>36*3600: att.append(dict(sev="warn",text="Update checker stale (last run "+su.get("generated_h","?")+")"))
    except FileNotFoundError: att.append(dict(sev="warn",text="Update checker has not run (no selfhosted-updates.json)"))
    except Exception as e: att.append(dict(sev="warn",text=f"Update checker unreadable: {e}"))
    order={"down":0,"warn":1,"update":2}; att.sort(key=lambda x:order.get(x["sev"],3))
    return dict(proxmox=prox,synology=syn,attention=att,count=len(att),ha_ok=ha_ok,
                updated=time.strftime("%-I:%M%p"),generated=int(time.time()))

def build_home(d):
    by={s["entity_id"]:s for s in d}
    fn=lambda s: s["attributes"].get("friendly_name",s["entity_id"])
    def num(e):
        try: return float(by[e]["state"])
        except: return None
    g=by.get(HA_ENT.get("garage",""))
    garage={"state": (g["state"] if g else "?"), "open": bool(g and g["state"]!="closed")}
    doors=[]
    for s in d:
        a=s["attributes"]
        if s["entity_id"].startswith("binary_sensor.") and a.get("device_class") in ("door","window","opening"):
            doors.append({"name":fn(s).replace(" Contact","").replace("Garage Door ",""),"open": s["state"]=="on"})
    # climate, presence and batteries come from homeextra.build (merged below)
    ROOMS=[(n,f"sensor.{k}_temperature") for n,k in HA_ENT.get("rooms",[])]
    if HA_ENT.get("thermostat_temp"): ROOMS.append(("Thermostat",HA_ENT["thermostat_temp"]))
    indoor=[{"name":n,"temp":"%.1f"%num(e)} for n,e in ROOMS if num(e) is not None]
    outdoor={}
    for key,e in [("temp","sensor.gw1100b_outdoor_temperature"),("feels","sensor.gw1100b_feels_like_temperature"),
                  ("humidity","sensor.gw1100b_humidity"),("dewpoint","sensor.gw1100b_dewpoint")]:
        v=num(e)
        if v is not None: outdoor[key]=round(v)
    lights=[s for s in d if s["entity_id"].startswith("light.") and "status_light" not in s["entity_id"] and HA_ENT.get("speedtest_prefix","\0") not in s["entity_id"]]
    on=[{"name":fn(s)} for s in lights if s["state"]=="on"]
    lights_info={"on":sorted(on,key=lambda x:x["name"]),"on_count":len(on),"total":len(lights)}
    r=dict(garage=garage,doors=doors,indoor=indoor,outdoor=outdoor,lights=lights_info,
           updated=time.strftime("%-I:%M%p"),generated=int(time.time()))
    try: r.update(homeextra.build(d,HA_URL,HA_TOK))
    except Exception as e: r["extra_error"]=str(e)[:160]   # templates check extra_error instead of showing zeros
    return r

SNAP={"loading":True}; SNAPH={"loading":True}; SNAPL={"loading":True}; LOCK=threading.Lock()
import homelab, homeextra, tasks, workcal, jira, bitbucket, extras, community, media, stoic
def refresher():
    global SNAP,SNAPH,SNAPL
    while True:
        try: states=ha_states(); ha_ok=True
        except Exception: states=[]; ha_ok=False
        try: s=build_status(states,ha_ok)
        except Exception as e: s={"error":str(e)[:120]}
        try: h=build_home(states) if states else {"error":"no HA states"}
        except Exception as e: h={"error":str(e)[:120]}
        try: l=homelab.build(s.get("proxmox",{}),s.get("synology",{}),states,PROX_URL,PROX_TOK)
        except Exception as e: l={"error":str(e)[:160]}
        with LOCK: SNAP,SNAPH,SNAPL=s,h,l
        time.sleep(60)
LOCAL={"127.0.0.1","::1"}
# A page load fires 10+ widget requests at once. The stdlib default backlog of 5 overflowed, and the kernel
# retried dropped connections after 1 s, so cold pages took ~1 s. 128 removes that.
ThreadingHTTPServer.request_queue_size=128
ThreadingHTTPServer.daemon_threads=True
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_GET(self):
        # Data feeds are read only by Glance on this host. The reverse proxy forwards POST actions only.
        if self.client_address[0] not in LOCAL: self.send_response(403); self.end_headers(); return
        p=self.path.rstrip("/")
        if p=="/status": body=SNAP
        elif p=="/home": body=SNAPH
        elif p=="/homelab": body=SNAPL
        elif p=="/bitbucket":
            body=extras._cached("bitbucket",120,bitbucket.build)   # refreshed in the background, never blocks Glance
        elif p=="/jira":
            body=extras._cached("jira",240,jira.build)
        elif p=="/workcal":
            body=extras._cached("workcal",60,workcal.build)
        elif p=="/clock": body=extras.clock()
        elif p=="/onthisday": body=extras.onthisday()
        elif p=="/stoic": body=stoic.today()
        elif p=="/jellyfin": body=extras.jellyfin()
        elif p=="/money": body=extras.money()
        elif p=="/media":
            body=media.build()
        elif p=="/mealie": body=community.mealie()
        elif p=="/aircraft": body=community.aircraft()
        elif p in ("/karakeep","/seerr/trending","/seerr/users"):
            body={"/karakeep":community.karakeep,"/seerr/trending":community.seerr_trending,"/seerr/users":community.seerr_users}[p]()
        elif p=="/seerr":
            body=extras.seerr()
        elif p in ("/tasks","/tasks/work","/tasks/personal"):
            t=extras._cached("tasks",60,tasks.build); k=p.rsplit("/",1)[-1]
            body=t if k=="tasks" or not t.get("ok") else {"ok":True,"date":t["date"],k:t[k]}
        else: self.send_response(404); self.end_headers(); return
        with LOCK: data=json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Type","application/json")
        self.end_headers(); self.wfile.write(data)
_JWKS=None
MAIN=site.get("dashboards",{}).get("main",""); WORK=site.get("dashboards",{}).get("work","")
ORIGINS={o:a for o,a in ((MAIN,os.environ.get("CF_ACCESS_AUD","")),(WORK,os.environ.get("CF_ACCESS_AUD_WORK",""))) if o}
ACCESS_ISS=f'https://{site.get("cloudflare_access_team","")}.cloudflareaccess.com'
PROXY_IP=site.get("proxy_ip","")
def _access_email(tok,aud):
    """Verify a Cloudflare Access JWT (signature, audience, issuer) and return its email."""
    global _JWKS
    import jwt
    if _JWKS is None: _JWKS=jwt.PyJWKClient(ACCESS_ISS+"/cdn-cgi/access/certs",cache_keys=True)
    key=_JWKS.get_signing_key_from_jwt(tok).key
    c=jwt.decode(tok,key,algorithms=["RS256"],audience=aud,issuer=ACCESS_ISS)
    return (c.get("email") or "").lower()
def _allowed(var): return [e.strip().lower() for e in os.environ.get(var,"").split(",") if e.strip()]
def _do_post(self):
    # Only path in: NPM (<site>/_agent/...) -> here. Requires NPM source IP, a same-origin request from a
    # known dashboard origin, and a VALID Access JWT for that origin's app whose email is allowed for the action.
    path=self.path.split("?")[0]
    deny=lambda c: (self.send_response(c),self.end_headers())
    m1=re.fullmatch(r"/seerr/(\d+)/(approve|decline)",path); m2=re.fullmatch(r"/todoist/([A-Za-z0-9]+)/close",path)
    if not (m1 or m2): return deny(404)
    if not PROXY_IP or self.client_address[0]!=PROXY_IP: return deny(403)
    origin=self.headers.get("Origin","")
    if origin not in ORIGINS or not ORIGINS[origin]: return deny(403)
    if m1 and origin!=MAIN: return deny(403)
    try: email=_access_email(self.headers.get("Cf-Access-Jwt-Assertion",""),ORIGINS[origin])
    except Exception: return deny(403)
    if email not in _allowed("SEERR_ACTION_EMAILS" if m1 else "TODOIST_ACTION_EMAILS"): return deny(403)
    try:
        if m1: extras.seerr_action(m1.group(1),m1.group(2))
        else: community.todoist_close(m2.group(1))
    except Exception: return deny(502)
    if m2: return deny(204)   # Todoist buttons use fetch() and treat only 204 as done (a login redirect is not success)
    ref=self.headers.get("Referer","")
    self.send_response(303); self.send_header("Location",ref if ref.startswith(origin+"/") else origin+"/"); self.end_headers()
H.do_POST=_do_post
if __name__=="__main__":
    threading.Thread(target=refresher,daemon=True).start()
    def warm():   # build every cached feed once at startup so the first page load after a restart is fast
        for f in (extras.jellyfin,extras.seerr,extras.money,extras.onthisday,community.mealie,community.karakeep,
                  community.seerr_trending,community.seerr_users,community.aircraft,media.build,
                  lambda: extras._cached("tasks",60,tasks.build),lambda: extras._cached("workcal",60,workcal.build),
                  lambda: extras._cached("jira",240,jira.build),lambda: extras._cached("bitbucket",120,bitbucket.build)):
            try: f()
            except Exception: pass
    threading.Thread(target=warm,daemon=True).start()
    ThreadingHTTPServer((os.environ.get("AGENT_BIND","0.0.0.0"),int(os.environ.get("AGENT_PORT","5008"))),H).serve_forever()
