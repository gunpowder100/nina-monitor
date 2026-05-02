#!/usr/bin/env python3
"""
NINA-RUHRPOTT Monitor
Checks NINA warning API every 5 min and sends new warnings to MeshCore.
seen_warnings.json uses timestamped dict with 14-day TTL to prevent unbounded growth.
"""
import requests
import json
import time
import os
import sys
from datetime import datetime, timedelta

HA_URL        = "http://localhost:8123"
# Token aus zentraler Config laden
def _load_token():
    try:
        with open('/opt/nina/config.env') as f:
            for line in f:
                if line.startswith('HA_TOKEN='):
                    return line.strip().split('=', 1)[1]
    except Exception:
        pass
    return ''
HA_TOKEN      = _load_token()
CHANNEL_IDX   = 2          # NINA-RUHRPOTT
ROOM_PUBKEY   = "f3f4af"   # DE-NW-NINA-NOT Room
STATE_FILE    = "/opt/nina/seen_warnings.json"
NINA_BASE     = "https://warnung.bund.de/api31"
NINA_JSON     = "/config/www/nina_current.json"
SEEN_TTL_DAYS = 14          # Expire seen warning IDs after 14 days
RESEND_AFTER_HOURS = 1      # Resend still-active warnings once after 1 hour (max 2x total)
CONTENT_COOLDOWN_HOURS = 1  # Ignore same region+content within this window (blocks NINA re-issue spam)

REGIONS = {
    "Essen":          "051130000000",
    "Muelheim":       "051170000000",
    "Oberhausen":     "051190000000",
    "Duisburg":       "051120000000",
    "Kreis Mettmann": "051580000000",
    "Velbert":        "051580056000",
    "Duesseldorf":    "051110000000",
    "Dortmund":       "059130000000",
        'Castrop-Rauxel': '055620000000',
}

REGION_ENTITY = {
    "Essen":          "input_text.nina_warn_ess",
    "Muelheim":       "input_text.nina_warn_mue",
    "Oberhausen":     "input_text.nina_warn_obe",
    "Duisburg":       "input_text.nina_warn_dui",
    "Kreis Mettmann": "input_text.nina_warn_met",
    "Velbert":        "input_text.nina_warn_met",
    "Duesseldorf":    "input_text.nina_warn_ddf",
    "Dortmund":       "input_text.nina_warn_dtm",
        'Castrop-Rauxel': 'input_text.nina_warn_crp',
}

SEVERITY = {
    "Minor":    "GERING",
    "Moderate": "MITTEL",
    "Severe":   "HOCH",
    "Extreme":  "EXTREM",
    "Unknown":  "UNBEKANNT",
}

SEVERITY_EMOJI = {
    "Minor":    "🟢",
    "Moderate": "🟡",
    "Severe":   "🟠",
    "Extreme":  "🔴",
    "Unknown":  "⚪",
}

def add_emojis_to_message(headline, severity):
    emojis = [SEVERITY_EMOJI.get(severity, "⚪")]
    headline_lower = headline.lower()
    if "rauch" in headline_lower or "rauchgas" in headline_lower:
        emojis.append("💨")
    if "feuer" in headline_lower:
        emojis.append("🔥")
    if "wasser" in headline_lower or "hochwasser" in headline_lower or "überschwemmung" in headline_lower:
        emojis.append("💧")
    if "sturm" in headline_lower or "wind" in headline_lower or "orkan" in headline_lower:
        emojis.append("💨🌀")
    if "unwetter" in headline_lower:
        emojis.append("⛈️")
    if "gewitter" in headline_lower:
        emojis.append("⚡")
    if "chemie" in headline_lower or "gift" in headline_lower:
        emojis.append("☣️")
    if "atom" in headline_lower or "strahlung" in headline_lower:
        emojis.append("☢️")
    if "entwarnung" in headline_lower:
        emojis.append("✅")
    if "test" in headline_lower:
        emojis.append("🧪")
    if any(word in headline_lower for word in ["warnung", "alarm", "gefahr"]):
        if "🔴" not in emojis and "🟠" not in emojis:
            emojis.append("⚠️")
    unique_emojis = []
    for emoji in emojis:
        if emoji not in unique_emojis:
            unique_emojis.append(emoji)
    return " ".join(unique_emojis) + " "

HEADERS = {
    "Authorization": f"Bearer {HA_TOKEN}",
    "Content-Type": "application/json"
}


# ---- Ruhr-Pegel Modul ----
try:
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location('pegel_module', '/opt/nina/pegel_module.py')
    pegel_mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(pegel_mod)
    print('Pegel-Modul geladen')
except Exception as _pe:
    print(f'Pegel-Modul Ladefehler: {_pe}')
    pegel_mod = None

try:
    import importlib.util as _ilu2
    _spec2 = _ilu2.spec_from_file_location('pegel_wsw_rlk', '/opt/nina/pegel_wsw_rlk.py')
    pegel_wsw_rlk = _ilu2.module_from_spec(_spec2)
    _spec2.loader.exec_module(pegel_wsw_rlk)
    print('WSW-RLK Pegel-Modul geladen')
except Exception as _pe2:
    print(f'WSW-RLK Modul Ladefehler: {_pe2}')
    pegel_wsw_rlk = None

try:
    import importlib.util as _ilu3
    _spec3 = _ilu3.spec_from_file_location("pegel_wsw_wupper", "/opt/nina/pegel_wsw_wupper.py")
    pegel_wsw_wupper = _ilu3.module_from_spec(_spec3)
    _spec3.loader.exec_module(pegel_wsw_wupper)
    print("WSW-Wupper Pegel-Modul geladen")
except Exception as _pe3:
    print(f"WSW-Wupper Modul Ladefehler: {_pe3}")
    pegel_wsw_wupper = None

TEST_WARNING = {
    "id": "NINA-TEST-001",
    "region": "Essen",
    "severity": "Severe",
    "headline": "🧪 NINA Testwarnung – Bitte ignorieren (Systemtest)",
    "type": "Test",
    "sent": datetime.now().isoformat(),
}


def load_seen():
    """Load seen warnings dict. Supports both old list format and new dict format.
    Returns dict of {warning_id: iso_timestamp}.
    Auto-expires entries older than SEEN_TTL_DAYS to prevent unbounded growth.
    """
    seen = {}
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                data = json.load(f)
            if isinstance(data, list):
                # Migrate from old flat list format
                now_iso = datetime.now().isoformat()
                seen = {wid: now_iso for wid in data}
                print(f"Migrated {len(seen)} seen_warnings entries to timestamped format")
            elif isinstance(data, dict):
                seen = data
        except Exception as e:
            print(f"seen_warnings load error: {e}")
    # Expire old entries (TTL cleanup)
    cutoff = datetime.now() - timedelta(days=SEEN_TTL_DAYS)
    expired = []
    for wid, entry in list(seen.items()):
        try:
            if isinstance(entry, dict):
                ts_str = (entry.get("first_ts") or
                          entry.get("first_seen") or
                          entry.get("first_sent"))
                if ts_str is None:
                    continue  # no timestamp → keep (don't expire)
            else:
                ts_str = entry
            if datetime.fromisoformat(ts_str) < cutoff:
                expired.append(wid)
        except Exception:
            pass  # parse error → keep (don't expire bad entries)
    for wid in expired:
        del seen[wid]
    if expired:
        print(f"Expired {len(expired)} stale seen_warning entries (>{SEEN_TTL_DAYS}d old)")
    return seen


def save_seen(seen):
    with open(STATE_FILE, "w") as f:
        json.dump(seen, f, ensure_ascii=False, indent=2)


def fetch_warnings(ars):
    try:
        r = requests.get(f"{NINA_BASE}/dashboard/{ars}.json", timeout=10)
        return r.json() if r.ok else []
    except Exception as e:
        print(f"Fetch error {ars}: {e}")
        return []


def send_channel(msg):
    try:
        r = requests.post(
            f"{HA_URL}/api/services/meshcore/send_channel_message",
            headers=HEADERS,
            json={"channel_idx": CHANNEL_IDX, "message": msg},
            timeout=10
        )
        print(f"Channel [{r.status_code}]: {msg[:80]}")
    except Exception as e:
        print(f"Channel error: {e}")


def send_room(msg):
    try:
        r = requests.post(
            f"{HA_URL}/api/services/meshcore/send_message",
            headers=HEADERS,
            json={"pubkey_prefix": ROOM_PUBKEY, "message": msg},
            timeout=10
        )
        print(f"Room [{r.status_code}]: {msg[:80]}")
    except Exception as e:
        print(f"Room error: {e}")


def update_city_text(region, text):
    entity = REGION_ENTITY.get(region)
    if not entity:
        return
    try:
        requests.post(
            f"{HA_URL}/api/services/input_text/set_value",
            headers=HEADERS,
            json={"entity_id": entity, "value": text[:255]},
            timeout=10
        )
    except Exception as e:
        print(f"City text error {region}: {e}")


def update_epaper_nina_block(all_warnings):
    """Update the NINA block on the ePaper display (max 2 warnings)."""
    if all_warnings:
        lines = []
        for w in all_warnings[:2]:
            sev_emoji = SEVERITY_EMOJI.get(w.get("severity", "Unknown"), "⚪")
            headline = w.get("headline", "Warnung")[:60]
            region = w.get("region", "")
            lines.append(f"{sev_emoji} [{region}] {headline}")
        msg1 = lines[0] if len(lines) > 0 else "Keine Warnung"
        msg2 = lines[1] if len(lines) > 1 else ""
    else:
        msg1 = "✅ Keine aktiven Warnungen"
        msg2 = ""

    ts = datetime.now().strftime("%d.%m. %H:%M")
    header = f"NINA Ruhrpott [{ts}]"

    try:
        for entity, value in [
            ("input_text.meshcore_msg_public_1", header[:255]),
            ("input_text.meshcore_msg_public_2", msg1[:255]),
            ("input_text.meshcore_msg_public_3", msg2[:255]),
        ]:
            requests.post(
                f"{HA_URL}/api/states/{entity}",
                headers=HEADERS,
                json={"state": value, "attributes": {"friendly_name": entity.split(".")[-1]}},
                timeout=10
            )
        print(f"ePaper NINA block updated: {msg1[:60]}")
    except Exception as e:
        print(f"ePaper update error: {e}")


def update_ha_sensor(all_warnings):
    count = len(all_warnings)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        requests.post(
            f"{HA_URL}/api/services/input_text/set_value",
            headers=HEADERS,
            json={"entity_id": "input_text.nina_active_warnings", "value": str(count)},
            timeout=10
        )
        requests.post(
            f"{HA_URL}/api/services/input_datetime/set_datetime",
            headers=HEADERS,
            json={"entity_id": "input_datetime.nina_last_update",
                  "datetime": now_str},
            timeout=10
        )
        # Full timestamp as virtual state (no HA config entry needed)
        requests.post(
            f"{HA_URL}/api/states/sensor.nina_last_check_time",
            headers=HEADERS,
            json={"state": datetime.now().strftime("%d.%m.%Y %H:%M"),
                  "attributes": {"friendly_name": "NINA Last Check", "icon": "mdi:clock-check"}},
            timeout=10
        )
        print(f"HA sensor updated: {count} warnings @ {now_str}")
    except Exception as e:
        print(f"HA sensor update error: {e}")



def _make_content_key(region, headline):
    """Content-based dedup key: region + normalized headline."""
    norm = headline.strip().upper()[:60]
    for prefix in ["AMTLICHE WARNUNG VOR ", "AUFHEBUNG DER WARNUNG VOR ",
                   "AMTLICHE UNWETTERWARNUNG VOR ", "WARNUNG VOR "]:
        if norm.startswith(prefix):
            norm = norm[len(prefix):]
            break
    return f"CONTENT:{region}:{norm}"


def _content_entry(state, ckey):
    """Get content entry as dict from a state dict, or empty dict."""
    entry = state.get(ckey, {})
    if isinstance(entry, dict):
        return entry
    # Legacy string → treat as sent once at that time
    return {"first_sent": entry, "send_count": 1}


def should_send_warning(seen, wid, region, headline, current_cycle=None):
    """Content-key based send decision.
    Checks current_cycle (within-run dedup) first, then persisted seen state.
    - Never sent:    send (send_count == 0 / no entry)
    - Sent once:     send again only after RESEND_AFTER_HOURS (1h reminder)
    - Sent twice+:   never again (until TTL expiry)
    Blocks NINA re-issues with new IDs for the same region/headline.
    """
    ckey = _make_content_key(region, headline)
    now = datetime.now()

    # 1. Within-cycle check: if we already sent this content THIS run, block it.
    if current_cycle is not None:
        cy_entry = _content_entry(current_cycle, ckey)
        if cy_entry.get("send_count", 0) >= 1:
            return False  # Already sent in this cycle

    # 2. Persisted state check
    entry = _content_entry(seen, ckey)
    send_count = entry.get("send_count", 0)
    if send_count == 0:
        return True   # Never sent before
    if send_count >= 2:
        return False  # Already sent initial + 1h reminder

    # send_count == 1 → allow resend only after RESEND_AFTER_HOURS
    first_sent = entry.get("first_sent") or entry.get("first_ts")
    if not first_sent:
        return False
    try:
        age = (now - datetime.fromisoformat(first_sent)).total_seconds()
        return age >= RESEND_AFTER_HOURS * 3600
    except Exception:
        return False


def record_content(new_seen, region, headline, sent=True):
    """Update content-key entry. Always called to register content proactively."""
    ckey = _make_content_key(region, headline)
    now_iso = datetime.now().isoformat()
    existing = _content_entry(new_seen, ckey) if ckey in new_seen else {}
    if not existing:
        new_seen[ckey] = {
            "first_ts": now_iso,        # for TTL cleanup compatibility
            "first_seen": now_iso,
            "first_sent": now_iso if sent else None,
            "send_count": 1 if sent else 0,
        }
    elif sent:
        updated = dict(existing)
        updated["send_count"] = existing.get("send_count", 0) + 1
        if not updated.get("first_sent"):
            updated["first_sent"] = now_iso
        new_seen[ckey] = updated
    # not sent + already exists → leave unchanged (preserve timing)


def record_seen(new_seen, wid, region="", headline=""):
    """Record wid as seen + update content key after sending."""
    now_iso = datetime.now().isoformat()
    if wid not in new_seen:
        new_seen[wid] = {"first_ts": now_iso, "send_count": 1}
    else:
        entry = new_seen[wid]
        if isinstance(entry, dict):
            entry["send_count"] = entry.get("send_count", 1) + 1
        else:
            new_seen[wid] = {"first_ts": entry, "send_count": 2}
    if region and headline:
        record_content(new_seen, region, headline, sent=True)

def check(test_mode=False):
    seen = load_seen()
    new_seen = dict(seen)
    all_warnings = []

    if test_mode:
        print("=== TEST MODE ===")
        w = TEST_WARNING.copy()
        w["sent"] = datetime.now().isoformat()
        sev_de = SEVERITY.get(w["severity"], w["severity"])
        emojis = add_emojis_to_message(w["headline"], w["severity"])
        msg = emojis + "[NINA/" + w["region"] + "] " + sev_de + ": " + w["headline"][:80]
        send_channel(msg)
        send_room(msg)
        all_warnings = [w]
        with open(NINA_JSON, "w") as f:
            json.dump(all_warnings, f, ensure_ascii=False, indent=2)
        update_ha_sensor(all_warnings)
        update_epaper_nina_block(all_warnings)
        print("✅ Test alert sent to Channel " + str(CHANNEL_IDX) + " + Room " + ROOM_PUBKEY)
        # Pegel-Test
        if pegel_mod:
            pegel_mod.run_pegel_check(send_channel, send_room, test_mode=True)
        return

    # Reset all city texts at start of each check cycle
    for r in list(REGION_ENTITY.keys()):
        update_city_text(r, "Keine Warnung")

    region_headlines = {}

    seen_ars = set()
    for region, ars in REGIONS.items():
        if ars in seen_ars:
            continue
        seen_ars.add(ars)
        warnings = fetch_warnings(ars)
        for w in warnings:
            wid = w.get("id", "")
            if not wid:
                continue
            payload = w.get("payload", {}).get("data", {})
            severity = payload.get("severity", "Unknown")
            headline = (payload.get("headline", "") or
                        w.get("i18nTitle", {}).get("de", "Warnung"))
            msgtype = payload.get("msgType", "")
            sent = w.get("sent", "")

            all_warnings.append({
                "id": wid, "region": region,
                "severity": severity, "headline": headline,
                "type": msgtype, "sent": sent,
            })
            if region not in region_headlines:
                sev_de2 = SEVERITY.get(severity, severity)
                ts = datetime.now().strftime("%d.%m. %H:%M")
                region_headlines[region] = "[" + ts + "] " + sev_de2 + ": " + headline[:180]
                update_city_text(region, region_headlines[region])

            # Always register content (proactive dedup for NINA re-issue IDs)
            record_content(new_seen, region, headline, sent=False)
            if should_send_warning(seen, wid, region, headline, current_cycle=new_seen):
                sev_de = SEVERITY.get(severity, severity)
                emojis = add_emojis_to_message(headline, severity)
                msg = emojis + "[NINA/" + region + "] " + sev_de + ": " + headline[:80]
                send_channel(msg)
                send_room(msg)
                record_seen(new_seen, wid, region, headline)

    with open(NINA_JSON, "w") as f:
        json.dump(all_warnings, f, ensure_ascii=False, indent=2)

    update_ha_sensor(all_warnings)
    update_epaper_nina_block(all_warnings)
    save_seen(new_seen)
    ts = datetime.now().strftime("%H:%M:%S")
    new_count = sum(1 for wid in new_seen if wid not in seen)
    print(f"{ts} - {len(all_warnings)} Warnungen, {new_count} neu | seen_db: {len(new_seen)} IDs")
    # Ruhr-Pegel Check
    if pegel_mod:
        try:
            pegel_mod.run_pegel_check(send_channel, send_room)
        except Exception as e:
            print(f"Pegel-Check Fehler: {e}")

# =============================================================================
# RHEINLAND ERWEITERUNG — Bonn + Rhein-Sieg-Kreis
# Hinzugefügt: 2026-05-01 — meshrheinland.de Anfrage
# Kanal 3 = #bonn (Stadtkreis Bonn)
# Kanal 4 = #rhein-sieg (Rhein-Sieg-Kreis inkl. Städte)
# =============================================================================

REGIONS_BONN = {
    "Bonn": "053140000000",
}

REGIONS_RHEIN_SIEG = {
    # Kreis-Ebene (fängt kreisweite Warnungen)
    "Rhein-Sieg-Kreis": "053820000000",
    # Einzelne Städte / Gemeinden (Stadtebene)
    "Siegburg":              "053820068000",
    "Sankt Augustin":        "053820064000",
    "Troisdorf":             "053820076000",
    "Hennef":                "053820020000",
    "Niederkassel":          "053820044000",
    "Königswinter":          "053820024000",
    "Bad Honnef":            "053820008000",
    "Lohmar":                "053820028000",
    "Bornheim":              "053820012000",
    "Rheinbach":             "053820052000",
    "Meckenheim":            "053820032000",
    "Alfter":                "053820004000",
    "Swisttal":              "053820072000",
    "Wachtberg":             "053820080000",
    "Eitorf":                "053820016000",
    "Windeck":               "053820084000",
    "Much":                  "053820036000",
    "Ruppichteroth":         "053820060000",
    "Neunkirchen-Seelscheid":"053820040000",
    "Overath":               "053820048000",
    "Rösrath":               "053820056000",
}
REGIONS_POTT = {
    # Kernstädte Ruhrgebiet
    "Essen":                "051130000000",
    "Bochum":               "059110000000",
    "Dortmund":             "059130000000",
    "Duisburg":             "051120000000",
    "Gelsenkirchen":        "055130000000",
    "Herne":                "059160000000",
    "Oberhausen":           "051190000000",
    "Muelheim":             "051170000000",
    "Bottrop":              "055120000000",
    "Hagen":                "059140000000",
    "Hamm":                 "059150000000",
    # Kreise
    "Kreis Recklinghausen": "055620000000",
    "Kreis Unna":           "059780000000",
    "Ennepe-Ruhr-Kreis":    "059540000000",
    "Kreis Wesel":          "051700000000",
    "Kreis Mettmann":       "051580000000",
    "Duesseldorf":          "051110000000",
}

REGIONS_WESTERWALD = {
    # Rheinland-Pfalz
    "Westerwaldkreis":  "071430000000",
    "Altenkirchen":     "071320000000",
    "Neuwied":          "071380000000",
    "Rhein-Lahn-Kreis": "071410000000",
}

REGIONS_RLK = {
    "Rhein-Lahn-Kreis": "071410000000",
}

REGIONS_BGL = {
    # Kreisfreie Städte Bergisches Land
    "Wuppertal":                  "051240000000",
    "Remscheid":                  "051200000000",
    "Solingen":                   "051220000000",
    # Kreise
    "Oberbergischer Kreis":       "053740000000",
    "Rheinisch-Bergischer Kreis": "053780000000",
    # Angrenzend
    "Leverkusen":                 "053160000000",
}

RHEINLAND_CHANNELS = [
    {
        "name":       "de-nw-nina-bn",
        "channel_idx": 3,
        "state_file": "/opt/nina/seen_warnings_de_nw_nina_bn.json",
        "regions":    REGIONS_BONN,
    },
    {
        "name":       "de-nw-nina-rsk",
        "channel_idx": 4,
        "state_file": "/opt/nina/seen_warnings_de_nw_nina_rsk.json",
        "regions":    REGIONS_RHEIN_SIEG,
    },
    {
        "name":       "de-nw-nina-pott",
        "channel_idx": 5,
        "state_file": "/opt/nina/seen_warnings_de_nw_nina_pott.json",
        "regions":    REGIONS_POTT,
    },
    {
        "name":       "de-rp-nina-ww",
        "channel_idx": 6,
        "state_file": "/opt/nina/seen_warnings_de_rp_nina_ww.json",
        "regions":    REGIONS_WESTERWALD,
    },
    {
        "name":       "de-rp-nina-rlk",
        "channel_idx": 7,
        "state_file": "/opt/nina/seen_warnings_de_rp_nina_rlk.json",
        "regions":    REGIONS_RLK,
    },
    {
        "name":       "de-nw-nina-bgl",
        "channel_idx": 9,
        "state_file": "/opt/nina/seen_warnings_de_nw_nina_bgl.json",
        "regions":    REGIONS_BGL,
    },
]


def load_seen_file(path):
    """load_seen() variant for arbitrary state file path."""
    seen = {}
    if os.path.exists(path):
        try:
            with open(path) as f:
                data = json.load(f)
            if isinstance(data, list):
                now_iso = datetime.now().isoformat()
                seen = {wid: now_iso for wid in data}
            elif isinstance(data, dict):
                seen = data
        except Exception as e:
            print(f"load_seen_file({path}) error: {e}")
    cutoff = datetime.now() - timedelta(days=SEEN_TTL_DAYS)
    expired = [wid for wid, ts in list(seen.items())
               if _ts_expired(ts, cutoff)]
    for wid in expired:
        del seen[wid]
    return seen


def _ts_expired(entry, cutoff):
    try:
        if isinstance(entry, dict):
            ts_str = (entry.get("first_ts") or
                      entry.get("first_seen") or
                      entry.get("first_sent"))
            if ts_str is None:
                return False  # no timestamp → keep
        else:
            ts_str = entry
        return datetime.fromisoformat(ts_str) < cutoff
    except Exception:
        return False  # parse error → keep


def save_seen_file(path, seen):
    with open(path, "w") as f:
        json.dump(seen, f, ensure_ascii=False, indent=2)


def send_to_channel(channel_idx, msg):
    """Generic channel sender — beliebiger channel_idx."""
    try:
        r = requests.post(
            f"{HA_URL}/api/services/meshcore/send_channel_message",
            headers=HEADERS,
            json={"channel_idx": channel_idx, "message": msg},
            timeout=10
        )
        print(f"Ch{channel_idx} [{r.status_code}]: {msg[:80]}")
    except Exception as e:
        print(f"Ch{channel_idx} error: {e}")


def check_rheinland_channel(cfg, test_mode=False):
    """
    Prüft NINA für einen Rheinland-Kanal (Bonn oder Rhein-Sieg).
    Unabhängig vom Ruhrpott-Check — eigene seen-DB, eigener Channel.
    """
    name        = cfg["name"]
    channel_idx = cfg["channel_idx"]
    state_file  = cfg["state_file"]
    regions     = cfg["regions"]

    if test_mode:
        sev_de = SEVERITY.get("Severe", "HOCH")
        emojis = add_emojis_to_message("🧪 NINA Testwarnung – Bitte ignorieren", "Severe")
        msg = emojis + f"[NINA/#{name}] {sev_de}: 🧪 NINA Testwarnung – Bitte ignorieren"
        send_to_channel(channel_idx, msg)
        print(f"✅ Test-Alert gesendet → #{name} (ch{channel_idx})")
        return

    seen     = load_seen_file(state_file)
    new_seen = dict(seen)
    seen_ars = set()

    for region, ars in regions.items():
        if ars in seen_ars:
            continue
        seen_ars.add(ars)

        warnings = fetch_warnings(ars)
        for w in warnings:
            wid = w.get("id", "")
            if not wid:
                continue
            payload  = w.get("payload", {}).get("data", {})
            severity = payload.get("severity", "Unknown")
            headline = (payload.get("headline", "") or
                        w.get("i18nTitle", {}).get("de", "Warnung"))

            # Always register content (proactive dedup for NINA re-issue IDs)
            record_content(new_seen, region, headline, sent=False)
            if should_send_warning(seen, wid, region, headline, current_cycle=new_seen):
                sev_de = SEVERITY.get(severity, severity)
                emojis = add_emojis_to_message(headline, severity)
                msg = emojis + "[NINA/" + region + "] " + sev_de + ": " + headline[:80]
                send_to_channel(channel_idx, msg)
                record_seen(new_seen, wid, region, headline)

    save_seen_file(state_file, new_seen)
    new_count = sum(1 for wid in new_seen if wid not in seen)
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"{ts} #{name} (ch{channel_idx}): {new_count} neue Warnungen | seen: {len(new_seen)}")


if __name__ == "__main__":
    test_mode = "--test" in sys.argv

    if test_mode:
        # Ruhrpott Test (bestehend)
        check(test_mode=True)
        # Rheinland Kanal-Tests
        for cfg in RHEINLAND_CHANNELS:
            check_rheinland_channel(cfg, test_mode=True)
        # WSW Pegel RLK Test
        if pegel_wsw_rlk:
            pegel_wsw_rlk.run_wsw_rlk(send_to_channel, test_mode=True)
        # WSW Pegel Wupper/BGL Test
        if pegel_wsw_wupper:
            pegel_wsw_wupper.run_wsw_wupper(send_to_channel, test_mode=True)
        sys.exit(0)

    print("NINA Monitor gestartet — ch2:POTT + ch3:BN + ch4:RSK + ch5:POTT + ch6:WW + ch7:RLK + ch8:WSW-RLK + ch9:BGL-NINA + ch10:WSW-Wupper")
    while True:
        # Ruhrpott (bestehend — unverändert)
        check()
        # Rheinland NINA Kanäle
        for cfg in RHEINLAND_CHANNELS:
            check_rheinland_channel(cfg)
        # WSW Pegel RLK
        if pegel_wsw_rlk:
            try:
                pegel_wsw_rlk.run_wsw_rlk(send_to_channel)
            except Exception as e:
                print(f'WSW-RLK Fehler: {e}')
        # WSW Pegel Wupper/BGL
        if pegel_wsw_wupper:
            try:
                pegel_wsw_wupper.run_wsw_wupper(send_to_channel)
            except Exception as e:
                print(f'WSW-Wupper Fehler: {e}')
        time.sleep(300)
