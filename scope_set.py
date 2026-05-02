import requests, subprocess
token = open('/opt/nina/config.env').read()
token = [l for l in token.splitlines() if l.startswith('HA_TOKEN=')][0].split('=',1)[1]
headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
url = "http://localhost:8123/api/services/meshcore/execute_command"

for cmd in ["set_scope global", "set_scope 255", "set_scope flood", "set_pubchan_scope global"]:
    r = requests.post(url, headers=headers, json={"command": cmd}, timeout=5)
    print(f"[{cmd}]: {r.status_code} {r.text[:80]}")
