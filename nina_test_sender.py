#!/usr/bin/env python3
"""
Sendet echte DWD-Warnungen als TEST in #de-nw-nina-bn + #de-nw-nina-rsk
Chunks bei langen Nachrichten mit [TEST 1/3], [TEST 2/3] etc.
"""
import requests, json, time, sys
from datetime import datetime

HA_URL   = "http://localhost:8123"
CHANNELS = [3, 4]
MAX_CHARS = 190  # MeshCore Chunk-Größe (inkl. Prefix-Reserve)

def load_token():
    with open('/opt/nina/config.env') as f:
        for line in f:
            if line.startswith('HA_TOKEN='):
                return line.strip().split('=', 1)[1]
    return ''

HA_TOKEN = load_token()
HEADERS  = {"Authorization": f"Bearer {HA_TOKEN}", "Content-Type": "application/json"}

SEV_MAP = {
    1: "🟢", 2: "🟡", 3: "🟠", 4: "🔴", 5: "🟡",
}

def send_channel(idx, msg):
    r = requests.post(f"{HA_URL}/api/services/meshcore/send_channel_message",
        headers=HEADERS, json={"channel_idx": idx, "message": msg}, timeout=10)
    print(f"  Ch{idx} [{r.status_code}]: {msg[:100]}")

def send_chunked(idx, full_text):
    """Teilt Text in Chunks, jeder mit [TEST n/total] Prefix"""
    # Berechne Chunks ohne Prefix zuerst
    # Prefix-Länge z.B. "[TEST 1/3] " = 11 Zeichen
    # Reserve 12 Zeichen für Prefix
    chunk_size = MAX_CHARS - 12

    words = full_text.split(' ')
    parts, current = [], ""
    for word in words:
        if len(current) + len(word) + 1 > chunk_size:
            if current:
                parts.append(current.strip())
            current = word
        else:
            current += (" " if current else "") + word
    if current:
        parts.append(current.strip())

    total = len(parts)
    for i, part in enumerate(parts, 1):
        msg = f"[TEST {i}/{total}] {part}"
        send_channel(idx, msg)
        if i < total:
            time.sleep(1.5)

def fetch_dwd():
    r = requests.get('https://www.dwd.de/DWD/warnungen/warnapp/json/warnings.json',
        timeout=10, headers={'User-Agent': 'Mozilla/5.0'})
    text = r.text
    if text.startswith('warnWetter.loadWarnings('):
        text = text[len('warnWetter.loadWarnings('):-2]
    d = json.loads(text)
    msgs = []
    for _, wlist in d.get('warnings', {}).items():
        msgs.extend(wlist)
    for _, wlist in d.get('vorabInformation', {}).items():
        msgs.extend(wlist)
    return msgs

warnings = fetch_dwd()
if not warnings:
    print("Keine DWD-Warnungen aktiv.")
    sys.exit(0)

# Rotierend per Stunde
hour = datetime.now().hour
w = warnings[hour % len(warnings)]

region   = w.get('regionName', 'Unbekannt')
event    = w.get('event', '')
headline = w.get('headline', '')
desc     = w.get('description', '').strip()
instr    = w.get('instruction', '').strip()
sev_type = w.get('type', 5)
emoji    = SEV_MAP.get(sev_type, "⚪")
ts       = datetime.now().strftime("%d.%m.%Y %H:%M")

# Volltext für Chunk-Test: Headline + Beschreibung + Anweisung
parts = [f"{emoji} [DWD/{region}] {headline}"]
if desc:
    parts.append(desc)
if instr:
    parts.append(f"Hinweis: {instr}")
parts.append(f"Stand: {ts}")

full_text = " | ".join(parts)

print(f"\n=== DWD TEST {ts} ===")
print(f"Volltext ({len(full_text)} Zeichen): {full_text}")

for idx in CHANNELS:
    print(f"\n-- Channel {idx} --")
    send_chunked(idx, full_text)

print("\n✅ Fertig")
