"""Homelab page data for Glance (/homelab). Imported by api.py; built in the background refresher.
Services: link = public https://<name>.<domain> hostname (if any); probe = LAN ip:port (shown, never linked)."""
import json, os, time, urllib.request, urllib.error, ssl
from concurrent.futures import ThreadPoolExecutor
import siteconf as site

CTX = ssl.create_default_context()
PROX_CTX = site.proxmox_ssl()
NAS_FILE = site.data_file("nas-shares.json")
UPD_FILE = site.data_file("selfhosted-updates.json")

# Service list and category order come from site.json ("services", "service_categories").
SERVICES = [(x["cat"], x["name"], x.get("public"), x["lan"], x["probe"], x.get("icon", "")) for x in site.get("services", [])]
CAT_ORDER = site.get("service_categories") or list(dict.fromkeys(s[0] for s in SERVICES))
# A service counts as up on 2xx/3xx, or 401/403 (it answered and asked for a login). 404 or 5xx is down.
UP_CODES = lambda c: 200 <= c < 400 or c in (401, 403)

UA = "Mozilla/5.0 (glance-agent homelab probe)"
def _get(url, headers=None, timeout=5):
    h = {"User-Agent": UA}; h.update(headers or {})
    ctx = PROX_CTX if ":8006" in url.split("/")[2] else CTX
    return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout, context=ctx)

def _probe(svc):
    cat, name, host, lan, path, icon = svc
    scheme = "https" if lan.endswith(":8006") else "http"
    t = time.time()
    try:
        r = _get(path if path.startswith("http") else f"{scheme}://{lan}{path}", timeout=5); code = r.status
    except urllib.error.HTTPError as e: code = e.code
    except Exception: code = 0
    up = UP_CODES(code)
    return dict(cat=cat, name=name, url=site.public(host), host=f"{host}.{site.DOMAIN}" if host else "", code=code,
                lan=lan, icon=icon, up=up, ms=round((time.time() - t) * 1000) if up else None)

def services():
    with ThreadPoolExecutor(16) as ex:
        res = list(ex.map(_probe, SERVICES))
    cats = []
    for c in CAT_ORDER:
        items = [s for s in res if s["cat"] == c]
        cats.append(dict(name=c, items=items, down=sum(not s["up"] for s in items)))
    return dict(categories=cats, up=sum(s["up"] for s in res), total=len(res),
                down=[s["name"] for s in res if not s["up"]])

def tunnel():
    # Public path end to end: Cloudflare -> tunnel -> NPM -> Jellyfin (no Access on this host)
    try:
        return _get(site.get("tunnel_check"), timeout=8).status == 200
    except Exception: return False

def containers(prox_url, prox_tok):
    try:
        d = json.load(_get(prox_url + "/api2/json/cluster/resources?type=vm", {"Authorization": prox_tok}, 6))["data"]
    except Exception as e:
        return dict(ok=False, err=str(e)[:80], items=[])
    gb = 1073741824; items = []
    for x in sorted(d, key=lambda x: x.get("vmid", 0)):
        if x.get("template"): continue
        mem = x.get("mem", 0); maxmem = x.get("maxmem") or 1
        items.append(dict(id=x["vmid"], name=x.get("name", "?"), status=x.get("status"),
                          cpu=round(x.get("cpu", 0) * 100), mem=round(mem / maxmem * 100),
                          mem_gb="%.1f" % (mem / gb), disk=round(x.get("disk", 0) / max(x.get("maxdisk", 1), 1) * 100)))
    return dict(ok=True, items=items, running=sum(i["status"] == "running" for i in items), total=len(items))

def nas_shares():
    try:
        d = json.load(open(NAS_FILE))
        d["age_h"] = round((time.time() - d.get("generated", 0)) / 3600, 1)
        d["stale"] = d["age_h"] > 36
        return d
    except Exception as e:
        return dict(ok=False, err=str(e)[:80], groups=[])

def updates(ha_states):
    groups = {}
    for s in ha_states:
        if s["entity_id"].startswith("update.") and s["state"] == "on":
            a = s.get("attributes", {})
            title = a.get("title") or a.get("friendly_name") or s["entity_id"]
            g = "Network" if "eero" in title.lower() else ("NAS" if site.HA.get("nas_update_hint", "\0") in s["entity_id"] else "Home Assistant")
            groups.setdefault(g, []).append(f'{title}: {a.get("installed_version")} → {a.get("latest_version")}')
    try:
        su = json.load(open(UPD_FILE))
        for it in su.get("items", []):
            g = {"docker": "Docker images", "apt": "OS packages", "app": "Apps"}.get(it.get("kind"), "Other")
            groups.setdefault(g, []).append(it["text"])
        checked = su.get("generated_h", "")
        known = True
    except Exception:
        checked, known = "", False
    order = ["Home Assistant", "Network", "NAS", "Apps", "Docker images", "OS packages", "Other"]
    out = [dict(name=g, items=groups[g]) for g in order if g in groups]
    return dict(groups=out, count=sum(len(g["items"]) for g in out), checked=checked, known=known)

def media(host, rkey, skey):
    out = dict(ok=True, queue=[], recent=[], issues=[])
    for app, port, key, kind in (("Radarr", 7878, rkey, "movie"), ("Sonarr", 8989, skey, "series")):
        base = f"http://{host}:{port}/api/v3"; h = {"X-Api-Key": key}
        try:
            for x in json.load(_get(base + "/health", h, 6)):
                if x.get("type") == "error": out["issues"].append(f'{app}: {x.get("message", "")[:90]}')
            q = json.load(_get(base + "/queue?pageSize=20&includeMovie=true&includeSeries=true&includeEpisode=true", h, 6))
            for r in q.get("records", []):
                size = r.get("size") or 0; left = r.get("sizeleft") or 0
                pct = round((1 - left / size) * 100) if size else 0
                title = r.get("title", "")
                if kind == "movie" and r.get("movie"): title = f'{r["movie"]["title"]} ({r["movie"].get("year", "")})'
                if kind == "series" and r.get("series") and r.get("episode"):
                    e = r["episode"]; title = f'{r["series"]["title"]} S{e.get("seasonNumber", 0):02d}E{e.get("episodeNumber", 0):02d}'
                out["queue"].append(dict(app=app, title=title, pct=pct, state=r.get("trackedDownloadState") or r.get("status", "")))
            hist = json.load(_get(base + "/history?pageSize=6&sortKey=date&sortDirection=descending&eventType=3"
                                  + ("&includeMovie=true" if kind == "movie" else "&includeSeries=true&includeEpisode=true"), h, 6))
            for r in hist.get("records", []):
                title = r.get("sourceTitle", "")
                if kind == "movie" and r.get("movie"): title = f'{r["movie"]["title"]} ({r["movie"].get("year", "")})'
                if kind == "series" and r.get("series") and r.get("episode"):
                    e = r["episode"]; title = f'{r["series"]["title"]} S{e.get("seasonNumber", 0):02d}E{e.get("episodeNumber", 0):02d}'
                out["recent"].append(dict(app=app, title=title, date=r.get("date", "")))
        except Exception as e:
            out["ok"] = False; out["issues"].append(f"{app} API unreachable")
    out["recent"].sort(key=lambda r: r["date"], reverse=True)
    for r in out["recent"]:
        r["when"] = r["date"][5:10].replace("-", "/") if r["date"] else ""
    out["recent"] = out["recent"][:6]
    out["seedbox_ok"] = not any("download client" in i.lower() or "qbittorrent" in i.lower() for i in out["issues"])
    return out

def build(prox, syn, ha_states, prox_url, prox_tok):
    with ThreadPoolExecutor(5) as ex:
        fs = ex.submit(services); ft = ex.submit(tunnel); fc = ex.submit(containers, prox_url, prox_tok)
        fm = ex.submit(media, (os.environ.get("ARR_HOST") or site.S.get("lan", {}).get("arr_host", "")), os.environ.get("RADARR_KEY", ""), os.environ.get("SONARR_KEY", ""))
        svc, tun, cts, med = fs.result(), ft.result(), fc.result(), fm.result()
    upd = updates(ha_states)
    nas = nas_shares()
    tiles = [
        dict(name="NAS", ok=bool(syn.get("ok")), value=f'{syn.get("storage", "?")}%',
             sub=f'{syn.get("used_tb", "?")} of {syn.get("total_tb", "?")} TB · CPU {syn.get("cpu", "?")}%' if syn.get("ok") else "API unreachable"),
        dict(name="Proxmox", ok=bool(prox.get("ok")), value=f'{prox.get("cpu", "?")}% CPU',
             sub=f'RAM {prox.get("ram", "?")}% · {cts.get("running", "?")}/{cts.get("total", "?")} CTs up' if prox.get("ok") else "API unreachable"),
        dict(name="Public access", ok=tun, value="Online" if tun else "Down", sub="Cloudflare tunnel → NPM"),
        dict(name="Services", ok=not svc["down"], value=f'{svc["up"]}/{svc["total"]}',
             sub=("Down: " + ", ".join(svc["down"][:3]) + ("…" if len(svc["down"]) > 3 else "")) if svc["down"] else "All responding"),
        dict(name="Downloads", ok=med["ok"] and not med["issues"], value=f'{len(med["queue"])} queued',
             sub=(med["issues"][0][:60] if med["issues"] else "Seedbox link OK")),
        dict(name="Updates", ok=None if upd["known"] else False, value=str(upd["count"]) if upd["known"] else "?",
             sub=("pending" if upd["count"] else "Everything current") if upd["known"] else "Update checker has not reported"),
    ]
    return dict(tiles=tiles, services=svc, containers=cts, nas=nas, updates=upd, media=med,
                updated=time.strftime("%-I:%M %p"))
