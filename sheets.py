"""Google Sheet backup of sales uploads.

The backup sheet has an Apps Script web app (tools/sheet_backup.gs). Every sales upload is sent to it and written into:
  one tab per month, e.g. "Nov 2026"   the raw rows of the uploaded file, plus the file name and when it was backed up
  "All sales"                          the six columns the dashboard keeps, for every day

Rows are replaced by Sales Date, the rule the dashboard itself uses, so a newer export of a day never leaves two
copies of that day. Only lines with a sale are sent (Quantity or GMV above zero), which is what the dashboard stores:
a month's export is mostly zero lines, and they would fill the sheet's 10 million cells within a year.
Both tabs keep Zepto's own column names and date format, so a tab downloaded as CSV uploads straight back.
"""
import datetime, json, os, urllib.error, urllib.request
import pandas as pd
from storage import COLS, _clean_upload

RAW_COLS = ["Sales Date", "SKU Name", "SKU ID", "City", "Brand Name", "Manufacturer ID", "Manufacturer Name", "SKU Category", "Quantity", "GMV"]
RAW_HEADER = RAW_COLS + ["Source file", "Backed up at (UTC)"]
ALL_TAB = "All sales"
NUMERIC = ("Quantity", "GMV")
MAX_ROWS = 4000          # rows per request, to stay well inside Apps Script's time limit
TIMEOUT = 120


class SheetError(Exception):
    pass


def month_tab(iso_month):
    """'2026-11' -> 'Nov 2026'"""
    return datetime.date(int(iso_month[:4]), int(iso_month[5:7]), 1).strftime("%b %Y")


def _num(x):
    x = float(x)
    return int(x) if x == int(x) else round(x, 2)


def _rows(df, cols, tail=()):
    """df as lists of plain Python values: numbers for Quantity and GMV, text for the rest, '' for blanks."""
    out = []
    for rec in df[cols].itertuples(index=False, name=None):
        out.append([_num(v) if c in NUMERIC else ("" if pd.isna(v) else str(v)) for c, v in zip(cols, rec)] + list(tail))
    return out


def _op(tab, header, keys, rows):
    return dict(tab=tab, header=header, key_col=0, keys=keys, rows=rows,
                text_cols=[i for i, c in enumerate(header) if c not in NUMERIC])


def build_ops(df, name="", now=None, source=None):
    """The writes for one uploaded file: a month tab per month it covers, then the All sales tab.
    Every date in the file is replaced, including dates on which nothing sold."""
    f = _clean_upload(df).copy()
    for c in NUMERIC:
        f[c] = pd.to_numeric(f[c], errors="coerce").fillna(0)
    f["_dt"] = pd.to_datetime(f["Sales Date"], format="%d-%m-%Y")
    for c in RAW_COLS:
        if c not in f.columns:
            f[c] = ""
    stamp = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%d %H:%M")
    tail = [source or os.path.basename(name or "")[:200], stamp]
    sold = f[(f["Quantity"] > 0) | (f["GMV"] > 0)].sort_values("_dt", kind="stable")
    days = lambda d: [x.strftime("%d-%m-%Y") for x in sorted(d["_dt"].unique())]
    ops = []
    for m in sorted(f["_dt"].dt.strftime("%Y-%m").unique()):
        ops.append(_op(month_tab(m), RAW_HEADER, days(f[f["_dt"].dt.strftime("%Y-%m") == m]),
                       _rows(sold[sold["_dt"].dt.strftime("%Y-%m") == m], RAW_COLS, tail)))
    ops.append(_op(ALL_TAB, COLS, days(f), _rows(sold, COLS)))
    return ops


def _post(url, body):
    """POST JSON to the web app. Apps Script answers with a redirect to the result, which urllib follows."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise SheetError(f"the sheet's web app answered HTTP {e.code}. Check that it is still deployed.") from None
    except (urllib.error.URLError, OSError) as e:
        raise SheetError(f"the sheet's web app could not be reached ({getattr(e, 'reason', e)}).") from None
    try:
        out = json.loads(text)
    except ValueError:
        raise SheetError("the sheet's web app did not answer as expected. Check that it is deployed with access set to Anyone.") from None
    if not isinstance(out, dict):
        raise SheetError("the sheet's web app did not answer as expected.")
    if not out.get("ok"):
        raise SheetError(str(out.get("error") or "the sheet's web app refused the request")[:300])
    return out


def call(conf, action, post=None, **extra):
    return (post or _post)(conf["url"], dict(token=conf["token"], action=action, **extra))


def send(conf, ops, post=None):
    """Send the writes, MAX_ROWS rows to a request. A write too big for one request carries on in the next one from
    where the sheet says the last part ended. Returns {"tabs": [{"tab", "written": rows sent, "rows": rows now in the tab}]}."""
    done, nxt, pending, room = {}, {}, [], MAX_ROWS

    def flush():
        nonlocal pending, room
        if not pending:
            return
        for w in pending:
            if w.pop("cont", False):
                w["at"] = nxt[w["tab"]]
        res = call(conf, "write", post, writes=pending)["results"]
        for r in res:
            nxt[r["tab"]] = r["next"]
            d = done.setdefault(r["tab"], dict(tab=r["tab"], written=0, rows=0))
            d["written"] += r["written"]
            d["rows"] = r["rows"]
        pending, room = [], MAX_ROWS

    for op in ops:
        i, first = 0, True
        while first or i < len(op["rows"]):
            part = op["rows"][i:i + room]
            w = {k: op[k] for k in ("tab", "header", "key_col", "text_cols") + (("index",) if "index" in op else ())}
            w["rows"] = part
            if first:
                w["keys"] = op["keys"]
            else:
                w["cont"] = True
            pending.append(w)
            i, room, first = i + len(part), room - len(part), False
            if room <= 0:
                flush()
    flush()
    return dict(tabs=list(done.values()))


def backup_upload(conf, df, name="", post=None):
    return send(conf, build_ops(df, name), post)
