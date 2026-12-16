"""Extra data for the Glance Home page (merged into /home by api.py build_home)."""
import json, time, datetime, urllib.request, urllib.parse, re
import siteconf as site

HA = site.HA
P1S = HA.get("printer", "")
CLIMATE = HA.get("climate", "climate.thermostat")
NET = HA.get("speedtest_prefix", "speedtest")        # sensor.<prefix>_download_speed / _upload_speed
ENERGY = HA.get("energy_prefix", "energy_monitor")   # Emporia Vue: sensor.<prefix>_power_minute_average_<n>
HVAC_CIRCUIT = str(HA.get("hvac_circuit", 2))
PHONES = re.compile(r"iphone|ipad|phone", re.I)


def _num(by, e):
    try:
        return float(by[e]["state"])
    except Exception:
        return None


def _age_h(s):
    try:
        t = datetime.datetime.fromisoformat(s["last_updated"])
        return (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() / 3600
    except Exception:
        return 999


def climate(by):
    c = by.get(CLIMATE)
    if not c:
        return None
    a = c["attributes"]
    lo, hi, t = a.get("target_temp_low"), a.get("target_temp_high"), a.get("temperature")
    if t:
        target = "%d°" % round(t)
    elif lo and hi:
        target = "%d–%d°" % (round(lo), round(hi))
    else:
        target = "—"
    mode = {"heat_cool": "Auto", "heat": "Heat", "cool": "Cool", "off": "Off"}.get(c["state"], c["state"])
    action = a.get("hvac_action") or ""
    return dict(mode=mode, action=action, temp=round(a.get("current_temperature") or 0), target=target,
                humidity=round(a.get("current_humidity") or 0), running=action in ("heating", "cooling"))


def presence(by):
    """person.* is GPS-driven. An optional WiFi tracker only overrides it when the phone's GPS
    report is stale (>3h). Don't use a laptop as the WiFi tracker: it reads not_home whenever it sleeps.
    People come from site.json home_assistant.people: [{"person", "gps", "wifi"?}]."""
    out = []
    for p in HA.get("people", []):
        e, gps, wifi = p["person"], p.get("gps"), p.get("wifi")
        if e not in by:
            continue
        home = by[e]["state"] == "home"
        g = by.get(gps)
        if wifi and by.get(wifi) and by[wifi]["state"] == "not_home" and (not g or _age_h(g) > 3):
            home = False
        out.append({"name": by[e]["attributes"].get("friendly_name", e), "home": home})
    return out


def rooms(by):
    R = HA.get("rooms", [])
    out = []
    for n, k in R:
        t = _num(by, f"sensor.{k}_temperature")
        if t is None:
            continue
        occ = by.get(f"binary_sensor.{k}_occupancy")
        out.append(dict(name=n, temp="%.0f" % t, occupied=bool(occ and occ["state"] == "on")))
    return out


def air(by):
    o = {}
    for k, e in [("indoor_aqi", "sensor.indoor_aqi"), ("purifier_pm25", "sensor.my_311i_max_pm_2_5"),
                 ("filter_life", "sensor.my_311i_max_filter_life"), ("outdoor_aqi", "sensor.outdoor_us_aqi"),
                 ("uv", "sensor.gw1100b_uv_index"), ("wind", "sensor.gw1100b_wind_speed")]:
        v = _num(by, e)
        if v is not None:
            o[k] = round(v)
    f = by.get("fan.my_311i_max_fan")
    o["purifier_on"] = bool(f and f["state"] == "on")
    a = o.get("outdoor_aqi")
    o["outdoor_label"] = ("Good" if a is None or a <= 50 else "Moderate" if a <= 100 else
                          "Unhealthy (sensitive)" if a <= 150 else "Unhealthy")
    return o


def energy(by):
    now = _num(by, "sensor.totalusage_power_minute_average")
    today = _num(by, "sensor.totalusage_energy_today")
    month = _num(by, "sensor.totalusage_energy_this_month")
    circuits = []
    for e, s in by.items():
        m = re.match(r"sensor\." + re.escape(ENERGY) + r"_power_minute_average_(\d+)$", e)
        if not m:
            continue
        name = s["attributes"].get("friendly_name", "").replace(" Power Minute Average", "")
        if "Unused" in name:
            continue
        w = _num(by, e)
        if w and w >= 5:
            circuits.append(dict(name=name, w=round(w)))
    circuits.sort(key=lambda c: -c["w"])
    top = circuits[:5]
    mx = max([c["w"] for c in top] or [1])
    for c in top:
        c["pct"] = round(c["w"] * 100 / mx)
    return dict(now_w=round(now or 0), today_kwh="%.1f" % (today or 0), month_kwh=round(month or 0), circuits=top)


def internet(by):
    wan = by.get("binary_sensor.eero_wan_status")
    down = _num(by, f"sensor.{NET}_download_speed")
    up = _num(by, f"sensor.{NET}_upload_speed")
    return dict(online=bool(wan and wan["state"] == "on"), down=round(down or 0), up=round(up or 0))


def chores(by):
    out = []
    for e, s in by.items():
        m = re.match(r"binary_sensor\.(.+)_due$", e)
        if not m:
            continue
        base = m.group(1)
        days = _num(by, f"sensor.{base}_days_since")
        every = _num(by, f"input_number.{base}_interval")
        if days is None:
            continue
        name = s["attributes"].get("friendly_name", base).replace(" Due", "")
        out.append(dict(name=name, due=s["state"] == "on", days=round(days),
                        every=round(every) if every else None,
                        over=round(days - every) if every and days > every else 0))
    out.sort(key=lambda c: (not c["due"], -c["over"], c["name"]))
    return dict(items=out, due=sum(c["due"] for c in out))


def appliances(by):
    st = lambda e: (by.get(e) or {}).get("state", "unavailable")
    status = st(f"sensor.{P1S}_print_status")
    printing = status in ("running", "prepare", "pause", "printing")
    p = dict(online=st(f"binary_sensor.{P1S}_online") == "on", status=status, printing=printing,
             error=st(f"binary_sensor.{P1S}_print_error") == "on" or st(f"binary_sensor.{P1S}_hms_errors") == "on")
    if printing:
        p.update(progress=round(_num(by, f"sensor.{P1S}_print_progress") or 0),
                 remaining=_num(by, f"sensor.{P1S}_remaining_time") or 0,
                 file=re.sub(r"^\d+-|\.gcode(\.3mf)?$", "", st(f"sensor.{P1S}_gcode_file_downloaded")),
                 layer=st(f"sensor.{P1S}_current_layer"), layers=st(f"sensor.{P1S}_total_layer_count"))
        r = p["remaining"]
        p["remaining_h"] = "%dh %02dm" % (int(r), round((r - int(r)) * 60)) if r else ""
    return dict(washer=st("input_select.washer_state"), dryer=st("input_select.dryer_state"), printer=p)


def batteries(by):
    """Only device batteries worth acting on: no phones/iPads (they charge themselves), <=30%."""
    low, ok = [], 0
    for e, s in by.items():
        a = s["attributes"]
        if a.get("device_class") != "battery" or not e.startswith("sensor."):
            continue
        name = a.get("friendly_name", e).replace(" Battery Level", "").replace(" Battery", "")
        if PHONES.search(name) or PHONES.search(e):
            continue
        try:
            v = round(float(s["state"]))
        except Exception:
            continue
        if v <= 30:
            low.append(dict(name=name, level=v))
        else:
            ok += 1
    low.sort(key=lambda b: b["level"])
    return dict(low=low, ok=ok)


_MEALS = {"t": 0, "v": None, "day": None}


def _local_date(start):
    """Calendar event start -> local date. All-day events give a date; timed ones are converted to local time first."""
    if start.get("date"):
        return datetime.date.fromisoformat(start["date"])
    return datetime.datetime.fromisoformat(start["dateTime"]).astimezone(site.TZ).date()


def meals(ha_url, ha_tok):
    """Next 7 days of dinners from HA's calendar API, cached 15 min within one local day.
    Returns None when the calendar can't be read (the template says so instead of "no dinners")."""
    start = site.today()
    if _MEALS["day"] == start and _MEALS["v"] is not None and time.time() - _MEALS["t"] < 900:
        return _MEALS["v"]
    out = []
    try:
        end = start + datetime.timedelta(days=7)
        cal = HA.get("dinner_calendar", "calendar.mealie_dinner")
        url = f"{ha_url}/api/calendars/{cal}?start={start}T00:00:00&end={end}T00:00:00"
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + ha_tok})
        for ev in json.load(urllib.request.urlopen(req, timeout=6)):
            dd = _local_date(ev.get("start") or {})
            label = "Tonight" if dd == start else ("Tomorrow" if dd == start + datetime.timedelta(days=1) else dd.strftime("%a"))
            out.append(dict(day=label, name=ev.get("summary", "")))
    except Exception:
        out = None
    _MEALS.update(t=time.time(), v=out, day=start)
    return out


def sun(by):
    s = by.get("sun.sun")
    if not s:
        return None
    a = s["attributes"]
    loc = lambda k: datetime.datetime.fromisoformat(a[k]).astimezone(site.TZ)
    f = lambda d: d.strftime("%-I:%M%p").lower()
    rise, sett = loc("next_rising"), loc("next_setting")
    up = s["state"] == "above_horizon"
    now = site.now()
    left = (sett - now).total_seconds() / 60 if up else None
    return dict(up=up, rise=f(rise), set=f(sett), dusk=f(loc("next_dusk")),
                left=("%dh %02dm" % divmod(int(left), 60)) if left is not None else "",
                elev=round(a.get("elevation") or 0))


def build(states, ha_url, ha_tok):
    by = {s["entity_id"]: s for s in states}
    grocery = by.get(HA.get("grocery_todo", "todo.mealie_groceries"))
    m = meals(ha_url, ha_tok)
    known = bool(grocery and grocery["state"].isdigit())
    return dict(climate=climate(by), presence=presence(by), rooms=rooms(by), air=air(by), energy=energy(by),
                internet=internet(by), hvac=hvac(by, ha_url, ha_tok), appliances=appliances(by), batteries=batteries(by),
                meals=m or [], meals_error=m is None, sun=sun(by),
                grocery_count=int(grocery["state"]) if known else 0, grocery_known=known)


_RUN = {"t": 0, "v": None, "day": None}


def _runtime_today(ha_url, ha_tok):
    """Minutes heating / cooling / fan since local midnight, from HA history (cached 5 min)."""
    day = site.today()
    if _RUN["day"] == day and _RUN["v"] is not None and time.time() - _RUN["t"] < 300:
        return _RUN["v"]
    out = {"heating": 0, "cooling": 0}
    try:
        now = site.now()
        # midnight built from the date, so its UTC offset is right on DST change days
        mid = datetime.datetime.combine(now.date(), datetime.time(0), tzinfo=site.TZ)
        q = urllib.parse.quote(mid.isoformat())
        url = f"{ha_url}/api/history/period/{q}?filter_entity_id={CLIMATE}&significant_changes_only=0"
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + ha_tok})
        rows = (json.load(urllib.request.urlopen(req, timeout=10)) or [[]])[0]
        for i, r in enumerate(rows):
            act = (r.get("attributes") or {}).get("hvac_action")
            if act not in out:
                continue
            t0 = max(datetime.datetime.fromisoformat(r["last_updated"]), mid)
            t1 = datetime.datetime.fromisoformat(rows[i + 1]["last_updated"]) if i + 1 < len(rows) else now
            out[act] += (t1 - t0).total_seconds() / 60
        out = {k: round(v) for k, v in out.items()}
    except Exception:
        out = None
    _RUN.update(t=time.time(), v=out, day=day)
    return out


def hvac(by, ha_url, ha_tok):
    c = by.get(CLIMATE)
    if not c:
        return None
    a = c["attributes"]
    st = lambda e: (by.get(e) or {}).get("state")
    fmt = lambda m: ("%dh %02dm" % (m // 60, m % 60)) if m >= 60 else "%dm" % m
    rt = _runtime_today(ha_url, ha_tok)
    return dict(
        mode={"heat_cool": "Auto", "heat": "Heat", "cool": "Cool", "off": "Off"}.get(c["state"], c["state"]),
        action=(a.get("hvac_action") or "idle").capitalize(),
        running=a.get("hvac_action") in ("heating", "cooling"),
        temp="%.1f" % (_num(by, HA.get("thermostat_temp", "")) or a.get("current_temperature") or 0),
        heat_to=round(a["target_temp_low"]) if a.get("target_temp_low") else (round(a["temperature"]) if c["state"] == "heat" and a.get("temperature") else None),
        cool_to=round(a["target_temp_high"]) if a.get("target_temp_high") else (round(a["temperature"]) if c["state"] == "cool" and a.get("temperature") else None),
        humidity=round(a.get("current_humidity") or 0),
        fan=(a.get("fan_mode") or "").capitalize(),
        comfort=(st("select." + CLIMATE.split(".", 1)[1] + "_current_mode") or "").capitalize(),
        window_pause=st("input_boolean.hvac_paused_for_window") == "on",
        power_w=round(_num(by, f"sensor.{ENERGY}_power_minute_average_{HVAC_CIRCUIT}") or 0),
        today_kwh="%.1f" % (_num(by, f"sensor.{ENERGY}_energy_today_{HVAC_CIRCUIT}") or 0),
        month_kwh=round(_num(by, f"sensor.{ENERGY}_energy_this_month_{HVAC_CIRCUIT}") or 0),
        heat_today=fmt(rt["heating"]) if rt else "?", cool_today=fmt(rt["cooling"]) if rt else "?",
    )
