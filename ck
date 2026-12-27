#!/usr/bin/env python3
import os, re, time, subprocess

def read_cpu():
    with open("/proc/stat") as f:
        vals = [int(x) for x in f.readline().split()[1:]]
    idle = vals[3] + vals[4]
    total = sum(vals)
    return idle, total

i1, t1 = read_cpu()
time.sleep(0.35)
i2, t2 = read_cpu()
cpu_used = 100.0 * (1 - (i2 - i1) / max(t2 - t1, 1))
cpu_free = max(0.0, 100.0 - cpu_used)
cores = os.cpu_count() or 1
l1, l5, l15 = os.getloadavg()

mem = {}
with open("/proc/meminfo") as f:
    for line in f:
        k, v = line.split(":", 1)
        mem[k.strip()] = int(v.strip().split()[0]) / 1024  # MB

def fmt_gb(mb):
    return f"{mb/1024:.2f} GB" if mb >= 1024 else f"{mb:.0f} MB"

mt = mem.get("MemTotal", 0)
ma = mem.get("MemAvailable", 0)
mu = mt - ma
st = mem.get("SwapTotal", 0)
sf = mem.get("SwapFree", 0)
su = st - sf

print("=" * 46)
print("          VPS CPU & RAM STATUS")
print("=" * 46)
print(f"CPU Core : {cores} Core  | Load: {l1:.2f} / {l5:.2f}")
print(f"CPU Use  : {cpu_used:.1f}%  | Baki: {cpu_free:.1f}%")
print("-" * 46)
print(f"RAM Total: {fmt_gb(mt)}")
print(f"RAM Use  : {fmt_gb(mu)} ({(mu/mt*100):.1f}%)")
print(f"RAM Baki : {fmt_gb(ma)} ({(ma/mt*100):.1f}%)")
print(f"Swap Use : {fmt_gb(su)} / {fmt_gb(st)} (Baki: {fmt_gb(sf)})")
print("=" * 46)
print(f"{'PROCESS / PROFILE':<26} {'CPU':>6} {'RAM':>8}")
print("-" * 46)

out = subprocess.check_output(
    ["ps", "-eo", "pid,%cpu,%mem,rss,comm,args", "--sort=-%cpu"],
    text=True
).splitlines()[1:]

count = 0
for line in out:
    parts = line.split(None, 5)
    if len(parts) < 6:
        continue
    pid, cpu, pmem, rss, comm, args = parts
    if comm in ("ps",) or "usr/local/bin/ck" in args:
        continue
    m = re.search(r"--user-data-dir=[^ ]+/([^/ ]+)", args)
    if m:
        name = m.group(1)
    elif "messenger_call_audio" in args:
        m2 = re.search(r"(messenger_call_audio\d*\.py)", args)
        name = m2.group(1) if m2 else comm
    elif "playwright/driver" in args:
        name = "playwright-node"
    elif "Goat.js" in args:
        name = "Goat.js"
    else:
        name = comm
    ram_mb = int(rss) / 1024
    ram_str = f"{ram_mb/1024:.1f}G" if ram_mb >= 1024 else f"{ram_mb:.0f}M"
    print(f"{name[:25]:<26} {float(cpu):>5.1f}% {ram_str:>8}")
    count += 1
    if count >= 12:
        break
print("=" * 46)
