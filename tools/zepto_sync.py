"""One sync run for Zepto POs and GRNs, meant to run every 20 minutes (zepto_sync.bat, scheduled by
install_sync_task.bat). In order:

  1. Portal downloads: every .xlsx/.csv saved in data\\portal_drop\\po (the vendor portal's PO download) and
     data\\portal_drop\\grn (its GRN download) is uploaded to the dashboard, then moved to a "done" folder beside it.
     The portal's PO dump is the full record (status, ASN, GRN), so it always wins over an emailed copy of the PO.
  2. PO emails: new Zepto purchase order emails (tools/po_mail.py) add the POs the portal dump does not have yet.
  3. GRN emails: new GrnCode receipt emails (tools/grn_mail.py). The dashboard links each receipt to its PO and the
     PO tab works out fill rate from the two.

Each step's output is written to data\\sync_log.txt. A run that finds the previous one still going stops at once.

    .venv\\Scripts\\python tools/zepto_sync.py                 normal run
    .venv\\Scripts\\python tools/zepto_sync.py --days 14       look further back in Gmail (first run, or after a break)
"""
import argparse, glob, os, shutil, subprocess, sys, time
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
DROP = os.environ.get("ZEPTO_PORTAL_DROP") or os.path.join(ROOT, "data", "portal_drop")
LOG = os.path.join(ROOT, "data", "sync_log.txt")
LOCK = os.path.join(ROOT, "data", "sync.lock")
PY = sys.executable.replace("pythonw.exe", "python.exe")
STALE_LOCK = 50 * 60          # a lock older than this was left by a run that crashed


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def trim_log(keep=4000):
    try:
        lines = open(LOG, encoding="utf-8").read().splitlines()
        if len(lines) > keep * 1.25:
            with open(LOG, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines[-keep:]) + "\n")
    except OSError:
        pass


def run(step, args, timeout=900):
    """Run one tool and log its output. Returns True when it finished without an error."""
    try:
        p = subprocess.run([PY, os.path.join(TOOLS, args[0])] + args[1:], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"{step}: stopped after {timeout // 60} minutes without finishing")
        return False
    for line in (p.stdout + p.stderr).strip().splitlines()[-40:]:
        log(f"{step}: {line[:600]}")
    log(f"{step}: {'done' if p.returncode == 0 else 'finished with problems (exit %d)' % p.returncode}")
    return p.returncode == 0


def portal_files(kind):
    folder = os.path.join(DROP, kind)
    os.makedirs(os.path.join(folder, "done"), exist_ok=True)
    files = [f for f in glob.glob(os.path.join(folder, "*")) if os.path.isfile(f) and f.lower().endswith((".xlsx", ".csv"))]
    now = time.time()
    return sorted(f for f in files if now - os.path.getmtime(f) > 30)   # leave a file that is still being saved


def push_portal(kind):
    files = portal_files(kind)
    if not files:
        return True
    ok = run(f"portal {kind.upper()}", ["push_report.py", "--kind", kind] + files)
    if ok:
        for f in files:
            dest = os.path.join(DROP, kind, "done", f"{datetime.now():%Y%m%d-%H%M%S}_{os.path.basename(f)}")
            shutil.move(f, dest)
    return ok


def main():
    ap = argparse.ArgumentParser(description="Fetch Zepto POs and GRNs and update the dashboard.")
    ap.add_argument("--days", type=int, default=3, help="how far back to look in Gmail (default 3 days)")
    a = ap.parse_args()
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    if os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < STALE_LOCK:
        log("sync: the previous run is still going; skipped")
        return 0
    with open(LOCK, "w") as fh:
        fh.write(str(os.getpid()))
    try:
        log("sync: start")
        ok = push_portal("po")
        ok = run("PO mail", ["po_mail.py", "--days", str(a.days)]) and ok
        ok = push_portal("grn") and ok
        ok = run("GRN mail", ["grn_mail.py", "--days", str(a.days)]) and ok
        log(f"sync: {'finished' if ok else 'finished, with problems above'}")
        return 0 if ok else 1
    finally:
        try:
            os.remove(LOCK)
        except OSError:
            pass
        trim_log()


if __name__ == "__main__":
    sys.exit(main())
