"""Set up and fill the Google Sheet backup (see DEPLOY.md, "Google Sheet backup").

    .venv\\Scripts\\python tools\\sheet_backup.py prepare        write the sheet's script with your own token, and copy it
    .venv\\Scripts\\python tools\\sheet_backup.py connect URL    remember the web app address once it answers
    .venv\\Scripts\\python tools\\sheet_backup.py test           write, replace and remove rows on a scratch tab
    .venv\\Scripts\\python tools\\sheet_backup.py backfill       copy the whole database to the sheet, every tab
    .venv\\Scripts\\python tools\\sheet_backup.py status

It uses the same storage as the dashboard. With MONGODB_URI in .env that is the live database, so the live site
starts backing up uploads as soon as `connect` succeeds; nothing has to change on Render. The token and the address
are never printed.
"""
import os, re, secrets, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import serve, sheets
from storage import make_store, COLS

serve._load_dotenv(os.path.join(ROOT, ".env"))
STORE = serve.STORE = make_store(ROOT)
KEY = "sheet_backup"
TEMPLATE = os.path.join(ROOT, "tools", "sheet_backup.gs")
SCRIPT = os.path.join(ROOT, "data", "sheet_backup_script.gs")
URL = re.compile(r"https://script\.google\.com/(a/macros/[\w.-]+/|macros/)s/[\w-]+/exec")   # also the form for Google Workspace domains
TEST_TAB = "zz backup test"
README = ["This sheet is a backup of the Ugaoo x Zepto Sale Tracker. The dashboard writes it; nothing reads it back.",
          "Sales: the sales lines of every uploaded Zepto sales file (lines where a SKU sold, Quantity or GMV above zero). Uploading a file replaces the days it covers.",
          "Master (SKU list): the price list, with the deleted flag, target ROAS and unit target per SKU.",
          "PO, GRN: the purchase order lines and the goods receipts, as uploaded or read from Zepto's emails.",
          "Ads, Inventory, Performance, Con-Dis, Actions: the advertising, stock snapshots, product performance, Continue/Discontinue status and the action tracker.",
          "Each of these tabs is a full copy of its table, rewritten whenever the table changes.",
          "To restore a tab: download it as CSV (File > Download) and upload it on the dashboard like the matching Zepto file.",
          "Please do not edit the first row of a tab or the key columns (Sales Date for Sales): the backup finds rows by them."]


def conf(need_url=True):
    c = STORE.setting(KEY) or {}
    if not c.get("token"):
        sys.exit("No token yet. Run:  tools\\sheet_backup.py prepare")
    if need_url and not c.get("url"):
        sys.exit("The sheet is not connected yet. Deploy the script in the sheet, then run:  tools\\sheet_backup.py connect URL")
    return c


def prepare():
    c = STORE.setting(KEY) or {}
    if not c.get("token"):
        c["token"] = "t" + secrets.token_urlsafe(32)      # never starts with "__", which the script reads as "not filled in"
        STORE.set_setting(KEY, c)
    text = open(TEMPLATE, encoding="utf-8").read()
    assert text.count('"__TOKEN__"') == 1
    text = text.replace('"__TOKEN__"', '"%s"' % c["token"])
    os.makedirs(os.path.dirname(SCRIPT), exist_ok=True)
    with open(SCRIPT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    copied = False
    if os.name == "nt":
        try:
            subprocess.run(["clip"], input=text.encode("utf-16"), check=True, timeout=10)
            copied = True
        except Exception:
            pass
    print("Script written to", SCRIPT)
    print("It is on the clipboard: paste it into the sheet's Apps Script editor." if copied else "Open that file, select all and copy it into the sheet's Apps Script editor.")


def connect(url):
    url = (url or "").strip()
    if not URL.fullmatch(url):
        sys.exit("That is not a web app address. It looks like https://script.google.com/macros/s/.../exec (Deploy > Manage deployments > Web app URL).")
    c = dict(conf(need_url=False), url=url)
    try:
        r = sheets.call(c, "ping")
    except sheets.SheetError as e:
        sys.exit(f"Not saved: {e}")
    STORE.set_setting(KEY, c)
    print(f'Connected to "{r["sheet"]}". Tabs now: {", ".join(r["tabs"])}')
    print("Uploads and edits on the dashboard are backed up to it from now on.")


def test():
    c = conf()
    mk = lambda d, n, q: [d, f"Test SKU {n}", f"id-{n}", "Pune", q, q * 10]
    op = lambda keys, rows: dict(tab=TEST_TAB, header=COLS, key_col=0, keys=keys, rows=rows, text_cols=[0, 1, 2, 3])
    try:
        a = sheets.send(c, [op(["01-01-2030", "02-01-2030"], [mk("01-01-2030", 1, 1), mk("01-01-2030", 2, 2), mk("02-01-2030", 1, 3)])])["tabs"][0]
        assert (a["written"], a["rows"]) == (3, 3), a
        b = sheets.send(c, [op(["01-01-2030"], [mk("01-01-2030", 9, 9)])])["tabs"][0]      # replaces the two rows of 1 Jan with one
        assert (b["written"], b["rows"]) == (1, 2), b
        e = sheets.send(c, [op(["02-01-2030"], [])])["tabs"][0]                             # a day with no sales just clears
        assert (e["written"], e["rows"]) == (0, 1), e
        old, sheets.MAX_ROWS = sheets.MAX_ROWS, 2                                           # a write split over requests
        try:
            s = sheets.send(c, [op(["03-01-2030"], [mk("03-01-2030", i, i) for i in range(1, 6)])])["tabs"][0]
        finally:
            sheets.MAX_ROWS = old
        assert (s["written"], s["rows"]) == (5, 6), s
        w = sheets.send(c, [dict(op([], [mk("04-01-2030", 1, 1)]), clear=True)])["tabs"][0]   # a whole-tab write replaces every row
        assert (w["written"], w["rows"]) == (1, 1), w
        print("PASS write, replace a day, clear a day, split write, replace a whole tab. Leaving the scratch tab for a look; `test --drop` removes it.")
    except AssertionError as err:
        sys.exit(f"FAIL: the sheet answered {err}")
    except sheets.SheetError as err:
        sys.exit(f"FAIL: {err}")


def drop_test():
    print("Scratch tab removed." if sheets.call(conf(), "drop_test")["dropped"] else "There was no scratch tab.")


def backfill():
    c = conf()
    f = STORE.facts()
    note = dict(tab="Read me", header=["About this sheet"], key_col=0, keys=[], rows=[[x] for x in README],
                text_cols=[0], clear=True)
    ops = [note, sheets.sales_all_op(f.rows[COLS])] + [sheets.table_op(t, getattr(STORE, sheets.TABLES[t]["read"])())
                                                      for t in sheets.TABLES]
    for o in ops:
        r = sheets.send(c, [o])["tabs"][0]
        print(f'  {r["tab"]:<18} {r["written"]:>6} rows written, {r["rows"]:>6} in the tab')
    if f.days:
        print(f"Done: sales from {f.days[0]} to {f.days[-1]} ({len(f.days)} days).")
    else:
        print("Done: the database has no sales yet.")


def status():
    c = STORE.setting(KEY) or {}
    print("Storage:", type(STORE).__name__, "| token:", "set" if c.get("token") else "missing", "| web app address:", "set" if c.get("url") else "missing")
    if c.get("token") and c.get("url"):
        try:
            r = sheets.call(c, "ping")
            print(f'Sheet answers: "{r["sheet"]}", tabs: {", ".join(r["tabs"])}')
        except sheets.SheetError as e:
            print("Sheet does not answer:", e)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    cmd = a[0] if a else ""
    if cmd == "prepare":
        prepare()
    elif cmd == "connect" and len(a) == 2:
        connect(a[1])
    elif cmd == "test":
        drop_test() if "--drop" in a else test()
    elif cmd == "backfill":
        backfill()
    elif cmd == "status":
        status()
    else:
        sys.exit(__doc__)
