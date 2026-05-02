# ============================================================
# RUHR-PEGEL MODUL — ergänzt nina_monitor.py
# Schwellen basierend auf historischen WSV-Daten
# Fix 07.04.2026: Muelheim AUFMERKSAMKEIT entfernt (Schiffswellen),
#                 Quiet Hours (22-7h), Bestätigungs-Counter, 12h Cooldown
# ============================================================

PEGEL_STATIONS = {
    "Hattingen": {
        "station": "Hattingen",
        "einheit": "cm",
        "schwellen": [
            (300, "⚡ AUFMERKSAMKEIT"),
            (400, "🟡 HOCHWASSER Stufe 1"),
            (520, "🟠 HOCHWASSER Stufe 2"),
            (620, "🔴 HOCHWASSER Stufe 3 — Schleusenstraße überflutet"),
        ]
    },
    "Muelheim": {
        "station": "SCHLOSSBRÜCKE MÜLHEIM",
        "einheit": "m+NN",
        # Kein AUFMERKSAMKEIT — Station unzuverlässig (Schiffswellen)
        # Normalstand ~31.8-32.0 ist kein Alarm
        "schwellen": [
            (33.0, "🟡 HOCHWASSER Stufe 1"),
            (33.5, "🟠 HOCHWASSER Stufe 2"),
            (35.0, "🔴 HOCHWASSER Stufe 3"),
        ]
    },
}

PEGEL_STATE_FILE = "/opt/nina/pegel_state.json"
PEGEL_DAILY_FILE = "/opt/nina/pegel_last_daily.json"
PEGEL_HISTORY_FILE = "/opt/nina/pegel_history.json"
PEGEL_HISTORY_RETAIN_H = 25

# Ruhezeit: kein AUFMERKSAMKEIT nachts
QUIET_HOUR_START = 22
QUIET_HOUR_END = 7

# Bestätigung: Alarm erst nach N konsekutiven Messungen über Schwelle
CONFIRM_READINGS_REQUIRED = 2

import requests, json, os
from datetime import datetime, date, timedelta


def fetch_pegel(station_key):
    cfg = PEGEL_STATIONS[station_key]
    station_name = cfg["station"]
    try:
        import urllib.parse
        name_enc = urllib.parse.quote(station_name)
        url = f"https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations/{name_enc}/W/currentmeasurement.json"
        r = requests.get(url, timeout=10)
        if r.ok:
            data = r.json()
            return float(data["value"]), data["timestamp"]
    except Exception as e:
        print(f"Pegel fetch error {station_key}: {e}")
    return None, None


def load_pegel_state():
    try:
        if os.path.exists(PEGEL_STATE_FILE):
            with open(PEGEL_STATE_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return {"alarmed": {}, "confirm_counts": {}}


def save_pegel_state(state):
    with open(PEGEL_STATE_FILE, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def load_daily_state():
    try:
        if os.path.exists(PEGEL_DAILY_FILE):
            with open(PEGEL_DAILY_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return {"last_date": ""}


def save_daily_state(state):
    with open(PEGEL_DAILY_FILE, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def is_quiet_hours():
    h = datetime.now().hour
    # QUIET_HOUR_START=22, QUIET_HOUR_END=7 => spans midnight
    return h >= QUIET_HOUR_START or h < QUIET_HOUR_END


# ── TREND TRACKING ──

def load_history():
    try:
        if os.path.exists(PEGEL_HISTORY_FILE):
            with open(PEGEL_HISTORY_FILE) as f:
                return json.load(f)
    except Exception:
        pass
    return {"Hattingen": [], "Muelheim": []}


def save_history(history):
    with open(PEGEL_HISTORY_FILE, "w") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def record_pegel_history(key, val_cm):
    history = load_history()
    if key not in history:
        history[key] = []
    now = datetime.now()
    history[key].append({"ts": now.isoformat(), "val_cm": val_cm})
    cutoff = now - timedelta(hours=PEGEL_HISTORY_RETAIN_H)
    history[key] = [e for e in history[key] if datetime.fromisoformat(e["ts"]) > cutoff]
    save_history(history)


def get_pegel_trend(key, hours=1.0):
    history = load_history()
    entries = history.get(key, [])
    if len(entries) < 2:
        return None
    now = datetime.now()
    cutoff = now - timedelta(hours=hours + 0.1)
    window = [e for e in entries if datetime.fromisoformat(e["ts"]) >= cutoff]
    if len(window) < 2:
        return None
    oldest = window[0]
    newest = window[-1]
    dt_h = (datetime.fromisoformat(newest["ts"]) - datetime.fromisoformat(oldest["ts"])).total_seconds() / 3600
    if dt_h < 0.1:
        return None
    delta_cm = newest["val_cm"] - oldest["val_cm"]
    rate = delta_cm / dt_h
    if rate > 1:
        return f"\u2191 +{rate:.0f}cm/h"
    elif rate < -1:
        return f"\u2193 {rate:.0f}cm/h"
    else:
        return f"\u2192 \xb1{abs(rate):.0f}cm/h"

# ── END TREND TRACKING ──


def format_pegel_value(val, einheit):
    if einheit == "cm":
        return f"{val:.0f} cm"
    else:
        rel_cm = (val - 28.251) * 100
        return f"{rel_cm:.0f} cm (abs: {val:.2f}m \xfc.NHN)"


def check_pegel_alarms(send_channel_fn, send_room_fn):
    state = load_pegel_state()
    if "confirm_counts" not in state:
        state["confirm_counts"] = {}
    now = datetime.now()
    now_str = now.strftime("%H:%M")
    any_hw = False
    quiet = is_quiet_hours()

    for key, cfg in PEGEL_STATIONS.items():
        val, ts = fetch_pegel(key)
        if val is None:
            continue

        einheit = cfg["einheit"]
        schwellen = cfg["schwellen"]

        active_stufe = None
        for threshold, label in sorted(schwellen, reverse=True):
            if val >= threshold:
                active_stufe = (threshold, label)
                break

        confirm_key = f"{key}_confirm"
        alarm_key = f"{key}_{active_stufe[0] if active_stufe else 'none'}"

        if active_stufe:
            any_hw = True
            threshold, label = active_stufe
            is_attention_only = "AUFMERKSAMKEIT" in label

            # Bestätigungs-Counter
            prev = state["confirm_counts"].get(confirm_key, {"key": alarm_key, "count": 0})
            if prev.get("key") != alarm_key:
                prev = {"key": alarm_key, "count": 0}
            prev["count"] += 1
            state["confirm_counts"][confirm_key] = prev
            confirmed = prev["count"] >= CONFIRM_READINGS_REQUIRED

            # Ruhezeit: AUFMERKSAMKEIT nachts unterdrücken
            if quiet and is_attention_only:
                print(f"Pegel {key} {label} — Ruhezeit, kein Alarm")
                save_pegel_state(state)
                continue

            if not confirmed:
                print(f"Pegel {key} {label} @ {val} — Bestätigung {prev['count']}/{CONFIRM_READINGS_REQUIRED}")
                save_pegel_state(state)
                continue

            # Cooldown: AUFMERKSAMKEIT 12h, HW-Stufen 2h
            last_alarm = state["alarmed"].get(alarm_key, "")
            should_send = True
            if last_alarm:
                try:
                    last_dt = datetime.fromisoformat(last_alarm)
                    cooldown = 43200 if is_attention_only else 7200
                    if (now - last_dt).total_seconds() < cooldown:
                        should_send = False
                except Exception:
                    pass

            if should_send:
                val_str = format_pegel_value(val, einheit)
                msg = f"💧 RUHR-PEGEL {key.upper()} | {label} | {val_str} | {now_str} Uhr"
                send_channel_fn(msg)
                send_room_fn(msg)
                state["alarmed"][alarm_key] = now.isoformat()
                print(f"Pegel-Alarm gesendet: {key} {label} @ {val_str}")
        else:
            # Zurück zu Normal — State löschen
            for threshold, _ in schwellen:
                k = f"{key}_{threshold}"
                if k in state["alarmed"]:
                    del state["alarmed"][k]
            state["confirm_counts"].pop(confirm_key, None)

    save_pegel_state(state)
    return any_hw


def check_pegel_daily(send_channel_fn, send_room_fn):
    daily_state = load_daily_state()
    today = date.today().isoformat()
    hour = datetime.now().hour

    if daily_state.get("last_date") == today:
        return False
    if hour < 7 or hour > 9:
        return False

    parts = []
    for key in ["Hattingen", "Muelheim"]:
        val, ts = fetch_pegel(key)
        if val is not None:
            cfg = PEGEL_STATIONS[key]
            if cfg["einheit"] == "cm":
                parts.append(f"{key}: {val:.0f}cm")
            else:
                rel_cm = (val - 28.251) * 100
                parts.append(f"M\xfclheim: {rel_cm:.0f}cm")

    if parts:
        ts_str = datetime.now().strftime("%d.%m. %H:%M")
        msg = f"📊 Ruhr-Pegel {ts_str} | " + " | ".join(parts)
        send_channel_fn(msg)
        send_room_fn(msg)
        print(f"Pegel-Tagesbericht gesendet: {msg}")
        daily_state["last_date"] = today
        save_daily_state(daily_state)
        return True
    return False


# ── HA SENSOR PUSH ──
import urllib.request as _ur
import json as _json

HA_TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiI3NTBlMGFlZjU0Y2E0M2MzOGRhODAyZDQwYmQ0OTNmNSIsImlhdCI6MTc3NDIwNjQyMSwiZXhwIjoyMDg5NTY2NDIxfQ.n7hAuxVA9bz6WSkfJpkuDxLcJ2Mb5SAT7Sjb4xTN4JY"
HA_URL = "http://localhost:8123"


def push_pegel_to_ha():
    try:
        for key, cfg in PEGEL_STATIONS.items():
            val, ts = fetch_pegel(key)
            if val is None:
                continue
            einheit = cfg["einheit"]
            if einheit == "cm":
                rel_cm = int(val)
                abs_val = None
            else:
                rel_cm = int((val - 28.251) * 100)
                abs_val = f"{val:.2f}"
            record_pegel_history(key, float(rel_cm))
            trend = get_pegel_trend(key, hours=1.0)

            entity_id = f"sensor.pegel_{key.lower()}"
            attrs = {
                "unit_of_measurement": "cm",
                "friendly_name": f"Pegel {cfg['station']}",
                "icon": "mdi:waves" if key == "Muelheim" else "mdi:water",
                "station": cfg["station"],
                "timestamp": ts or datetime.now().isoformat()
            }
            if abs_val:
                attrs["absolut_mNN"] = abs_val
            if trend:
                attrs["trend_1h"] = trend
            for thr, lbl in cfg["schwellen"]:
                attrs[f"schwelle_{lbl.split()[0].lower()}"] = thr

            payload = _json.dumps({"state": str(rel_cm), "attributes": attrs}).encode()
            req = _ur.Request(
                f"{HA_URL}/api/states/{entity_id}",
                data=payload,
                headers={"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"},
                method="POST"
            )
            _ur.urlopen(req, timeout=5)
            print(f"HA sensor updated: {entity_id} = {rel_cm} cm")
    except Exception as e:
        print(f"HA push error: {e}")

# ── END HA SENSOR PUSH ──


def run_pegel_check(send_channel_fn, send_room_fn, test_mode=False):
    if test_mode:
        parts = []
        for key in ["Hattingen", "Muelheim"]:
            val, ts = fetch_pegel(key)
            if val is not None:
                cfg = PEGEL_STATIONS[key]
                if cfg["einheit"] == "cm":
                    parts.append(f"{key}: {val:.0f}cm")
                else:
                    rel_cm = (val - 28.251) * 100
                    parts.append(f"M\xfclheim: {rel_cm:.0f}cm")
        ts_str = datetime.now().strftime("%d.%m. %H:%M")
        msg = f"📊 Ruhr-Pegel TEST {ts_str} | " + " | ".join(parts)
        push_pegel_to_ha()
        send_channel_fn(msg)
        send_room_fn(msg)
        print(f"✅ Pegel-Test gesendet: {msg}")
        return

    push_pegel_to_ha()
    any_hw = check_pegel_alarms(send_channel_fn, send_room_fn)
    check_pegel_daily(send_channel_fn, send_room_fn)
