"""Google Sheet backup of the dashboard's data (see DEPLOY.md, "Google Sheet backup").

The backup sheet has one tab per table, named as the dashboard names them:
  Sales                                 the sales lines (Quantity or GMV above zero)
  Master (SKU list), PO, GRN, Ads, Inventory, Performance, Con-Dis, Actions

Sales is kept by day: an upload replaces the days it covers, the rule the dashboard uses, so a newer export of a day
never leaves two copies. Every other tab is a copy of the whole table and is rewritten in full when that table changes.
Each tab keeps the dashboard's own column names, and numbers stay numbers, so a tab downloaded as CSV uploads back.
The Apps Script web app (tools/sheet_backup.gs) does the writing. Requests are chunked (MAX_ROWS rows each).
"""
import datetime, json, urllib.error, urllib.request
import pandas as pd
from storage import (COLS, MASTER_COLS, PO_COLS, PO_NUM, GRN_COLS, GRN_NUM, ADS_COLS, ADS_NUM, INV_COLS, INV_NUM,
                     PERF_COLS, LISTING_COLS, ACT_COLS, _clean_upload)

SALES_TAB = "Sales"
SALES_NUM = ("Quantity", "GMV")
# tab -> the table's columns, its numeric columns (the rest are written as text, so IDs and dates stay exactly as
# they are), and the storage method that reads the whole table
TABLES = {
    "Master (SKU list)": dict(cols=MASTER_COLS, num=("lp", "sp", "deleted", "target_roas", "unit_target"), read="master"),
    "PO": dict(cols=PO_COLS, num=PO_NUM, read="po"),
    "GRN": dict(cols=GRN_COLS, num=GRN_NUM, read="grn"),
    "Ads": dict(cols=ADS_COLS, num=ADS_NUM, read="ads"),
    "Inventory": dict(cols=INV_COLS, num=INV_NUM, read="inventory"),
    "Performance": dict(cols=PERF_COLS, num=(), read="perf"),     # kept as text so a blank figure stays blank
    "Con-Dis": dict(cols=LISTING_COLS, num=(), read="listing"),
    "Actions": dict(cols=ACT_COLS, num=(), read="actions"),
}
TAB_NAMES = [SALES_TAB] + list(TABLES)
MAX_ROWS = 4000          # rows per request, to stay well inside Apps Script's time limit
TIMEOUT = 120


class SheetError(Exception):
    pass


def _cell(v, numeric):
    if numeric:
        try:
            x = float(v)
        except (TypeError, ValueError):
            return ""
        if x != x:                      # NaN: no figure
            return ""
        return int(x) if x == int(x) else round(x, 4)
    return "" if pd.isna(v) else str(v)


def _op(tab, cols, num, df, keys=None, clear=False):
    """One write: the tab, its header, and df's rows in the column order of cols."""
    num = set(num)
    rows = [[_cell(v, c in num) for c, v in zip(cols, rec)]
            for rec in df.reindex(columns=cols).itertuples(index=False, name=None)]
    return dict(tab=tab, header=list(cols), key_col=0, keys=list(keys or []), clear=clear, rows=rows,
                text_cols=[i for i, c in enumerate(cols) if c not in num])


def sales_upload_op(df):
    """The Sales tab's write for one uploaded file: its sales lines, and every day in the file (a day with no sales
    clears its old rows)."""
    f = _clean_upload(df).copy()
    for c in SALES_NUM:
        f[c] = pd.to_numeric(f[c], errors="coerce").fillna(0)
    f["_dt"] = pd.to_datetime(f["Sales Date"], format="%d-%m-%Y")
    sold = f[(f["Quantity"] > 0) | (f["GMV"] > 0)].sort_values("_dt", kind="stable")
    return _op(SALES_TAB, COLS, SALES_NUM, sold, keys=list(dict.fromkeys(f["Sales Date"])))


def sales_all_op(rows):
    """The whole Sales tab: rows is every sales line (Sales Date ... GMV)."""
    return _op(SALES_TAB, COLS, SALES_NUM, rows, clear=True)


def table_op(tab, df):
    """The whole of one table (TABLES[tab]) as its tab."""
    t = TABLES[tab]
    return _op(tab, t["cols"], t["num"], df, clear=True)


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
            if first:                    # the first part alone says what to remove: the days, or the whole tab
                w["keys"] = op.get("keys", [])
                if op.get("clear"):
                    w["clear"] = True
            else:
                w["cont"] = True
            pending.append(w)
            i, room, first = i + len(part), room - len(part), False
            if room <= 0:
                flush()
    flush()
    return dict(tabs=list(done.values()))


def backup_upload(conf, df, post=None):
    """Copy one uploaded sales file to the Sales tab."""
    return send(conf, [sales_upload_op(df)], post)
