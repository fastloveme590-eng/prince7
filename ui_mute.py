#!/usr/bin/env python3
import json, os, re, sys, time
from pathlib import Path

MAPS = {
    "prince": {
        "1": ("/tmp/prince_browser_cmd_1.json", "/tmp/prince_browser_res_1.json"),
        "2": ("/tmp/prince_browser_cmd_2.json", "/tmp/prince_browser_res_2.json"),
        "3": ("/tmp/prince_browser_cmd_3.json", "/tmp/prince_browser_res_3.json"),
        "4": ("/tmp/prince_browser_cmd_4.json", "/tmp/prince_browser_res_4.json"),
        "5": ("/tmp/prince_browser_cmd_5.json", "/tmp/prince_browser_res_5.json"),
    },
    "siyam": {
        "1": ("/tmp/siyam_browser_cmd.json", "/tmp/siyam_browser_res.json"),
        "2": ("/tmp/siyam_browser_cmd_2.json", "/tmp/siyam_browser_res_2.json"),
        "3": ("/tmp/siyam_browser_cmd_3.json", "/tmp/siyam_browser_res_3.json"),
        "4": ("/tmp/siyam_browser_cmd_4.json", "/tmp/siyam_browser_res_4.json"),
        "5": ("/tmp/siyam_browser_cmd_5.json", "/tmp/siyam_browser_res_5.json"),
    },
}

def send_ui_mute(bot, sid, want, timeout=8.0):
    cmd_f, res_f = MAPS[bot][sid]
    cid = f"uim_{bot}_{sid}_{int(time.time()*1000)}_{os.getpid()}"
    tmp = cmd_f + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"id": cid, "action": "ui_mute", "want": want, "ts": time.time()}, f)
    os.replace(tmp, cmd_f)
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(0.25)
        try:
            if os.path.exists(res_f):
                d = json.loads(Path(res_f).read_text(encoding="utf-8"))
                if d.get("id") == cid:
                    return d
        except Exception:
            pass
    return {"ok": False, "reason": "timeout"}

def parse_ids(tokens):
    ids = []
    for t in tokens:
        for p in re.split(r"[,\s]+", t.strip()):
            if not p:
                continue
            if p.lower() in ("all", "*"):
                return ["1", "2", "3", "4", "5"]
            if p in ("1", "2", "3", "4", "5") and p not in ids:
                ids.append(p)
    return ids

def main():
    if len(sys.argv) < 3:
        print("Usage: ui_mute.py <prince|siyam> <mute|unmute|status> [ids]")
        sys.exit(1)
    bot = sys.argv[1].lower()
    want = sys.argv[2].lower()
    if bot not in MAPS or want not in ("mute", "unmute", "status"):
        print("Invalid bot or action")
        sys.exit(1)
    ids = parse_ids(sys.argv[3:]) or (["1", "2", "3", "4", "5"] if want == "status" else [])
    if not ids:
        print("Invalid ID (use 1-5 or all)")
        sys.exit(1)
    ok_ids, fail_msgs = [], []
    for sid in ids:
        r = send_ui_mute(bot, sid, want)
        if want == "status":
            print(f"ID {sid}: {r}")
        elif r.get("ok"):
            ok_ids.append(sid)
        else:
            fail_msgs.append(f"ID {sid}: {r.get('reason', r)}")
    if want == "mute":
        if ok_ids:
            print(f"Mute successful ({','.join(ok_ids)}) .....☠️🚩")
        if fail_msgs:
            print("Failed: " + " | ".join(fail_msgs))
    elif want == "unmute":
        if ok_ids:
            print(f"Unmute success ({','.join(ok_ids)}) 👀🍷🚩")
        if fail_msgs:
            print("Failed: " + " | ".join(fail_msgs))

if __name__ == "__main__":
    main()
