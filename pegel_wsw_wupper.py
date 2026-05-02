#!/usr/bin/env python3
"""
WSW Pegel Modul — Bergisches Land / Wupper-Region
Kanal: #de-nw-wsw-wupper (ch10)

Stationen: Rhein (Köln, Düsseldorf) als Hochwasser-Indikator
           Wupper-eigene Pegel über WSV nicht verfügbar — Wupperverband
           übernimmt eigene Gewässer (Wupper, Agger, Dhünn).
           Rhein-Pegel bei Leverkusen/Köln reflektiert Zufluss aus Bergischem Land.

Schwellen: Amtliche Hochwasser-Meldestufen NRW (WSV/LANUV)
"""
import requests, json, os, urllib.parse
from datetime import datetime, date

CHANNEL_IDX  = 10
STATE_FILE   = "/opt/nina/pegel_wsw_wupper_state.json"
DAILY_FILE   = "/opt/nina/pegel_wsw_wupper_daily.json"
QUIET_START  = 22
QUIET_END    = 7
CONFIRM_REQ  = 2
COOLDOWN_ALM = 7200    # 2h für HW-Stufen
COOLDOWN_ATT = 43200   # 12h für Aufmerksamkeit

# Rhein-Pegel als Proxy für Bergisches Land / Wupper-Mündungsbereich
# Wupper mündet bei Leverkusen in den Rhein (zwischen Köln und Düsseldorf)
STATIONS = {
    "Rhein/Köln": {
        "wsv_name": "KÖLN",
        "einheit": "cm",
        "schwellen": [
            (430, "⚡ AUFMERKSAMKEIT"),
            (530, "🟡 MELDESTUFE 1"),
            (630, "🟠 MELDESTUFE 2"),
            (770, "🔴 MELDESTUFE 3"),
        ]
    },
    "Rhein/Düsseldorf": {
        "wsv_name": "DÜSSELDORF",
        "einheit": "cm",
        "schwellen": [
            (450, "⚡ AUFMERKSAMKEIT"),
            (550, "🟡 MELDESTUFE 1"),
            (650, "🟠 MELDESTUFE 2"),
            (800, "🔴 MELDESTUFE 3"),
        ]
    },
}

def fetch(wsv_name):
    try:
        url = f"https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations/{urllib.parse.quote(wsv_name)}/W/currentmeasurement.json"
        r = requests.get(url, timeout=10)
        if r.ok:
            d = r.json()
            return float(d["value"]), d["timestamp"]
    except Exception as e:
        print(f"WSW-Wupper fetch error {wsv_name}: {e}")
    return None, None

def load_state():
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE) as f:
                return json.load(f)
    except:
        pass
    return {"alarmed": {}, "confirm": {}}

def save_state(s):
    with open(STATE_FILE, "w") as f:
        json.dump(s, f, indent=2)

def load_daily():
    try:
        if os.path.exists(DAILY_FILE):
            with open(DAILY_FILE) as f:
                return json.load(f)
    except:
        pass
    return {"last_date": ""}

def save_daily(d):
    with open(DAILY_FILE, "w") as f:
        json.dump(d, f, indent=2)

def is_quiet():
    h = datetime.now().hour
    return h >= QUIET_START or h < QUIET_END

def run_wsw_wupper(send_channel_fn, test_mode=False):
    now    = datetime.now()
    ts_str = now.strftime("%d.%m. %H:%M")

    if test_mode:
        parts = []
        for key, cfg in STATIONS.items():
            val, _ = fetch(cfg["wsv_name"])
            if val is not None:
                parts.append(f"{key}: {val:.0f}cm")
        msg = f"💧 [TEST] WSW-PEGEL BGL {ts_str} | " + " | ".join(parts)
        send_channel_fn(CHANNEL_IDX, msg)
        print(f"WSW-Wupper Test: {msg}")
        return

    state = load_state()
    quiet = is_quiet()

    for key, cfg in STATIONS.items():
        val, ts = fetch(cfg["wsv_name"])
        if val is None:
            continue

        active = None
        for thr, label in sorted(cfg["schwellen"], reverse=True):
            if val >= thr:
                active = (thr, label)
                break

        ck = f"{key}_confirm"
        ak = f"{key}_{active[0] if active else 'none'}"

        if active:
            thr, label = active
            is_att = "AUFMERKSAMKEIT" in label
            if quiet and is_att:
                continue

            prev = state["confirm"].get(ck, {"key": ak, "count": 0})
            if prev.get("key") != ak:
                prev = {"key": ak, "count": 0}
            prev["count"] += 1
            state["confirm"][ck] = prev

            if prev["count"] < CONFIRM_REQ:
                continue

            last = state["alarmed"].get(ak, "")
            cooldown = COOLDOWN_ATT if is_att else COOLDOWN_ALM
            if last:
                try:
                    if (now - datetime.fromisoformat(last)).total_seconds() < cooldown:
                        continue
                except:
                    pass

            msg = f"💧 WSW-PEGEL {key} | {label} | {val:.0f}cm | {ts_str}"
            send_channel_fn(CHANNEL_IDX, msg)
            state["alarmed"][ak] = now.isoformat()
            print(f"WSW-Wupper Alarm: {msg}")
        else:
            for thr, _ in cfg["schwellen"]:
                state["alarmed"].pop(f"{key}_{thr}", None)
            state["confirm"].pop(ck, None)

    save_state(state)

    # Tagesbericht 07-09 Uhr
    daily = load_daily()
    today = date.today().isoformat()
    h = now.hour
    if daily.get("last_date") != today and 7 <= h <= 9:
        parts = []
        for key, cfg in STATIONS.items():
            val, _ = fetch(cfg["wsv_name"])
            if val is not None:
                parts.append(f"{key}: {val:.0f}cm")
        if parts:
            msg = f"📊 WSW-PEGEL BGL {ts_str} | " + " | ".join(parts)
            send_channel_fn(CHANNEL_IDX, msg)
            print(f"WSW-Wupper Tagesbericht: {msg}")
            daily["last_date"] = today
            save_daily(daily)
