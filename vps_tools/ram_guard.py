#!/usr/bin/env python3
import csv, ctypes, os, platform, re, subprocess, sys, time

if platform.machine() != "x86_64":
    sys.exit(f"Unsupported arch: {platform.machine()}")

SYS_pidfd_open = 434
SYS_process_madvise = 440
MADV_COLD = 20
MADV_PAGEOUT = 21

COLD_LIMIT_MB = 480.0
HOT_LIMIT_MB = 780.0
EMERGENCY_AVAIL_MB = 1150.0
EMERGENCY_HOT_MIN_MB = 420.0
ALERT_MB = 900.0

libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long

class IOVec(ctypes.Structure):
    _fields_ = [("iov_base", ctypes.c_void_p), ("iov_len", ctypes.c_size_t)]

def mem_avail_mb():
    with open("/proc/meminfo") as f:
        for l in f:
            if l.startswith("MemAvailable:"):
                return int(l.split()[1]) / 1024
    return 99999.0

def zram_stats():
    try:
        p = open("/sys/block/zram0/mm_stat").read().split()
        orig, compr = int(p[0]) / 1048576, int(p[1]) / 1048576
        ratio = (orig / compr) if compr > 0.1 else 0.0
        return orig, compr, ratio
    except Exception:
        return 0.0, 0.0, 0.0

def get_renderers():
    out = subprocess.check_output(["ps", "-eo", "pid,rss,args"], text=True)
    res = []
    for line in out.splitlines()[1:]:
        m = re.search(r"--user-data-dir=[^ ]+/([^/ ]+)", line)
        if not m or "--type=renderer" not in line:
            continue
        parts = line.split(None, 2)
        pid, rss_mb = int(parts[0]), int(parts[1]) / 1024
        if rss_mb >= 250:
            res.append((m.group(1), pid, rss_mb))
    return sorted(res)

def smaps(pid):
    d = {}
    with open(f"/proc/{pid}/smaps_rollup") as f:
        for l in f:
            if ":" in l:
                k, v = l.split(":", 1)
                d[k.strip()] = int(v.split()[0]) / 1024
    return d.get("Rss", 0.0), d.get("Pss_Anon", 0.0), d.get("SwapPss", 0.0)

def anon_ranges(pid):
    ranges = []
    with open(f"/proc/{pid}/maps") as f:
        for line in f:
            parts = line.split(None, 5)
            if len(parts) < 2 or parts[1] != "rw-p":
                continue
            path = parts[5].strip() if len(parts) >= 6 else ""
            if path not in ("", "[heap]") and not path.startswith("[anon:"):
                continue
            s, e = (int(x, 16) for x in parts[0].split("-"))
            sz = e - s
            if 4096 <= sz <= 4 * 1024 * 1024 * 1024:
                ranges.append((s, sz))
    return ranges

def advise(pid, mode):
    pidfd = libc.syscall(ctypes.c_long(SYS_pidfd_open), ctypes.c_int(pid), ctypes.c_uint(0))
    if pidfd < 0:
        return 0, ctypes.get_errno()
    total, last_err = 0, 0
    try:
        ranges = anon_ranges(pid)
        for i in range(0, len(ranges), 128):
            chunk = ranges[i:i+128]
            iov = (IOVec * len(chunk))(*[IOVec(ctypes.c_void_p(s), ctypes.c_size_t(sz)) for s, sz in chunk])
            rc = libc.syscall(
                ctypes.c_long(SYS_process_madvise),
                ctypes.c_int(pidfd),
                ctypes.byref(iov),
                ctypes.c_size_t(len(chunk)),
                ctypes.c_int(mode),
                ctypes.c_uint(0),
            )
            if rc < 0:
                err = ctypes.get_errno()
                last_err = err
                if err in (12, 14, 22):
                    continue
                return total, err
            total += rc
    finally:
        os.close(pidfd)
    return total, last_err

def log_csv(mode, prof, pid, rss, pa, swp, avail, zorig, zcompr, zratio):
    fp = "/var/log/ram_guard.csv"
    new = not os.path.exists(fp)
    with open(fp, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts","mode","profile","pid","rss_mb","pss_anon_mb","swap_pss_mb","total_anon_mb","mem_avail_mb","zram_orig_mb","zram_compr_mb","zram_ratio"])
        w.writerow([time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), mode, prof, pid,
                    f"{rss:.1f}", f"{pa:.1f}", f"{swp:.1f}", f"{pa+swp:.1f}",
                    f"{avail:.1f}", f"{zorig:.1f}", f"{zcompr:.1f}", f"{zratio:.2f}"])

for prof, pid, _ in get_renderers():
    try:
        b_rss, b_pa, b_sw = smaps(pid)
        avail = mem_avail_mb()
        if (b_pa >= HOT_LIMIT_MB) or (avail < EMERGENCY_AVAIL_MB and b_pa >= EMERGENCY_HOT_MIN_MB):
            advise(pid, MADV_PAGEOUT)
            time.sleep(0.4)
            a_rss, a_pa, a_sw = smaps(pid)
            zo, zc, zr = zram_stats()
            log_csv("pageout", prof, pid, a_rss, a_pa, a_sw, mem_avail_mb(), zo, zc, zr)
            tag = "[ALERT-BIG]" if a_pa >= ALERT_MB else "[PAGEOUT]"
            print(f"{tag} {prof:<28} RSS {b_rss:.0f}M->{a_rss:.0f}M | Hot {b_pa:.0f}M->{a_pa:.0f}M | zram={a_sw:.0f}M")
            time.sleep(2)
        elif b_pa >= COLD_LIMIT_MB:
            advise(pid, MADV_COLD)
            zo, zc, zr = zram_stats()
            log_csv("cold", prof, pid, b_rss, b_pa, b_sw, avail, zo, zc, zr)
            print(f"[COLD]    {prof:<28} RSS={b_rss:.0f}M | Hot={b_pa:.0f}M | zram={b_sw:.0f}M")
        else:
            zo, zc, zr = zram_stats()
            log_csv("skip", prof, pid, b_rss, b_pa, b_sw, avail, zo, zc, zr)
            print(f"[SKIP-OK] {prof:<28} RSS={b_rss:.0f}M | Hot={b_pa:.0f}M | zram={b_sw:.0f}M")
    except Exception as e:
        print(f"[WARN] {prof}: {e}")
