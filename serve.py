"""Zepto Sale Tracker server.

Run on your computer:   python serve.py            (data in data/*.csv, open http://localhost:8935/;
                                                    with MONGODB_URI in .env it uses the live database instead)
Run live:               set MONGODB_URI and DASHBOARD_PASSWORD, and the host sets PORT (data in MongoDB).
"""
import http.server, socketserver, webbrowser, os, io, json, re, base64, secrets, hmac, urllib.parse, threading, datetime, time, sys, uuid, math
import pandas as pd
import sheets
from storage import make_store, _clean_upload, COLS, ADS_COLS, ADS_NUM, INV_COLS, ACT_COLS, LISTING_COLS, PERF_COLS, PO_COLS, PO_NUM, GRN_COLS, GRN_NUM

ROOT = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(path):
    """KEY=value lines from .env (ignored by git), such as MONGODB_URI for the live database. Variables already set win."""
    if os.path.exists(path):
        for line in open(path, encoding="utf-8-sig"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


if __name__ == "__main__":      # only when you start the server yourself; tests and tools that import this module are unaffected
    _load_dotenv(os.path.join(ROOT, ".env"))
STORE = make_store(ROOT)
LOCK = threading.Lock()
HOSTED = bool(os.environ.get("PORT"))                      # a hosting platform sets PORT
PORT = int(os.environ.get("PORT") or os.environ.get("ZEPTO_PORT") or 8935)  # ZEPTO_PORT is for running a test copy beside the real one
HOST = os.environ.get("HOST", "0.0.0.0" if HOSTED else "127.0.0.1")
URL = f"http://localhost:{PORT}/"
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")  # DATA_DIR lets a test copy run beside the real one
KEYFILE = os.path.join(DATA_DIR, "share_password.txt")
MAX_BODY = 60 * 1024 * 1024                                # largest upload accepted, in bytes
FAILS, FAIL_LIMIT, FAIL_WINDOW = {}, 10, 300               # 10 wrong passwords per 5 minutes per address


def password():
    """DASHBOARD_PASSWORD when set (live). Otherwise the local share password used for the Cloudflare tunnel."""
    p = os.environ.get("DASHBOARD_PASSWORD", "").strip()
    if p:
        return p
    os.makedirs(os.path.dirname(KEYFILE), exist_ok=True)
    if not os.path.exists(KEYFILE):
        open(KEYFILE, "w").write(secrets.token_urlsafe(9))
    return open(KEYFILE).read().strip()


def _clean_name(x):
    return re.sub(r"\s*\|.*$", "", str(x)).replace("Ugaoo ", "").strip()


def active():
    """Facts with deleted SKUs removed and manually added (not yet sold) SKUs included."""
    f, m = STORE.facts(), STORE.master()
    deleted = set(m.loc[m["deleted"] == 1, "sku_id"])
    names = f.names[~f.names.index.isin(deleted)]
    extra = m[(m["deleted"] == 0) & ~m["sku_id"].isin(f.names.index)]
    if len(extra):
        names = pd.concat([names, pd.Series(list(extra["name"]), index=list(extra["sku_id"]), dtype=object)])
    rows = f.rows[~f.rows["SKU ID"].isin(deleted)]
    return f, m, names, rows, deleted


def payload():
    f, m, names, rows, deleted = active()
    mi = m.set_index("sku_id")
    days, n = f.days, len(f.days)
    di = {d: i for i, d in enumerate(days)}
    sq = {k: [0] * n for k in names.index}; sv = {k: [0] * n for k in names.index}
    cq = {c: [0] * n for c in f.cities}; cv = {c: [0] * n for c in f.cities}
    for dt, sku, city, q, g in zip(rows["dt"], rows["SKU ID"], rows["City"], rows["Quantity"], rows["GMV"]):
        i = di[pd.Timestamp(dt).strftime("%Y-%m-%d")]
        if sku in sq:
            sq[sku][i] += int(q); sv[sku][i] += float(g)
        if city in cq:
            cq[city][i] += int(q); cv[city][i] += float(g)
    r2 = lambda a: [round(x, 2) for x in a]
    sv = {k: r2(a) for k, a in sv.items()}; cv = {k: r2(a) for k, a in cv.items()}
    skus = []
    for k in sorted(names.index):
        lp, sp, cat, troas, utgt = None, None, "Unmapped", None, None
        if k in mi.index:
            troas = float(mi.loc[k, "target_roas"]) or None
            utgt = float(mi.loc[k, "unit_target"]) or None
            lp = float(mi.loc[k, "lp"]) if mi.loc[k, "lp"] > 0 else None
            sp = float(mi.loc[k, "sp"]) if mi.loc[k, "sp"] > 0 else None
            cat = str(mi.loc[k, "category"])
        skus.append(dict(id=k, name=_clean_name(names[k]), cat=cat, lp=lp, sp=sp, troas=troas, utgt=utgt, q=sq[k], v=sv[k]))
    cities = [dict(city=c, q=cq[c], v=cv[c]) for c in sorted(f.cities)]
    hist = {mo: {k: u for k, u in d.items() if k not in deleted} for mo, d in STORE.hist().items()}
    gone = []
    for k in sorted(deleted):
        r = f.rows[f.rows["SKU ID"] == k]
        nm = f.names[k] if k in f.names.index else (mi.loc[k, "name"] if k in mi.index else k)
        dq, dv = [0] * n, [0.0] * n
        for dt, q, g in zip(r["dt"], r["Quantity"], r["GMV"]):
            i = di[pd.Timestamp(dt).strftime("%Y-%m-%d")]
            dq[i] += int(q); dv[i] += float(g)
        gone.append(dict(id=k, name=_clean_name(nm), cat=str(mi.loc[k, "category"]) if k in mi.index else "Unmapped", units=int(r["Quantity"].sum()),
                         gmv=float(r["GMV"].sum()), q=dq, v=[round(x, 2) for x in dv]))
    return dict(days=days, skus=skus, cities=cities, hist=hist, deleted=gone, provisional=provisional_days(days))


def sku_cities(sku, a_from, a_to, b_from, b_to):
    """One SKU's units and GMV by city in period A and period B (YYYY-MM-DD, inclusive), for the SKU panel on the SKUs tab.
    da / db are the days the city sold anything; nA / nB the uploaded days in each period."""
    f, m, names, rows, deleted = active()
    d = rows[rows["SKU ID"] == sku]
    out = {}
    for tag, lo, hi in (("a", a_from, a_to), ("b", b_from, b_to)):
        lo, hi = sorted((pd.Timestamp(lo), pd.Timestamp(hi)))
        g = d[(d.dt >= lo) & (d.dt <= hi)].groupby("City").agg(q=("Quantity", "sum"), v=("GMV", "sum"), n=("dt", "nunique"))
        for city, r in g.iterrows():
            o = out.setdefault(city, {"city": city, "qa": 0, "qb": 0, "va": 0.0, "vb": 0.0, "da": 0, "db": 0})
            o["q" + tag], o["v" + tag], o["d" + tag] = int(r.q), round(float(r.v), 2), int(r.n)
    span = lambda lo, hi: sum(1 for x in f.days if min(lo, hi) <= x <= max(lo, hi))
    return dict(sku=sku, cities=sorted(out.values(), key=lambda o: o["city"]), nA=span(a_from, a_to), nB=span(b_from, b_to))


def city_sales(lo, hi):
    """Units and GMV by SKU and city between lo and hi (YYYY-MM-DD, inclusive), for city stock against city sales on the
    Inventory tab. rows: [sku_id, city, units, gmv]; days: how many uploaded sales days fall in the window."""
    f, m, names, rows, deleted = active()
    lo, hi = sorted((pd.Timestamp(lo), pd.Timestamp(hi)))
    d = rows[(rows.dt >= lo) & (rows.dt <= hi)]
    g = d.groupby(["SKU ID", "City"], as_index=False).agg(q=("Quantity", "sum"), v=("GMV", "sum"))
    g = g[(g.q > 0) | (g.v > 0)]
    days = sum(1 for x in f.days if lo <= pd.Timestamp(x) <= hi)
    return dict(rows=[[r["SKU ID"], r.City, int(r.q), round(float(r.v), 2)] for _, r in g.iterrows()], days=days,
                first=lo.strftime("%Y-%m-%d"), last=hi.strftime("%Y-%m-%d"))


def city_top(lo, hi, skus=None):
    """Every city's units, GMV and landing-price value (units x landing price, LP) between lo and hi (YYYY-MM-DD,
    inclusive), for the SKUs given (None = all SKUs). The Trend tab ranks them and draws the top 15."""
    f, m, names, rows, deleted = active()
    lo, hi = sorted((pd.Timestamp(lo), pd.Timestamp(hi)))
    d = rows[(rows.dt >= lo) & (rows.dt <= hi)]
    if skus is not None:
        d = d[d["SKU ID"].isin(set(skus))]
    lp = pd.to_numeric(m.set_index("sku_id")["lp"], errors="coerce").fillna(0)
    d = d.assign(lpv=d["Quantity"] * d["SKU ID"].map(lp).fillna(0))
    g = d.groupby("City").agg(q=("Quantity", "sum"), v=("GMV", "sum"), l=("lpv", "sum")).reset_index()
    g = g[(g.q > 0) | (g.v > 0)]
    return dict(cities=[[r.City, int(r.q), round(float(r.v), 2), round(float(r.l), 2)] for r in g.itertuples()],
                total_q=int(g.q.sum()), total_v=round(float(g.v.sum()), 2), total_lp=round(float(g.l.sum()), 2),
                skus=int(d["SKU ID"].nunique()), first=lo.strftime("%Y-%m-%d"), last=hi.strftime("%Y-%m-%d"))


RTV_LIFE = 13      # days from GRN (receipt) to RTV, the write-off date
RTV_WINDOW = 7     # sales days behind the run rate (units a day)


def _loc(s):
    return " ".join(str(s or "").strip().lower().split())


# City code in a GRN store name ("BLR-FRESH MH", "KWPL_HYD-FRESH-...") -> the city name the inventory and sales use
GRN_CITY_CODES = {"AGR": "Agra", "AHM": "Ahmedabad", "BBS": "Bhubaneswar", "BLR": "Bengaluru", "BPL": "Bhopal", "CHN": "Chennai",
                  "COI": "Coimbatore", "DED": "Dehradun", "DEL": "Delhi", "GGN": "Gurugram", "GUR": "Gurugram", "GZB": "Ghaziabad",
                  "HYD": "Hyderabad", "IDR": "Indore", "JAI": "Jaipur", "JLR": "Jalandhar", "KLP": "Kolhapur", "KOL": "Kolkata",
                  "LDH": "Ludhiana", "LKO": "Lucknow", "MUM": "Mumbai", "NAG": "Nagpur", "PAT": "Patna", "PUN": "Pune",
                  "RPR": "Raipur", "SON": "Sonipat", "VJW": "Vijayawada", "VNS": "Varanasi", "VTZ": "Visakhapatnam"}


def _grn_city(location):
    """City for a GRN receipt's store name: its city code ("KWPL-GZB-...", "BLR-FRESH MH"), else a city name written in it
    ("KWPL_SONIPAT-..."). Unknown stores keep their name, so they match no stock."""
    loc = str(location or "").strip()
    m = re.search(r"(?:^|[_-])([A-Za-z]{3})[-_]", loc)
    if m and m.group(1).upper() in GRN_CITY_CODES:
        return GRN_CITY_CODES[m.group(1).upper()]
    for city in sorted(set(GRN_CITY_CODES.values()), key=len, reverse=True):
        if city.upper() in loc.upper():
            return city
    return loc


def rtv_payload(life=RTV_LIFE, start="2026-11-28"):
    """Plant stock that will be written off as RTV, per SKU and city, from a stock ledger.

    Ledger: opening stock (the latest inventory snapshot on or before `start`) plus GRN receipts after it, minus sales
    each day. Sales take the oldest stock first, so the newest receipts are the ones still on the shelf. Every batch
    is RTV `life` days after its GRN date (opening stock counts from the snapshot date). Stock left on its RTV date is
    written off. The ledger runs to the latest snapshot; the stock still on hand is then projected forward at the last
    7 sales days' rate to show what becomes RTV if nothing changes.
    """
    f, m, names, rows, deleted = active()
    plant = m[(m["category"] == "Plant") & (m["deleted"] == 0)]
    pids = set(plant["sku_id"])
    inv, grn = STORE.inventory(), STORE.grn()
    life = int(life)
    dates = sorted(inv["date"].unique()) if len(inv) else []
    if not dates:
        raise ValueError("No inventory snapshot yet. Upload one on the Inventory tab.")
    t0 = pd.Timestamp(dates[-1]).normalize()
    before = [d for d in dates if pd.Timestamp(d) <= pd.Timestamp(start)]
    open_d = before[-1] if before else dates[0]
    t_open = pd.Timestamp(open_d).normalize()
    sales_to = pd.Timestamp(rows.dt.max()).normalize()
    sd = rows[rows["SKU ID"].isin(pids)]
    disp = {}                                                  # city key -> display name

    def snapshot(d):
        out = {}
        for r in inv[(inv["date"] == d) & inv["sku_id"].isin(pids)].itertuples():
            k = (r.sku_id, _loc(r.location)); disp.setdefault(k[1], r.location)
            out[k] = out.get(k, 0.0) + max(0.0, float(r.stock))
        return out

    open_stock, now_stock = snapshot(open_d), snapshot(dates[-1])

    # sales per SKU, city and day inside the ledger window (opening day exclusive, snapshot day excluded)
    sw = sd[(sd.dt > t_open) & (sd.dt < t0)].assign(k=lambda x: x["City"].map(_loc))  # snapshot taken before the latest day's sales
    sales = {}
    for (sku, ck, day), q in sw.groupby(["SKU ID", "k", "dt"])["Quantity"].sum().items():
        sales.setdefault((sku, ck), {})[pd.Timestamp(day).normalize()] = float(q)
    # run rate: last 7 sales days up to the latest sales day
    lo7 = sales_to - pd.Timedelta(days=RTV_WINDOW - 1)
    r7 = sd[sd.dt >= lo7].assign(k=lambda x: x["City"].map(_loc)).groupby(["SKU ID", "k"])["Quantity"].sum() / RTV_WINDOW
    rate = r7.to_dict()
    for c in sd["City"].dropna().unique():
        disp.setdefault(_loc(c), c)

    # GRN receipts after the opening snapshot, by SKU, city and day (GRN store names mapped to cities)
    g_all = grn[grn["sku_id"].isin(pids) & (pd.to_numeric(grn["grn_qty"], errors="coerce").fillna(0) > 0)].copy()
    g_all["day"] = pd.to_datetime(g_all["grn_date"], errors="coerce").dt.normalize()
    g_all["cost_price"] = pd.to_numeric(g_all["cost_price"], errors="coerce").fillna(0.0)
    g_all["grn_qty"] = pd.to_numeric(g_all["grn_qty"], errors="coerce").fillna(0.0)
    g_all = g_all[g_all["day"].notna()]
    avg_cost = {s: float((x.cost_price * x.grn_qty).sum() / x.grn_qty.sum()) if x.grn_qty.sum() else 0.0
                for s, x in g_all.groupby("sku_id")}
    recs = {}
    for r in g_all[(g_all.day > t_open) & (g_all.day <= t0)].itertuples():
        city = _grn_city(r.location)
        k = (r.sku_id, _loc(city)); disp.setdefault(k[1], city)
        recs.setdefault(k, {}).setdefault(r.day, []).append((float(r.grn_qty), float(r.cost_price)))

    keys = set(open_stock) | set(now_stock) | set(recs) | set(sales) | {k for k, v in rate.items() if v > 0}
    out = []
    for key in keys:
        sku, ck = key
        cost_avg = avg_cost.get(sku, 0.0)
        cur = []                                               # live batches, oldest first
        if open_stock.get(key, 0.0) > 1e-9:
            cur.append({"exp": t_open + pd.Timedelta(days=life), "qty": open_stock[key], "cost": cost_avg})
        rtv_real, sold_win, grn_win = {}, 0.0, 0.0             # written off in the window: date -> [units, value]
        for day in pd.date_range(t_open + pd.Timedelta(days=1), t0):
            for q, c in recs.get(key, {}).get(day, []):
                cur.append({"exp": day + pd.Timedelta(days=life), "qty": q, "cost": c})
                grn_win += q
            keep = []
            for b in cur:
                if b["exp"] <= day:                             # RTV date reached: what is left is written off
                    if b["qty"] > 1e-9:
                        rec = rtv_real.setdefault(b["exp"], [0.0, 0.0])
                        rec[0] += b["qty"]; rec[1] += b["qty"] * b["cost"]
                else:
                    keep.append(b)
            cur, need = keep, sales.get(key, {}).get(day, 0.0)
            for b in cur:                                       # sell the oldest stock first
                if need <= 1e-9:
                    break
                take = min(b["qty"], need)
                b["qty"] -= take; need -= take; sold_win += take
            cur = [b for b in cur if b["qty"] > 1e-9]
        ledger = sum(b["qty"] for b in cur)

        # forward projection of what is on hand, at the current rate, oldest first
        r_day = float(rate.get(key, 0.0))
        rtv_proj = {}
        if cur:
            end = max(b["exp"] for b in cur)
            day = t0 + pd.Timedelta(days=1)
            proj_cur = [dict(b) for b in cur]
            while day <= end and proj_cur:
                keep = []
                for b in proj_cur:
                    if b["exp"] <= day:
                        if b["qty"] > 1e-9:
                            rec = rtv_proj.setdefault(b["exp"], [0.0, 0.0])
                            rec[0] += b["qty"]; rec[1] += b["qty"] * b["cost"]
                    else:
                        keep.append(b)
                proj_cur, need = keep, r_day
                for b in proj_cur:
                    if need <= 1e-9:
                        break
                    take = min(b["qty"], need)
                    b["qty"] -= take; need -= take
                proj_cur = [b for b in proj_cur if b["qty"] > 1e-9]
                day += pd.Timedelta(days=1)

        if not (open_stock.get(key) or now_stock.get(key) or grn_win or sold_win or rtv_real or rtv_proj or r_day):
            continue
        real_u = sum(v[0] for v in rtv_real.values()); real_v = sum(v[1] for v in rtv_real.values())
        proj_u = sum(v[0] for v in rtv_proj.values()); proj_v = sum(v[1] for v in rtv_proj.values())
        soon = [(d, v) for d, v in rtv_proj.items() if d < t0 + pd.Timedelta(days=7)]
        out.append(dict(sku=sku, city=disp.get(ck, ck), open=open_stock.get(key, 0.0), grn=grn_win, sold=sold_win,
                        ledger=ledger, snap=now_stock.get(key, 0.0), rate=r_day, real=real_u, real_val=real_v,
                        proj=proj_u, proj_val=proj_v, first=min(rtv_proj).strftime("%Y-%m-%d") if rtv_proj else "",
                        rtv7=sum(v[0] for d, v in soon), rtv7_val=sum(v[1] for d, v in soon),
                        dates={d.strftime("%Y-%m-%d"): v for d, v in rtv_proj.items()}))

    fields = ("open", "grn", "sold", "ledger", "snap", "rate", "real", "real_val", "proj", "proj_val", "rtv7", "rtv7_val")

    def agg(keyf):
        acc = {}
        for o in out:
            a = acc.setdefault(keyf(o), dict({x: 0.0 for x in fields}, first="", n=0, cities=set(), skus=set()))
            for x in fields:
                a[x] += o[x]
            if o["proj"] > 1e-9:
                a["n"] += 1
                a["first"] = min(a["first"] or o["first"], o["first"])
            a["cities"].add(o["city"]); a["skus"].add(o["sku"])
        return acc

    sku_rows = []
    for s, a in agg(lambda o: o["sku"]).items():
        cover = a["ledger"] / a["rate"] if a["rate"] > 0 else None
        sku_rows.append([s, str(names.get(s, s)), round(a["open"], 1), round(a["grn"], 1), round(a["sold"], 1),
                         round(a["ledger"], 1), round(a["snap"], 1), round(a["snap"] - a["ledger"], 1), round(a["rate"], 2),
                         round(a["real"], 1), round(a["proj"], 1), round(a["proj_val"], 0), a["first"], round(a["rtv7"], 1),
                         a["n"], round(cover, 1) if cover is not None else None])
    city_rows = []
    for c, a in agg(lambda o: o["city"]).items():
        city_rows.append([c, round(a["open"], 1), round(a["grn"], 1), round(a["sold"], 1), round(a["ledger"], 1),
                          round(a["rate"], 2), round(a["real"], 1), round(a["proj"], 1), round(a["proj_val"], 0), a["first"],
                          round(a["rtv7"], 1), len(a["skus"])])
    by_date = {}
    for o in out:
        for d, v in o["dates"].items():
            x = by_date.setdefault(d, [0.0, 0.0])
            x[0] += v[0]; x[1] += v[1]
    row_rows = [[o["sku"], str(names.get(o["sku"], o["sku"])), o["city"], round(o["open"], 1), round(o["grn"], 1),
                 round(o["sold"], 1), round(o["ledger"], 1), round(o["snap"], 1), round(o["snap"] - o["ledger"], 1),
                 round(o["rate"], 2), round(o["real"], 1), round(o["real_val"], 0), round(o["proj"], 1), round(o["proj_val"], 0),
                 o["first"], round(o["rtv7"], 1)]
                for o in sorted(out, key=lambda o: (-o["proj_val"], o["sku"], o["city"]))
                if max(o["open"], o["ledger"], o["snap"], o["proj"], o["real"]) > 0.5]
    tot = lambda k: round(sum(o[k] for o in out), 1)
    return dict(asOf=t0.strftime("%Y-%m-%d"), openDate=t_open.strftime("%Y-%m-%d"), salesTo=sales_to.strftime("%Y-%m-%d"),
                window=RTV_WINDOW, life=life,
                totals=dict(open=tot("open"), grn=tot("grn"), sold=tot("sold"), ledger=tot("ledger"), snap=tot("snap"),
                            gap=round(tot("snap") - tot("ledger"), 1), rate=round(sum(o["rate"] for o in out), 2),
                            real=tot("real"), real_val=round(sum(o["real_val"] for o in out), 0),
                            proj=tot("proj"), proj_val=round(sum(o["proj_val"] for o in out), 0),
                            rtv7=tot("rtv7"), rtv7_val=round(sum(o["rtv7_val"] for o in out), 0),
                            skus=len({o["sku"] for o in out if o["proj"] > 1e-9}), cities=len({o["city"] for o in out if o["proj"] > 1e-9})),
                skus=sorted(sku_rows, key=lambda r: -r[11]), cities=sorted(city_rows, key=lambda r: -r[8]),
                rows=row_rows, byDate=sorted([d, round(v[0], 1), round(v[1], 0)] for d, v in by_date.items()))


EXPLAIN_BASE_DAYS = 14   # the sales days before the one explained, the average it is compared with


def _pct(a, b):
    return "n/a" if not b else f"{(a - b) / b * 100:+.0f}%"


def explain_day(day=None):
    """Plain-language explanation of one sales day against the days before it (the Ask tab): the change in units and
    sales, the SKUs and cities behind it, new cities, price per unit, stock received (GRN) and stock cover, and what to
    do next. Rules only, no outside service. day: YYYY-MM-DD, or None for the latest uploaded day."""
    f, m, names, rows, deleted = active()
    days = sorted(pd.Timestamp(x) for x in f.days)
    if not days:
        return {"ok": False, "text": "No sales are uploaded yet."}
    fmt = lambda t: t.strftime("%d %b %Y")
    d = pd.Timestamp(day) if day else days[-1]
    if d not in set(days):
        return {"ok": False, "text": f"No sales are uploaded for {fmt(d)}. Uploaded days run {fmt(days[0])} to {fmt(days[-1])}."}
    before = [x for x in days if x < d][-EXPLAIN_BASE_DAYS:]
    if not before:
        return {"ok": False, "text": f"There are no sales before {fmt(d)} to compare it with."}
    rows = rows[(rows["Quantity"] > 0) | (rows["GMV"] > 0)]
    nb = len(before)
    cur, base = rows[rows.dt == d], rows[rows.dt.isin(before)]
    uD, uB = float(cur.Quantity.sum()), float(base.Quantity.sum()) / nb
    gD, gB = float(cur.GMV.sum()), float(base.GMV.sum()) / nb
    up = uD >= uB
    L = [f"{fmt(d)}: {uD:,.0f} units and ₹{gD:,.0f} of sales, {_pct(uD, uB)} against the {nb}-day average of {uB:,.0f} units a day before it.", ""]

    pD, pB = gD / uD if uD else 0, gB / uB if uB else 0
    if pD and pB and abs(pD - pB) / pB < 0.05:
        L.append(f"Price: ₹{pD:,.0f} per unit against ₹{pB:,.0f} before, so the change is in volume, not price.")
    elif pD and pB:
        L.append(f"Price: ₹{pD:,.0f} per unit against ₹{pB:,.0f} before ({_pct(pD, pB)}). Check discounts that day.")

    cD = cur.City.nunique()
    cB = base.groupby("dt").City.nunique().mean()
    L.append(f"Reach: {cD} cities sold, against {cB:.0f} on an average day before.")
    new = sorted(set(cur.City) - set(base.City))
    if new:
        L.append("New cities that sold: " + ", ".join(new[:10]) + (" and more" if len(new) > 10 else "") + ".")

    qD = cur.groupby("SKU ID").Quantity.sum()
    qB = base.groupby("SKU ID").Quantity.sum() / nb
    sk = pd.concat([qD.rename("d"), qB.rename("b")], axis=1).fillna(0)
    sk["lift"] = sk.d - sk.b
    sk = sk[sk.lift != 0].sort_values("lift", ascending=not up)
    movers = list(sk.index[:10])     # the biggest gains (or drops) by units
    if len(sk):
        L += ["", "SKUs behind it:"]
        for k, r in sk.head(5).iterrows():
            L.append(f"  {_clean_name(str(names.get(k, k)))}: {r.d:,.0f} units against {r.b:,.0f} a day before")
    ct = pd.concat([cur.groupby("City").Quantity.sum().rename("d"), base.groupby("City").Quantity.sum().div(nb).rename("b")], axis=1).fillna(0)
    ct["lift"] = ct.d - ct.b
    ct = ct[ct.lift != 0].sort_values("lift", ascending=not up)
    if len(ct):
        L += ["", "Cities behind it:"]
        for c, r in ct.head(5).iterrows():
            L.append(f"  {c}: {r.d:,.0f} units against {r.b:,.0f} a day before")

    # stock received for the SKUs behind the change, in the 3 days up to and including the day
    g = STORE.grn()
    gd = pd.to_datetime(g["grn_date"], errors="coerce")
    got = g[(gd >= d - pd.Timedelta(days=3)) & (gd <= d) & g.sku_id.isin(movers)]
    got_units, got_locs = float(got.grn_qty.sum()), int(got.location.nunique())
    if got_units:
        L += ["", f"Stock received: {got_units:,.0f} units of these SKUs were goods-received at {got_locs} locations in the 3 days up to {fmt(d)}."]
    else:
        L += ["", "Stock received: no goods receipts for these SKUs in the 3 days up to the day."]

    # stock: the first inventory snapshot on or after the day (it shows what was left after it), else the last one before it
    cover = None
    inv = STORE.inventory()
    snaps = sorted(set(inv.date)) if len(inv) else []
    after = [x for x in snaps if pd.Timestamp(x) >= d]
    snap = after[0] if after else (snaps[-1] if snaps else None)
    if snap and movers:
        stock = float(inv[(inv.date == snap) & inv.sku_id.isin(movers)].stock.sum())
        demand = float(qD.reindex(movers).fillna(0).sum())
        cover = stock / demand if demand > 0 else None
        L.append(f"Stock: {stock:,.0f} units of these SKUs on the {snap} snapshot" + (f", about {cover:.0f} days at this day's sales." if cover is not None else "."))

    A = []
    if got_units and up:
        A.append("Stock arrived in the days before, which matches the rise. Keep these SKUs stocked in the cities that sold.")
    elif got_units:
        A.append("Stock arrived but sales still fell, so stock was not the limit that day. Check ads, listing and price.")
    if cover is not None and cover < 7:
        A.append("Restock now: under 7 days of stock for these SKUs at this day's rate. Raise POs for them.")
    if up and not got_units:
        A.append("No stock arrival explains the rise. Check whether ads, a listing change or a Zepto promotion ran that day. The ad data here ends on 19 Oct, so upload fresh ad reports to check.")
    if not up:
        A.append("Sales fell. Check the Stock report for stock-outs in the top SKUs and cities first, then ads and listing status.")
    A.append("Use the Ad actions tab to pick where to advertise: Raise ad where stock covers demand, Hold ad where cover is short.")
    if d >= days[-1] - pd.Timedelta(days=2):
        A.append("This day is among the last three uploaded days, and Zepto may still correct it. Check again after a few days.")
    L += ["", "What to do:"] + [f"  {i}. {x}" for i, x in enumerate(A, 1)]
    return {"ok": True, "day": d.strftime("%Y-%m-%d"), "units": uD, "base": uB, "text": "\n".join(L)}


def export_report(kind, f, t):
    """Sales report for [f, t] (YYYY-MM-DD). kind: 'lines' (CSV, one row per date x SKU x city) or 'xlsx' (several sheets)."""
    d = active()[3]
    d = d[(d.dt >= pd.Timestamp(f)) & (d.dt <= pd.Timestamp(t)) & ((d.Quantity > 0) | (d.GMV > 0))].copy()
    m = STORE.master().set_index("sku_id")
    d["Category"] = d["SKU ID"].map(m["category"]).fillna("Unmapped")
    d["LP"] = d["SKU ID"].map(m["lp"]).where(lambda s: s > 0)
    d["SP"] = d["SKU ID"].map(m["sp"]).where(lambda s: s > 0)
    d["LP Value"] = d["Quantity"] * d["LP"]
    d["SP Value"] = d["Quantity"] * d["SP"]
    d["Avg Price Realized"] = (d["GMV"] / d["Quantity"]).where(d["Quantity"] > 0)
    d = d.sort_values(["dt", "SKU Name", "City"])
    d = d.rename(columns={"Quantity": "Qty Sold"})
    cols = ["Sales Date", "SKU Name", "SKU ID", "Category", "City", "Qty Sold", "GMV", "LP", "SP", "LP Value", "SP Value", "Avg Price Realized"]
    name = f"Zepto_sales_{f}_to_{t}"
    if kind == "lines":
        return d[cols].round(2).to_csv(index=False).encode("utf-8-sig"), name + "_line_items.csv", "text/csv; charset=utf-8"
    sums = {"Qty Sold": "sum", "GMV": "sum", "LP Value": "sum", "SP Value": "sum"}
    sku = d.groupby(["SKU ID", "SKU Name", "Category"], as_index=False).agg(**{"Qty Sold": ("Qty Sold", "sum"), "GMV": ("GMV", "sum"), "LP": ("LP", "first"), "SP": ("SP", "first"),
          "LP Value": ("LP Value", "sum"), "SP Value": ("SP Value", "sum"), "Days With Sales": ("dt", "nunique")}).sort_values("GMV", ascending=False)
    sku["Avg Price Realized"] = (sku["GMV"] / sku["Qty Sold"]).where(sku["Qty Sold"] > 0)
    day = d.groupby("Sales Date", as_index=False, sort=False).agg(**{k: (k, v) for k, v in sums.items()})
    city = d.groupby("City", as_index=False).agg(**{k: (k, v) for k, v in sums.items()}).sort_values("GMV", ascending=False)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for sheet, frame in (("Line items", d[cols]), ("SKU summary", sku), ("Daily", day), ("City summary", city)):
            frame.round(2).to_excel(xw, sheet_name=sheet, index=False)
            ws = xw.sheets[sheet]
            ws.freeze_panes = "A2"
            for c in ws[1]:
                c.font = c.font.copy(bold=True)
            for col in ws.columns:
                w = max(len(str(c.value)) if c.value is not None else 0 for c in list(col)[:200])
                ws.column_dimensions[col[0].column_letter].width = min(max(10, w + 2), 48)
    return buf.getvalue(), name + ".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _price(v):
    try:
        v = round(float(v), 2)
    except (TypeError, ValueError):
        raise ValueError(f"'{v}' is not a valid price")
    if v < 0:
        raise ValueError("Prices cannot be negative")
    return v


def save_master(updates, dry=False):
    """Apply edits (category / LP / SP) to the price list. dry=True only reports what would change.
    Blank values mean "leave as is". An unknown SKU ID with a name is added as a new SKU.
    Every change is logged, and the old list is backed up first."""
    with LOCK:
        f, m = STORE.facts(), STORE.master()
        names = f.names
        known = set(names.index) | set(m["sku_id"])
        deleted = set(m.loc[m["deleted"] == 1, "sku_id"])
        log, skipped, touched = [], [], set()
        now = datetime.datetime.now().isoformat(timespec="seconds")
        for u in updates:
            k = str(u.get("sku_id", "")).strip()
            if not k:
                continue
            if k in deleted:                       # restore it first
                skipped.append(k)
                continue
            nm = str(u.get("name", "") or "").strip()
            if k not in known:
                if not nm:
                    skipped.append(k)
                    continue
                m.loc[len(m)] = dict(sku_id=k, name=nm, category="Other", lp=0.0, sp=0.0, sp_source="none", deleted=0, target_roas=0.0, unit_target=0.0)
                known.add(k); touched.add(k)
                log.append((now, k, nm, "added", "", nm))
            elif k not in set(m["sku_id"]):
                m.loc[len(m)] = dict(sku_id=k, name=names[k], category="Other", lp=0.0, sp=0.0, sp_source="none", deleted=0, target_roas=0.0, unit_target=0.0)
            i = m.index[m["sku_id"] == k][0]
            cat = str(u.get("category", "") or "").strip()[:40]
            if cat and cat != "Unmapped" and cat != m.loc[i, "category"]:
                log.append((now, k, m.loc[i, "name"], "category", m.loc[i, "category"], cat))
                m.loc[i, "category"] = cat; touched.add(k)
            for fld, col in (("lp", "lp"), ("sp", "sp"), ("troas", "target_roas"), ("utgt", "unit_target")):
                v = u.get(fld)
                if v in (None, ""):
                    continue
                v = _price(v)
                if abs(v - float(m.loc[i, col])) >= 0.01:  # ignore rounding noise from spreadsheets
                    log.append((now, k, m.loc[i, "name"], fld, m.loc[i, col], v))
                    m.loc[i, col] = v; touched.add(k)
                    if fld == "sp":
                        m.loc[i, "sp_source"] = "Manual" if v > 0 else "none"
        summary = dict(saved=len(touched), skipped=skipped,
                       counts={x: sum(1 for y in log if y[3] == x) for x in ("added", "category", "lp", "sp", "troas", "utgt")},
                       changes=[dict(sku_id=x[1], name=x[2], field=x[3], old=str(x[4]), new=str(x[5])) for x in log])
        if dry or not log:
            return summary
        STORE.save_master(m, log)
        return summary


def add_sku(sku_id, name, category, lp, sp):
    k, nm = str(sku_id or "").strip(), str(name or "").strip()
    if not k or not nm:
        raise ValueError("SKU ID and SKU name are both required")
    if re.search(r"\s", k) or len(k) > 64:
        raise ValueError("SKU ID cannot contain spaces and must be under 64 characters")
    f, m = STORE.facts(), STORE.master()
    if k in set(f.names.index) or k in set(m["sku_id"]):
        raise ValueError("That SKU ID already exists. Edit it (or restore it if it was deleted) instead of adding it again.")
    return save_master([{"sku_id": k, "name": nm, "category": category, "lp": lp, "sp": sp}])


def set_deleted(sku_id, flag):
    """Delete hides a SKU, and its sales, from every view and download. Nothing is erased, so it can be restored."""
    with LOCK:
        k = str(sku_id or "").strip()
        f, m = STORE.facts(), STORE.master()
        if k not in set(f.names.index) | set(m["sku_id"]):
            raise ValueError("Unknown SKU ID")
        if k not in set(m["sku_id"]):
            m.loc[len(m)] = dict(sku_id=k, name=f.names[k], category="Unmapped", lp=0.0, sp=0.0, sp_source="none", deleted=0, target_roas=0.0, unit_target=0.0)
        i = m.index[m["sku_id"] == k][0]
        if int(m.loc[i, "deleted"]) == int(flag):
            return {"saved": 0}
        m.loc[i, "deleted"] = int(flag)
        STORE.save_master(m, [(datetime.datetime.now().isoformat(timespec="seconds"), k, m.loc[i, "name"], "deleted" if flag else "restored", "", "")])
        return {"saved": 1}


def _norm(c):
    return re.sub(r"[^a-z0-9]", "", str(c).lower())


def sheet_to_updates(raw: bytes):
    """Read an uploaded mapping sheet (.xlsx or .csv). Needs a 'SKU ID' column; Category, LP and SP are optional."""
    df = pd.read_excel(io.BytesIO(raw), sheet_name=0, dtype=object) if raw[:2] == b"PK" else pd.read_csv(io.BytesIO(raw), dtype=object, encoding="utf-8-sig")
    cols = {_norm(c): c for c in df.columns}
    idc = cols.get("skuid") or cols.get("itemid")
    if not idc:
        raise ValueError("The sheet needs a 'SKU ID' column. Download the mapping sheet and edit that file.")
    updates, errors = [], []
    for n, (_, r) in enumerate(df.iterrows(), start=2):
        k = r[idc]
        if k is None or (isinstance(k, float) and pd.isna(k)) or str(k).strip() == "":
            continue
        u = {"sku_id": str(k).strip()}
        nmc = cols.get("skuname") or cols.get("name") or cols.get("itemname") or cols.get("productname")
        if nmc and not pd.isna(r[nmc]):
            u["name"] = str(r[nmc]).strip()
        if "category" in cols and not pd.isna(r[cols["category"]]):
            u["category"] = str(r[cols["category"]]).strip()
        for f in ("lp", "sp"):
            if f in cols and not pd.isna(r[cols[f]]) and str(r[cols[f]]).strip() != "":
                try:
                    v = float(str(r[cols[f]]).replace(",", "").replace("₹", "").strip())
                    if v < 0:
                        raise ValueError
                    u[f] = v
                except ValueError:
                    errors.append(f"Row {n}: {f.upper()} '{r[cols[f]]}' is not a valid price")
        for key, names in (("troas", ("targetroas",)), ("utgt", ("dailyunittarget", "unittarget"))):
            col = next((cols[n] for n in names if n in cols), None)
            if col and not pd.isna(r[col]) and str(r[col]).strip() != "":
                try:
                    v = float(str(r[col]).replace(",", "").strip())
                    if v < 0:
                        raise ValueError
                    u[key] = v
                except ValueError:
                    errors.append(f"Row {n}: {'Target ROAS' if key == 'troas' else 'Daily unit target'} '{r[col]}' is not a valid number")
        updates.append(u)
    if errors:
        raise ValueError("; ".join(errors[:8]) + (f"; and {len(errors) - 8} more" if len(errors) > 8 else ""))
    return updates


def export_master(fmt):
    """The whole mapping sheet: one row per SKU with its category, LP and SP, to edit and upload back."""
    f, mm, names, d, deleted = active()
    last = d[d.Quantity > 0].groupby("SKU ID")["dt"].max()
    tot = d.groupby("SKU ID").agg(units=("Quantity", "sum"), gmv=("GMV", "sum"))
    m = mm.set_index("sku_id")
    rows = []
    for k, name in names.items():
        cat, lp, sp, src = "", None, None, ""
        if k in m.index:
            cat = str(m.loc[k, "category"])
            lp = float(m.loc[k, "lp"]) if m.loc[k, "lp"] > 0 else None
            sp = float(m.loc[k, "sp"]) if m.loc[k, "sp"] > 0 else None
            src = str(m.loc[k, "sp_source"]) if sp else ""
        status = "Not in master" if k not in m.index else "Missing LP and SP" if not lp and not sp else "Missing LP" if not lp else "Missing SP" if not sp else "OK"
        rows.append({"SKU ID": k, "SKU Name": name, "Category": cat, "LP": lp, "SP": sp, "SP Source": src, "Target ROAS": (float(m.loc[k, "target_roas"]) or None) if k in m.index else None, "Daily Unit Target": (float(m.loc[k, "unit_target"]) or None) if k in m.index else None, "Status": status,
                     "Units Sold": int(tot.loc[k, "units"]) if k in tot.index else 0, "GMV": float(tot.loc[k, "gmv"]) if k in tot.index else 0.0,
                     "Last Sold": last[k].strftime("%d-%m-%Y") if k in last.index else ""})
    df = pd.DataFrame(rows)
    df["_ok"] = df["Status"] == "OK"
    df = df.sort_values(["_ok", "GMV"], ascending=[True, False]).drop(columns="_ok")
    stamp = datetime.date.today().isoformat()
    if fmt == "csv":
        return df.to_csv(index=False).encode("utf-8-sig"), f"Zepto_mapping_sheet_{stamp}.csv", "text/csv; charset=utf-8"
    from openpyxl.styles import PatternFill, Font
    from openpyxl.worksheet.datavalidation import DataValidation
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, sheet_name="Mapping", index=False)
        ws = xw.sheets["Mapping"]
        ws.freeze_panes = "C2"
        edit = PatternFill("solid", fgColor="FFF2CC")
        for c in ws[1]:
            c.font = Font(bold=True)
            if c.value in ("Category", "LP", "SP", "Target ROAS", "Daily Unit Target"):
                c.fill = edit
        for col in ws.columns:
            w = max(len(str(c.value)) if c.value is not None else 0 for c in list(col)[:200])
            ws.column_dimensions[col[0].column_letter].width = min(max(10, w + 2), 60)
        cats = sorted({c for c in df["Category"] if c})
        if cats and len(",".join(cats)) < 250:
            dv = DataValidation(type="list", formula1='"' + ",".join(cats) + '"', allow_blank=True, showErrorMessage=False)
            ws.add_data_validation(dv)
            dv.add(f"C2:C{len(df) + 1}")
        pd.DataFrame({"How to use": [
            "1. Edit the yellow columns on the Mapping sheet: Category, LP, SP, Target ROAS and Daily Unit Target. Type a new category name to create one.",
            "2. Leave a cell empty to keep the current value. Do not change the SKU ID column; it is how rows are matched.",
            "3. Save the file and upload it on the Mapping tab of the dashboard. You will see a preview of every change before it is applied.",
            "4. The other columns (Status, Units, GMV, Last Sold) are for your reference and are ignored on upload.",
            "5. SKUs are listed with the ones that need attention first, biggest GMV first.",
            "6. To add a new SKU, add a row at the bottom with a new SKU ID and a SKU Name (and a Category, LP and SP if you have them). Deleting is done on the dashboard, not here."]}).to_excel(xw, sheet_name="Instructions", index=False)
        xw.sheets["Instructions"].column_dimensions["A"].width = 130
    return buf.getvalue(), f"Zepto_mapping_sheet_{stamp}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ---- advertising and inventory uploads: any reasonable column names are recognised
SKU_NAMES = ["zeptoskuid", "skuid", "productid", "itemid", "pvid", "zeptopvid", "skucode", "sku", "id"]
ADS_ALIASES = {"date": ["date", "day", "reportdate", "adsdate"], "sku_id": SKU_NAMES, "product_name": ["productname", "skuname", "name", "product", "itemname"],
               "campaign": ["campaign", "campaignname"], "spend": ["adspend", "spend", "cost", "adcost"],
               "sales": ["attributedsales", "adrevenue", "adsales", "attributedrevenue", "revenue", "sales"],
               "reported_roas": ["reportedroas", "roas"], "impressions": ["adimpressions", "impressions"], "clicks": ["clicks", "adclicks"],
               "orders": ["orders", "orderssku", "adorders"], "atc": ["atc", "addtocart"], "status": ["status", "campaignstatus"]}
INV_ALIASES = {"date": ["snapshotdate", "date", "asof", "asofdate", "reportdate"], "sku_id": SKU_NAMES, "product_name": ["productname", "skuname", "name", "product", "itemname"],
               "location": ["location", "city", "cityname", "store", "darkstore", "warehouse", "fcname", "facility"],
               "stock": ["sellablestock", "sellable", "stock", "soh", "qoh", "availablestock", "availableunits", "quantity", "inventory",
                         "units"],   # Zepto's city inventory report: City, SKU Code, Units
               "inbound": ["inboundunits", "inbound", "intransit", "incoming"]}
FIELD_LABEL = {"date": "Date", "sku_id": "SKU ID", "spend": "Ad Spend", "sales": "Attributed Sales", "stock": "Sellable Stock",
               "po_number": "PO No. / PO Code", "qty": "Qty", "grn_qty": "GRN Quantity", "grn_date": "GRN Date", "product_name": "Product Name", "status": "Status"}


def _read_any(raw: bytes):
    if raw[:2] == b"PK":
        return pd.read_excel(io.BytesIO(raw), sheet_name=0, header=None, dtype=object)
    return pd.read_csv(io.BytesIO(raw), header=None, dtype=object, encoding="utf-8-sig", engine="python", on_bad_lines="skip")


def _map_columns(df, aliases, required, label):
    keys = {a for v in aliases.values() for a in v}
    h = next((i for i in range(min(len(df), 20)) if sum(1 for c in df.iloc[i].tolist() if _norm(c) in keys) >= 2), 0)
    body = df.iloc[h + 1:].copy()
    body.columns = [str(c) for c in df.iloc[h].tolist()]
    normed = {}
    for c in body.columns:
        normed.setdefault(_norm(c), c)
    out, missing = {}, []
    for field, names in aliases.items():
        col = next((normed[n] for n in names if n in normed), None)
        if col is None:
            if field in required:
                missing.append(FIELD_LABEL.get(field, field))
        else:
            out[field] = body[col]
    if missing:
        raise ValueError(f"The {label} file has no column for: {', '.join(missing)}. Columns found: {', '.join(list(body.columns)[:14])}.")
    return pd.DataFrame(out)


def _dates(series):
    s = series.astype(str).str.strip().str[:10]
    d = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        m = d.isna()
        if m.any():
            d[m] = pd.to_datetime(s[m], format=fmt, errors="coerce")
    return d


def _sid(x):
    x = str(x).strip()
    return x[:-2] if x.endswith(".0") and x[:-2].isdigit() else ("" if x.lower() in ("nan", "none") else x)


def _num(series):
    return pd.to_numeric(series.astype(str).str.replace(",", "").str.replace("₹", "").str.replace("%", "").str.strip(), errors="coerce").fillna(0.0)


def _finish(df, cols, num, default_date=None):
    if "date" not in df.columns:
        if not default_date:
            raise ValueError("The file has no date column. Choose the snapshot date and upload again.")
        df["date"] = default_date
    dt = _dates(df["date"])
    bad = int(dt.isna().sum())
    df = df[dt.notna()].copy()
    df["date"] = dt[dt.notna()].dt.strftime("%Y-%m-%d")
    df["sku_id"] = df["sku_id"].map(_sid)
    df = df[df["sku_id"] != ""].copy()
    for c in num:
        df[c] = _num(df[c]) if c in df.columns else 0.0
    for c in cols:
        if c not in num and c not in df.columns:
            df[c] = ""
    for c in ("product_name", "campaign", "location"):
        if c in df.columns:
            df[c] = df[c].fillna("").astype(str).str.strip()
    if "location" in df.columns:
        df["location"] = df["location"].replace("", "All locations")
    return df[cols], bad


def _upload_summary(df, dates, bad):
    known = set(STORE.facts().names.index) | set(STORE.master()["sku_id"])
    ids = sorted(set(df["sku_id"]))
    unmatched = [i for i in ids if i not in known]
    return dict(rows=len(df), dates=dates, skus=len(ids), ignored=bad, unmatched_count=len(unmatched), unmatched=unmatched[:8])


def upload_ads(raw, pfrom=None, pto=None):
    """Advertising report. Rows with a SKU ID are SKU-level. Without one the report is campaign-level, and without a date
    column its totals are spread evenly over the period you give (From and To), since Zepto's campaign report has no dates."""
    df = _map_columns(_read_any(raw), ADS_ALIASES, ("spend", "sales"), "advertising")
    for c in ADS_NUM:
        df[c] = _num(df[c]) if c in df.columns else 0.0
    for c in ("campaign", "product_name", "status"):
        df[c] = df[c].fillna("").astype(str).str.strip() if c in df.columns else ""
    has_sku = "sku_id" in df.columns and df["sku_id"].map(_sid).ne("").any()
    df["sku_id"] = df["sku_id"].map(_sid) if has_sku else ""
    df["level"] = "sku" if has_sku else "campaign"
    bad, spread = 0, None
    if "date" in df.columns:
        dt = _dates(df["date"])
        bad = int(dt.isna().sum())
        df = df[dt.notna()].copy()
        df["date"] = dt[dt.notna()].dt.strftime("%Y-%m-%d")
    else:
        if not (pfrom and pto):
            raise ValueError("This report has no date column. Enter the dates it covers (From and To) and upload again.")
        a, z = pd.Timestamp(pfrom), pd.Timestamp(pto)
        if z < a:
            raise ValueError("The 'To' date is before the 'From' date.")
        days = pd.date_range(a, z)
        if len(days) > 400:
            raise ValueError("That period is longer than 400 days. Check the From and To dates.")
        parts = []
        for d in days:
            x = df.copy()
            x["date"] = d.strftime("%Y-%m-%d")
            for c in ("spend", "sales", "impressions", "clicks", "orders", "atc"):
                x[c] = x[c] / len(days)
            parts.append(x)
        df, spread = pd.concat(parts, ignore_index=True), len(days)
    df = df[ADS_COLS]
    if not len(df):
        raise ValueError("No usable rows found. Check the Date and SKU ID columns.")
    out = _upload_summary(df[df["sku_id"] != ""] if has_sku else df.assign(sku_id="__campaign__"), STORE.merge_ads(df), bad)
    if not has_sku:
        out.update(unmatched_count=0, unmatched=[], skus=0)
    return dict(out, level=df["level"].iloc[0], spread_days=spread, campaigns=int(df["campaign"].nunique()), rows=len(df))


def upload_inventory(raw, default_date=None):
    df, bad = _finish(_map_columns(_read_any(raw), INV_ALIASES, ("sku_id", "stock"), "inventory"), INV_COLS, ("stock", "inbound"), default_date)
    if not len(df):
        raise ValueError("No usable rows found. Check the SKU ID and Sellable Stock columns.")
    return _upload_summary(df, STORE.merge_inventory(df), bad)


PERF_ALIASES = {"product_name": ["productname", "product", "skuname", "name"], "stock": ["stockonhand", "soh"],
                "availability": ["availablestores", "availability", "storeavailability"], "view_to_order": ["viewtoorder", "conversion"],
                "wow": ["weekonweekgrowth", "wowgrowth", "wow"], "mom": ["monthonmonthgrowth", "momgrowth", "mom"],
                "contribution": ["salescontribution", "contribution"], "gmv": ["gmv"], "qty": ["quantitysold", "qtysold", "unitssold"]}
PERF_METRICS = ("availability", "view_to_order", "wow", "mom", "contribution", "gmv", "qty")


def _metric(x):
    """A report figure as text, with thousands separators and % removed. Blank stays blank (no figure), not 0."""
    x = str(x).replace(",", "").replace("%", "").replace("₹", "").strip()
    try:
        return x if math.isfinite(float(x)) else ""
    except ValueError:
        return ""


def _name_resolver():
    """product name -> SKU ID: by the exact name, then by the short name (before '|', without 'Ugaoo'). '' when not unique."""
    names, m = STORE.facts().names, STORE.master()
    key = lambda x: re.sub(r"\s+", " ", str(x)).strip().lower()
    full, short = {}, {}
    for k, n in list(names.items()) + list(zip(m["sku_id"], m["name"])):
        full.setdefault(key(n), set()).add(k)
        short.setdefault(key(_clean_name(n)), set()).add(k)

    def resolve(n):
        for tbl, kk in ((full, key(n)), (short, key(_clean_name(n)))):
            if len(tbl.get(kk, ())) == 1:
                return next(iter(tbl[kk]))
        return ""
    return resolve


def upload_performance(raw, default_date=None):
    """Zepto's Product Performance report. It has no SKU ID, so each row is matched to a SKU by product name.
    Stock on Hand is stored as an all-locations inventory snapshot for the given date, and the other figures
    (store availability, view to order, week on week and month on month growth, contribution, GMV, quantity)
    are stored as that date's performance snapshot."""
    if not default_date:
        raise ValueError("Choose the snapshot date this report was downloaded for and upload again.")
    df = _map_columns(_read_any(raw), PERF_ALIASES, ("product_name", "stock"), "product performance")
    resolve = _name_resolver()
    df = df[df["product_name"].notna()].copy()
    df["sku_id"] = df["product_name"].map(resolve)
    unmatched = sorted(set(df.loc[df["sku_id"] == "", "product_name"].astype(str)))
    df = df[df["sku_id"] != ""].copy()
    if not len(df):
        raise ValueError("No product in this file matched a SKU in your sales data. Check the Product Name column.")
    df["date"], df["location"] = default_date, "All locations"
    pf = df.copy()
    for c in PERF_METRICS:
        pf[c] = pf[c].map(_metric) if c in pf.columns else ""
    pf["product_name"] = pf["product_name"].astype(str).str.strip()
    found = [c for c in PERF_METRICS if c in df.columns]
    inv, bad = _finish(df, INV_COLS, ("stock", "inbound"), default_date)
    out = _upload_summary(inv, STORE.merge_inventory(inv), bad)
    STORE.merge_perf(pf[PERF_COLS])
    return dict(out, unmatched_count=len(unmatched), unmatched=unmatched[:8], metrics=found)


PO_ALIASES = {"po_number": ["pono", "ponumber", "purchaseorderno", "purchaseordernumber", "po"],
              "po_date": ["podate", "orderdate", "createdat", "createddate"],
              "expiry_date": ["poexpirydate", "expirydate", "expiry", "validtill", "povalidity"],
              "status": ["status", "postatus"],
              "store_code": ["storecode", "tostorecode", "mhcode", "facilitycode", "warehousecode"],
              "location": ["dellocation", "deliverylocation", "location", "warehouse", "facility"],
              "vendor": ["vendorname", "vendor"],
              "sku_id": ["skuid", "sku", "productvariantid", "zeptoskuid", "itemid", "productid"],   # "SKU Id" before "SKU" (the name)
              "sku_code": ["skucode", "itemcode"],
              "ean": ["ean", "barcode", "eanno"],
              "product_name": ["skudesc", "skuname", "productname", "itemname", "description", "sku"],
              "mrp": ["mrprsp", "mrp"],
              "landing_cost": ["landingcost", "unitcost", "unitbasecost", "costprice"],
              "qty": ["qty", "poqty", "orderedqty", "orderqty", "quantity"],
              "asn_qty": ["asnquantity", "asnqty", "shippedqty", "dispatchedqty"],
              "grn_qty": ["grnquantity", "grnqty", "receivedqty", "receivedquantity"],
              "amount": ["totalamount", "linevalue", "lineamount", "totalvalue"]}


def _when(series):
    """Dates such as '01 Oct 2026 06:15 am' (Zepto's PO dump), or any format _dates reads."""
    s = series.fillna("").astype(str).str.strip()
    d = pd.to_datetime(s, format="%d %b %Y %I:%M %p", errors="coerce")
    for fmt in ("%d %b %Y", "%d-%b-%Y", "%d %B %Y"):
        m = d.isna()
        if m.any():
            d[m] = pd.to_datetime(s[m].str[:11].str.strip(), format=fmt, errors="coerce")
    m = d.isna()
    if m.any():
        d[m] = _dates(s[m])
    return d


def upload_po(raw, source=""):
    """Zepto PO dump: one row per PO line with Qty, ASN Quantity and GRN Quantity. Each PO in the file replaces its
    older copy, so uploading a newer dump moves statuses, ASN and GRN on. SKUs match by Zepto SKU ID (any case).
    source="mail": lines read from Zepto's PO emails (tools/po_mail.py). They only add POs the dashboard does not have
    from the vendor portal, and replace earlier emailed copies (a revised PO); a portal PO is never overwritten by email."""
    mail = source == "mail"
    df = _map_columns(_read_any(raw), PO_ALIASES, ("po_number", "qty"), "PO")
    if "sku_id" not in df.columns and "product_name" not in df.columns:
        raise ValueError("The PO file needs a SKU (Zepto SKU ID) or SKU Desc column.")
    df["po_number"] = df["po_number"].map(_sid)
    df = df[df["po_number"] != ""].copy()
    if not len(df):
        raise ValueError("No rows with a PO number were found.")
    for c in ("po_date", "expiry_date"):
        df[c] = _when(df[c]).dt.strftime("%Y-%m-%d").fillna("") if c in df.columns else ""
    for c in PO_NUM:
        df[c] = _num(df[c]) if c in df.columns else 0.0
    if not df["amount"].any():
        df["amount"] = df["qty"] * df["landing_cost"]
    for c in ("status", "location", "vendor", "sku_code", "product_name"):
        df[c] = df[c].fillna("").astype(str).str.strip() if c in df.columns else ""
    df["status"] = df["status"].str.upper().str.replace(r"\s+", "_", regex=True)
    df["ean"] = df["ean"].map(_sid) if "ean" in df.columns else ""
    df["store_code"] = df["store_code"].map(_sid).str.upper() if "store_code" in df.columns else ""
    df["source"] = "mail" if mail else "portal"
    old = STORE.po()
    skipped = []
    if mail:   # never replace what the portal dump says about a PO
        portal = set(old.loc[old["source"] != "mail", "po_number"])
        skipped = sorted(set(df["po_number"]) & portal)
        df = df[~df["po_number"].isin(portal)].copy()
        if not len(df):
            return dict(pos=0, lines=0, skus=0, first="", last="", statuses={}, unmatched_count=0, unmatched=[],
                        skipped_portal=len(skipped), relinked=0)
    else:      # the portal dump has no warehouse code: keep the one an emailed copy of the PO gave
        codes = {p: c for p, c in zip(old["po_number"], old["store_code"]) if c}
        df["store_code"] = [c or codes.get(p, "") for p, c in zip(df["po_number"], df["store_code"])]
    # Zepto SKU IDs are upper case in the PO dump and lower case in the sales file
    known = {k.lower(): k for k in set(STORE.facts().names.index) | set(STORE.master()["sku_id"])}
    ids = df["sku_id"].map(_sid) if "sku_id" in df.columns else pd.Series("", index=df.index)
    resolve = _name_resolver()
    df["sku_id"] = [known.get(i.lower(), i.lower()) if i else resolve(n) for i, n in zip(ids, df["product_name"])]
    pos = STORE.merge_po(df[PO_COLS])
    hit = df["sku_id"].isin(set(known.values()))
    unmatched = sorted(set(df.loc[~hit, "product_name"]))
    dts = sorted(d for d in df["po_date"] if d)
    return dict(pos=len(pos), lines=len(df), skus=int(df["sku_id"].nunique()), first=dts[0] if dts else "", last=dts[-1] if dts else "",
                statuses=df["status"].value_counts().to_dict(), unmatched_count=len(unmatched), unmatched=unmatched[:8],
                skipped_portal=len(skipped), relinked=relink_receipts())


def relink_receipts():
    """GRN receipts that arrived before their PO kept their VIN PO as the PO number. Try to link them again now that more
    POs are known. Returns how many receipts were linked."""
    g = STORE.grn()
    cand = g[(g["vin_po"] != "") & (g["po_number"] == g["vin_po"])].copy()
    if not len(cand):
        return 0
    cand["po_number"] = ""
    linked = {c: v for c, v in _link_receipts(cand).items() if v[1]}
    if not linked:
        return 0
    cand = cand[cand["grn_code"].isin(set(linked))].copy()
    cand["po_number"] = cand["grn_code"].map(lambda c: linked[c][0])
    STORE.merge_grn(cand[GRN_COLS])
    return len(linked)


GRN_ALIASES = {"grn_code": ["grncode", "grnno", "grnnumber", "grnid"],
               "grn_date": ["grndate", "receiveddate", "receivingdate", "inwarddate"],
               "po_number": ["pocode", "pono", "ponumber", "po"],
               "po_date": ["pocreateddate", "podate"],
               "expiry_date": ["poexpirydate", "expirydate"],
               "location": ["tostorename", "dellocation", "deliverylocation", "location", "warehouse", "storename"],
               "sku_id": ["skuid", "sku", "productvariantid", "zeptoskuid"],
               "product_name": ["productname", "skudesc", "skuname"],
               "po_qty": ["poquantity", "poqty"],
               "asn_qty": ["asnquantity", "asnqty"],
               "grn_qty": ["grnquantity", "grnqty", "receivedqty", "receivedquantity"],
               "asn_date": ["asndate"],
               "cost_price": ["costprice", "landingcost", "unitcost"],
               "amount": ["totalamount"], "vendor": ["vendorname", "vendor"], "vin_po": ["vinpo"]}


def _pkey(name):
    """A product name reduced to its letters and digits, without 'Ugaoo' and without the pack size that the sales file
    ('1.0 PIECE'), the PO dump ('- 1 pc') and GRN receipts (nothing) each write differently."""
    s = str(name).strip().lower()
    s = re.sub(r"\s+-\s+\d+(\.\d+)?\s*(pc|pcs|piece|pieces|pack|packs|set|pair|kg|g|gm|gram|ml|l|ltr|litre)\b.*$", "", s)
    s = re.sub(r"\s+\d+(\.\d+)?\s*(piece|pieces|gram|grams|kilogram|millilitre|litre|pc|pcs)\s*$", "", s)
    s = re.sub(r"^ugaoo\s+", "", s)
    return re.sub(r"[^a-z0-9]", "", s)


def _sku_by_name():
    """product name -> SKU ID from every place that pairs the two (PO dump, GRN lines, sales, price list); unique names only."""
    pairs = {}
    po, grn, m = STORE.po(), STORE.grn(), STORE.master()
    for k, n in list(zip(po["sku_id"], po["product_name"])) + list(zip(grn["sku_id"], grn["product_name"])) + \
            list(STORE.facts().names.items()) + list(zip(m["sku_id"], m["name"])):
        if k and n:
            pairs.setdefault(_pkey(n), set()).add(k)
    fallback = _name_resolver()
    return lambda n: (next(iter(pairs[_pkey(n)])) if len(pairs.get(_pkey(n), ())) == 1 else fallback(n))


def _store_key(code):
    """Zepto warehouse code without its type letter: GUR003M -> GUR003, NAG004S -> NAG004."""
    m = re.match(r"^([A-Z]+\d+)[A-Z]?$", str(code or "").strip().upper())
    return m.group(1) if m else ""


def _vin_store(vin):
    """The warehouse a GRN receipt's VIN PO belongs to: GUR003P2FC5 -> GUR003."""
    m = re.match(r"^([A-Z]+\d+)P[A-Z0-9]+$", str(vin or "").strip().upper())
    return m.group(1) if m else ""


def _link_receipts(df):
    """GRN receipt PDFs name Zepto's warehouse PO code (VIN PO), not the PO number in the PO dump. Give each receipt its
    PO number: from a GRN report that already linked that VIN PO, else the PO at the same location whose lines match the
    receipt's (same SKU, or same product name when a name belongs to several SKU IDs, with the expected quantity). Ties go
    to the PO dated closest to, and not after, the receipt's PO date, then to open POs. A receipt that matches nothing keeps
    its VIN PO. Receipt lines without a SKU ID take the SKU of the matched PO line with the same name. Changes df in place."""
    grn, po = STORE.grn(), STORE.po()
    vin = {v: p for v, p in zip(grn["vin_po"], grn["po_number"]) if v and p and v != p}
    has_grn = set(grn["po_number"]) - set(grn["vin_po"])          # POs that already have a receipt linked
    po = po[~po["status"].str.upper().str.contains("CANCEL")]
    norm = lambda s: re.sub(r"\s+", " ", str(s)).strip().lower()
    by_loc, by_code, by_po = {}, {}, {}
    for r in po.itertuples():
        d = by_po.setdefault(r.po_number, {"skus": {}, "names": {}, "open": not re.search(r"COMPLETE|GRN_DONE|CLOSED", r.status.upper()), "date": r.po_date})
        d["skus"][r.sku_id] = (float(r.qty), float(r.asn_qty))
        d["names"].setdefault(_pkey(r.product_name), []).append((r.sku_id, float(r.qty), float(r.asn_qty)))
        by_loc.setdefault(norm(r.location), set()).add(r.po_number)
        if _store_key(r.store_code):
            by_code.setdefault(_store_key(r.store_code), set()).add(r.po_number)

    def line_hit(d, sku, key, q):
        """the SKU of the PO line this receipt line matches, or None"""
        if sku and sku in d["skus"] and q in d["skus"][sku]:
            return sku
        for s, pq, aq in d["names"].get(key, ()):
            if q in (pq, aq):
                return s
        return None

    def days_before(receipt_date, po_date):
        """how many days the PO was raised before the receipt's PO date; a PO dated after it ranks last"""
        try:
            gap = (pd.Timestamp(receipt_date) - pd.Timestamp(po_date)).days
        except (ValueError, TypeError):
            return 10 ** 6
        return gap if gap >= 0 else 10 ** 5 - gap

    linked = {}
    for code, g in df[df["po_number"] == ""].groupby("grn_code"):
        v = g["vin_po"].iloc[0]
        lines = [(i, s, _pkey(n), q) for i, s, n, q in zip(g.index, g["sku_id"], g["product_name"], g["po_qty"])]
        if v in vin:
            pn, how = vin[v], "VIN PO"
        else:
            ranked = []
            # same warehouse: by name, or by the store code the VIN PO starts with (names differ between PO and receipt)
            for pn in by_loc.get(norm(g["location"].iloc[0]), set()) | by_code.get(_vin_store(v), set()):
                d = by_po[pn]
                hits = sum(1 for _, s, k, q in lines if line_hit(d, s, k, q))
                ranked.append((-hits, days_before(g["po_date"].iloc[0], d["date"]), not d["open"], pn))
            ranked.sort()
            need = max(1, -(-len(lines) * 4 // 5))   # at least 80% of the receipt's lines must match
            ok = ranked and -ranked[0][0] >= need and (len(ranked) == 1 or ranked[0][:3] != ranked[1][:3])
            pn, how = (ranked[0][3], "SKU match") if ok else (v, "")
            if not ok and _vin_store(v):
                # A short shipment: the receipt expects the ASN quantity, which an emailed PO does not have. Accept the one
                # open PO at that warehouse, raised on or before the receipt's PO date, holding 80% of the receipt's SKUs.
                rd = g["po_date"].iloc[0]
                fit = [p for p in by_code.get(_vin_store(v), set()) if by_po[p]["open"] and p not in has_grn and (not rd or not by_po[p]["date"] or by_po[p]["date"] <= rd)
                       and sum(1 for _, s, k, q in lines if (s and s in by_po[p]["skus"]) or k in by_po[p]["names"]) >= need]
                if len(fit) == 1:
                    pn, how = fit[0], "warehouse and SKUs"
        linked[code] = (pn, how)
        if how and pn in by_po:      # lines with no SKU ID (a name shared by several SKU IDs) take the matched PO line's SKU
            for i, s, k, q in lines:
                if not s:
                    hit = line_hit(by_po[pn], s, k, q)
                    if hit:
                        df.at[i, "sku_id"] = hit
    return linked


def upload_grn(raw):
    """Zepto GRN report: one row per received PO line with its GRN date. Rows are matched to PO lines by PO number
    and SKU on the dashboard. Each GRN code in the file replaces its older copy."""
    df = _map_columns(_read_any(raw), GRN_ALIASES, ("grn_qty", "grn_date"), "GRN")
    for c in ("po_number", "vin_po", "sku_id"):
        df[c] = df[c].map(_sid) if c in df.columns else ""
    if not (df["po_number"].ne("").any() or df["vin_po"].ne("").any()):
        raise ValueError("The GRN file has no column for: PO No. / PO Code (or VIN PO).")
    if not (df["sku_id"].ne("").any() or "product_name" in df.columns):
        raise ValueError("The GRN file has no column for: SKU ID (or Product Name).")
    for c in ("grn_date", "po_date", "expiry_date", "asn_date"):
        df[c] = _when(df[c]).dt.strftime("%Y-%m-%d").fillna("") if c in df.columns else ""
    df = df[(df["grn_date"] != "") & ((df["po_number"] != "") | (df["vin_po"] != ""))].copy()
    if not len(df):
        raise ValueError("No rows with a PO number and a GRN date were found.")
    for c in GRN_NUM:
        df[c] = _num(df[c]) if c in df.columns else 0.0
    for c in ("location", "product_name", "vendor"):
        df[c] = df[c].fillna("").astype(str).str.strip() if c in df.columns else ""
    # a report without GRN codes still replaces cleanly: one code per PO and GRN date
    code = df["grn_code"].map(_sid) if "grn_code" in df.columns else pd.Series("", index=df.index)
    df["grn_code"] = [c or f"{p or v}|{d}" for c, p, v, d in zip(code, df["po_number"], df["vin_po"], df["grn_date"])]
    known = {k.lower(): k for k in set(STORE.facts().names.index) | set(STORE.master()["sku_id"])}
    by_name = _sku_by_name()
    # Zepto SKU IDs come upper case in some reports; GRN receipt PDFs have no SKU ID, only the product name
    df["sku_id"] = [known.get(i.lower(), i.lower()) if i else by_name(n) for i, n in zip(df["sku_id"], df["product_name"])]
    linked = _link_receipts(df) if (df["po_number"] == "").any() else {}
    if linked:
        df.loc[df["po_number"] == "", "po_number"] = df.loc[df["po_number"] == "", "grn_code"].map(lambda c: linked[c][0])
    STORE.merge_grn(df[GRN_COLS])
    in_po = set(STORE.po()["po_number"])
    pos = set(df["po_number"])
    unmatched = sorted(set(df.loc[~df["sku_id"].isin(set(known.values())), "product_name"]))
    return dict(lines=len(df), grns=int(df["grn_code"].nunique()), pos=len(pos), in_po=len(pos & in_po), first=df["grn_date"].min(), last=df["grn_date"].max(),
                units=float(df["grn_qty"].sum()), unmatched_count=len(unmatched), unmatched=unmatched[:8],
                receipts={c: {"po": p, "how": h or "not linked: kept under its VIN PO"} for c, (p, h) in linked.items()})


LISTING_ALIASES = {"sku_id": ["productvariantid"] + SKU_NAMES, "product_name": ["productname", "skuname", "name"], "status": ["status", "listingstatus"]}


def upload_listing(raw):
    """Continue / Discontinue sheet (any tab layout: every row carries its own Status). Matched to SKUs by Product Variant ID."""
    if raw[:2] == b"PK":
        sheets = list(pd.read_excel(io.BytesIO(raw), sheet_name=None, header=None, dtype=object).values())
    else:
        sheets = [_read_any(raw)]
    parts = []
    for sh in sheets:
        try:
            parts.append(_map_columns(sh, LISTING_ALIASES, ("sku_id", "status"), "listing"))
        except ValueError:
            continue
    if not parts:
        raise ValueError("No tab has a Product Variant ID and a Status column. Columns needed: Product Variant ID, Product Name, Status (Continue or Discontinue).")
    df = pd.concat(parts, ignore_index=True)
    if "product_name" not in df.columns:
        df["product_name"] = ""
    df["sku_id"] = df["sku_id"].map(_sid)
    st = df["status"].fillna("").astype(str).str.strip().str.lower()
    df["status"] = st.map(lambda x: "Discontinue" if x.startswith("dis") else "Continue" if x.startswith("con") else "")
    df = df[(df["sku_id"] != "") & (df["status"] != "")].drop_duplicates("sku_id", keep="last")
    if not len(df):
        raise ValueError("No rows with a SKU ID and a Status of Continue or Discontinue were found.")
    df["updated"] = datetime.date.today().isoformat()
    STORE.merge_listing(df[LISTING_COLS])
    known = set(STORE.facts().names.index) | set(STORE.master()["sku_id"])
    unmatched = [n or k for k, n in zip(df["sku_id"], df["product_name"].fillna("")) if k not in known]
    return dict(rows=len(df), cont=int((df["status"] == "Continue").sum()), disc=int((df["status"] == "Discontinue").sum()),
                unmatched_count=len(unmatched), unmatched=unmatched[:8])


def export_listing():
    """Every SKU with its current Con/Dis status, to edit in Excel and upload back with the Upload Con/Dis sheet button."""
    f, m, names, rows, deleted = active()
    cur = STORE.listing().set_index("sku_id")["status"].to_dict()
    cat = m.set_index("sku_id")["category"].to_dict()
    units = rows.groupby("SKU ID")["Quantity"].sum().to_dict()
    d = pd.DataFrame([{"Product Variant ID": k, "Product Name": names[k], "Category": cat.get(k, "Unmapped"), "Status": cur.get(k, ""), "Units Sold": int(units.get(k, 0))} for k in names.index])
    d["_blank"] = d["Status"] == ""
    d = d.sort_values(["_blank", "Units Sold"], ascending=[False, False]).drop(columns="_blank")
    notes = ["1. Set the Status column to Continue or Discontinue for each SKU. Leave it empty to keep it as it is (empty rows are listed first).",
             "2. Do not change the Product Variant ID column; it is how rows are matched. Category and Units Sold are for reference and are ignored on upload.",
             "3. Save the file and upload it with the Upload Con/Dis sheet button on the Inventory tab. Only SKUs with a Status are changed."]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        d.to_excel(xw, sheet_name="Con-Dis", index=False)
        ws = xw.sheets["Con-Dis"]
        for col, w in zip("ABCDE", (38, 70, 20, 14, 12)):
            ws.column_dimensions[col].width = w
        ws.freeze_panes = "A2"
        pd.DataFrame({"How to use": notes}).to_excel(xw, sheet_name="Instructions", index=False)
        xw.sheets["Instructions"].column_dimensions["A"].width = 120
    return buf.getvalue(), f"Zepto_con_dis_{datetime.date.today().isoformat()}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# DSD cities: small store-level POs that come without GRN emails. Their lines count as fully delivered.
# Add a city with tools/dsd_cities.py (the list is kept with the data, so it applies on Render too).
DSD_CITIES_DEFAULT = ["IDR", "COI", "VJW", "LDH", "JLR", "NAG", "DED", "AGR"]


def dsd_cities():
    v = STORE.setting("dsd_cities")
    return [str(x).upper() for x in v] if isinstance(v, list) and v else DSD_CITIES_DEFAULT


def dsd_adjust(po):
    """PO lines for DSD cities, not cancelled: GRN and ASN equal the ordered quantity, and the line is GRN done.
    Works on a copy; the stored PO lines are not changed."""
    po = po.copy()
    if not len(po):
        return po
    pat = re.compile(r"\b(?:%s)\d+" % "|".join(map(re.escape, dsd_cities())))
    hit = pd.Series([bool(pat.search(f"{l} {s}")) for l, s in zip(po["location"].astype(str), po["store_code"].astype(str))], index=po.index)
    sel = hit & ~po["status"].astype(str).str.contains("CANCEL", case=False)
    if sel.any():
        qty = po.loc[sel, "qty"].astype(float)
        po.loc[sel, "grn_qty"] = qty
        po.loc[sel, "asn_qty"] = pd.concat([po.loc[sel, "asn_qty"].astype(float), qty], axis=1).max(axis=1)
        po.loc[sel, "status"] = "GRN_DONE"
    return po


def growth_payload():
    """Advertising rows, the latest stock snapshot (plus stock history per SKU) and the action tracker."""
    a, inv = STORE.ads(), STORE.inventory()
    status = {r.campaign: r.status for r in a.sort_values("date").itertuples() if r.status}
    a = a.groupby(["date", "sku_id", "campaign", "level"], as_index=False).agg(spend=("spend", "sum"), sales=("sales", "sum"), impressions=("impressions", "sum"),
                                                                                clicks=("clicks", "sum"), orders=("orders", "sum"))
    dates = sorted(inv["date"].unique()) if len(inv) else []
    latest = [[r.sku_id, r.location, float(r.stock), float(r.inbound)] for r in inv[inv["date"] == dates[-1]].itertuples()] if dates else []
    hist = {}
    if dates:
        piv = inv.groupby(["sku_id", "date"])["stock"].sum().unstack(fill_value=0).reindex(columns=dates, fill_value=0)
        hist = {k: [float(x) for x in row] for k, row in piv.iterrows()}
    pf = STORE.perf()
    pdates = sorted(pf["date"].unique()) if len(pf) else []
    num = lambda x: float(x) if _metric(x) else None
    # latest Product Performance snapshot: sku_id -> [availability %, view to order, WoW %, MoM %, contribution %, GMV, qty]
    perf = {r.sku_id: [num(getattr(r, c)) for c in PERF_METRICS] for r in pf[pf["date"] == pdates[-1]].itertuples()} if pdates else {}
    # PO lines: [PO no., PO date, expiry, status, location, sku_id, SKU desc, qty, ASN qty, GRN qty, landing cost, vendor,
    #            store code, source ("mail" = from Zepto's PO email, else the portal dump)]
    po = [[r.po_number, r.po_date, r.expiry_date, r.status, r.location, r.sku_id, r.product_name, float(r.qty), float(r.asn_qty),
           float(r.grn_qty), float(r.landing_cost), r.vendor, r.store_code, r.source] for r in dsd_adjust(STORE.po()).itertuples()]
    # GRN lines: [GRN code, GRN date, PO no., PO date, expiry, location, sku_id, product name, PO qty, ASN qty, GRN qty, cost price]
    grn = [[r.grn_code, r.grn_date, r.po_number, r.po_date, r.expiry_date, r.location, r.sku_id, r.product_name, float(r.po_qty),
            float(r.asn_qty), float(r.grn_qty), float(r.cost_price), r.vendor] for r in STORE.grn().itertuples()]
    return dict(po=po, grn=grn,perf=perf, perfDate=pdates[-1] if pdates else "", ads=[[r.date, r.sku_id, r.campaign, round(float(r.spend), 2), round(float(r.sales), 2), round(float(r.impressions), 1),
                      round(float(r.clicks), 2), round(float(r.orders), 3), "s" if r.level == "sku" else "c"] for r in a.itertuples()], adsStatus=status,
                invDates=dates, invLatest=latest, invHist=hist, listing={r.sku_id: r.status for r in STORE.listing().itertuples()}, actions=STORE.actions().to_dict("records"))


ACTION_STATUS = ("Open", "In Progress", "Blocked", "Completed")


def save_action(row):
    r = {c: str(row.get(c, "") or "").strip()[:600] for c in ACT_COLS}
    if r["status"] not in ACTION_STATUS:
        r["status"] = "Open"
    if not r["id"]:
        r["id"], r["created"] = uuid.uuid4().hex[:10], datetime.datetime.now().isoformat(timespec="seconds")
    elif not r["created"]:
        old = STORE.actions()
        hit = old[old["id"] == r["id"]]
        r["created"] = hit["created"].iloc[0] if len(hit) else datetime.datetime.now().isoformat(timespec="seconds")
    STORE.save_action(r)
    return r


def template(kind):
    heads = {"ads": "Date,Zepto_SKU_ID,Product_Name,Campaign,Ad_Spend,Attributed_Sales,Reported_ROAS",
             "inventory": "Snapshot_Date,Zepto_SKU_ID,Product_Name,Location,Sellable_Stock,Inbound_Units"}
    return (heads[kind] + "\n").encode("utf-8-sig"), f"Zepto_{kind}_template.csv", "text/csv; charset=utf-8"


SETTLE_DAYS = 3    # Zepto keeps correcting a day's sales for a few days; an export taken sooner may still change


def _exported_at(name):
    """The export time in a Zepto file name (SALES_OVERVIEW_<id>_2026-11-02T06_42_25Z.csv), as a UTC datetime, or None."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})T(\d{2})_(\d{2})_(\d{2})Z", name or "")
    return datetime.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}+00:00") if m else None


def _settled(day_iso, exported_iso):
    """True when the export was taken SETTLE_DAYS or more after the sales day (India time)."""
    if not exported_iso:
        return True                   # uploaded before sources were recorded: nothing to go on
    ist = datetime.datetime.fromisoformat(exported_iso) + datetime.timedelta(hours=5, minutes=30)
    return (ist.date() - datetime.date.fromisoformat(day_iso)).days >= SETTLE_DAYS


def provisional_days(days):
    src = STORE.day_sources()
    return [d for d in days if d in src and not _settled(d, src[d].get("exported", ""))]


def merge_upload(raw: bytes, name=""):
    """Add a daily sales export, replacing every date it contains, then check the stored totals against the file
    day by day, note how much the deleted SKUs hide on those days, and remember which export each day came from."""
    df = pd.read_csv(io.BytesIO(raw))
    dates = STORE.merge_upload(df)
    try:
        out = dict(dates=dates, **_check_upload(df, name))
    except Exception as e:                       # the data is saved; only the check failed
        out = dict(dates=dates, check_error=str(e))
    out["sheet"] = sheet_backup(df, name)
    return out


def sheet_conf():
    """Where the Google Sheet backup goes: {"url", "token"} of the sheet's web app, or None when it is not set up.
    Set with tools/sheet_backup.py (kept in storage), or with SHEET_BACKUP_URL and SHEET_BACKUP_TOKEN."""
    url, token = os.environ.get("SHEET_BACKUP_URL", "").strip(), os.environ.get("SHEET_BACKUP_TOKEN", "").strip()
    if not (url and token):
        c = STORE.setting("sheet_backup") or {}
        url, token = str(c.get("url", "")).strip(), str(c.get("token", "")).strip()
    return dict(url=url, token=token) if url and token else None


def sheet_backup(df, name):
    """Copy an upload's rows to the backup Google Sheet. The upload is already saved, so a failure here is only reported:
    None when no sheet is set up, {"tabs": [...]} when backed up, {"error": why} when it could not be."""
    try:
        conf = sheet_conf()
        return sheets.backup_upload(conf, df) if conf else None
    except Exception as e:
        return dict(error=str(e)[:300])


# the Google Sheet tabs each upload route changes (copied whole after a successful upload)
SHEET_ROUTE_TABS = {"/api/master": ["Master (SKU list)"], "/api/master/upload": ["Master (SKU list)"], "/api/sku": ["Master (SKU list)"],
                    "/api/ads/upload": ["Ads"], "/api/inventory/upload": ["Inventory"], "/api/performance/upload": ["Performance", "Inventory"],
                    "/api/listing/upload": ["Con-Dis"], "/api/po/upload": ["PO", "GRN"], "/api/grn/upload": ["GRN"], "/api/actions": ["Actions"]}


def sheet_backup_tables(tabs):
    """Copy whole tables of the dashboard to their tabs in the backup sheet. Never raises. Same answers as sheet_backup."""
    try:
        conf = sheet_conf()
        if not conf:
            return None
        return sheets.send(conf, [sheets.table_op(t, getattr(STORE, sheets.TABLES[t]["read"])()) for t in tabs])
    except Exception as e:
        return dict(error=str(e)[:300])


def _check_upload(df, name):
    f = _clean_upload(df).copy()
    for c in ("Quantity", "GMV"):
        f[c] = pd.to_numeric(f[c], errors="coerce").fillna(0)
    f["iso"] = pd.to_datetime(f["Sales Date"], format="%d-%m-%Y").dt.strftime("%Y-%m-%d")
    want = f.groupby("iso").agg(q=("Quantity", "sum"), v=("GMV", "sum"))
    facts, m = STORE.facts(), STORE.master()
    rows = facts.rows.assign(iso=facts.rows["dt"].dt.strftime("%Y-%m-%d"))
    rows = rows[rows["iso"].isin(set(want.index))]
    have = rows.groupby("iso").agg(q=("Quantity", "sum"), v=("GMV", "sum")).reindex(want.index, fill_value=0)
    diffs = [dict(date=d, file_units=int(want.loc[d, "q"]), stored_units=int(have.loc[d, "q"]), file_gmv=round(float(want.loc[d, "v"]), 2),
                  stored_gmv=round(float(have.loc[d, "v"]), 2)) for d in want.index
             if abs(want.loc[d, "q"] - have.loc[d, "q"]) > 0 or abs(want.loc[d, "v"] - have.loc[d, "v"]) > 0.5]
    deleted = set(m.loc[m["deleted"] == 1, "sku_id"])
    hid = rows[rows["SKU ID"].isin(deleted)]
    hidden = dict(units=int(hid["Quantity"].sum()), gmv=round(float(hid["GMV"].sum()), 2),
                  skus=sorted({re.sub(r"^Ugaoo\s+", "", str(n)).strip() for n in hid.loc[hid["Quantity"] > 0, "SKU Name"]}))
    exp = _exported_at(name) or datetime.datetime.now(datetime.timezone.utc)   # no time in the name: count it as exported now
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    STORE.set_day_sources({d: {"exported": exp.isoformat(timespec="seconds"), "file": os.path.basename(name or "")[:200], "uploaded_at": now}
                           for d in want.index})
    return dict(days=len(want), file_units=int(want["q"].sum()), file_gmv=round(float(want["v"].sum()), 2), mismatches=diffs,
                hidden=hidden, provisional=[d for d in want.index if not _settled(d, exp.isoformat())], settle_days=SETTLE_DAYS)


class H(http.server.BaseHTTPRequestHandler):
    server_version = "ZeptoTracker"
    sys_version = ""

    # ---- helpers
    def _send(self, code, body=b"", ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        tabs = getattr(self, "_sheet_tabs", None)
        if tabs and isinstance(obj, dict) and obj.get("ok"):   # an upload or edit that changed tables: copy them to the sheet
            obj["sheet_tables"] = sheet_backup_tables(tabs)
        self._send(code, json.dumps(obj, separators=(",", ":")).encode())

    def _file(self, body, fname, ctype):
        self._send(200, body, ctype, {"Content-Disposition": f'attachment; filename="{fname}"'})

    def _ip(self):
        fwd = self.headers.get("Cf-Connecting-Ip") or (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        return fwd or self.client_address[0]

    def authorized(self):
        # Hosted (or any request arriving through a proxy or tunnel) must log in. Your own computer, directly, need not.
        proxied = bool(self.headers.get("Cf-Connecting-Ip") or self.headers.get("X-Forwarded-For"))
        if not (HOSTED or proxied or os.environ.get("DASHBOARD_PASSWORD")):
            return True
        ip, now = self._ip(), time.time()
        n, since = FAILS.get(ip, (0, now))
        if now - since > FAIL_WINDOW:
            n, since = 0, now
        if n >= FAIL_LIMIT:
            self._send(429, b"Too many wrong passwords. Try again in a few minutes.", "text/plain", {"Retry-After": str(int(FAIL_WINDOW))})
            return False
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                given = base64.b64decode(h[6:]).decode().split(":", 1)[1]
                if hmac.compare_digest(given.encode(), password().encode()):
                    FAILS.pop(ip, None)
                    return True
                FAILS[ip] = (n + 1, since)
            except Exception:
                pass
        self._send(401, b"Login required", "text/plain", {"WWW-Authenticate": 'Basic realm="Zepto Sale Tracker"'})
        return False

    # ---- routes
    def do_GET(self):
        route = self.path.split("?")[0]
        if route == "/healthz":                      # for the hosting platform; shows nothing private
            try:
                STORE.ping()
                return self._send(200, b"ok", "text/plain")
            except Exception:
                return self._send(503, b"database unreachable", "text/plain")
        if not self.authorized():
            return
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        try:
            if route in ("/", "/index.html"):        # the only file this server hands out
                with open(os.path.join(ROOT, "index.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if route == "/api/data":
                return self._json(payload())
            if route == "/api/po/capabilities":     # tools/po_mail.py checks this before sending POs read from email
                return self._json({"mail_po": True})
            if route == "/api/growth":
                return self._json(growth_payload())
            if route == "/api/skucity":
                g = lambda k: q.get(k, [""])[0].strip()
                if not g("sku"):
                    raise ValueError("sku is required")
                for k in ("af", "at", "bf", "bt"):
                    datetime.date.fromisoformat(g(k))           # missing or bad dates answer 400 below
                return self._json(sku_cities(g("sku"), g("af"), g("at"), g("bf"), g("bt")))
            if route == "/api/citysales":
                g = lambda k: q.get(k, [""])[0].strip()
                for k in ("from", "to"):
                    datetime.date.fromisoformat(g(k))           # missing or bad dates answer 400 below
                return self._json(city_sales(g("from"), g("to")))
            if route == "/api/rtv":
                g = lambda k: q.get(k, [""])[0].strip()
                life = int(g("life") or RTV_LIFE)
                start = g("start") or "2026-11-28"
                datetime.date.fromisoformat(start)
                if not 1 <= life <= 60:
                    raise ValueError("life must be 1 to 60 days")
                return self._json(rtv_payload(life, start))
            if route == "/api/citytop":
                g = lambda k: q.get(k, [""])[0].strip()
                for k in ("from", "to"):
                    datetime.date.fromisoformat(g(k))
                ids = [s for s in g("skus").split(",") if s]
                return self._json(city_top(g("from"), g("to"), ids or None))
            if route == "/api/explain":
                day = q.get("day", [""])[0].strip()
                if day:
                    datetime.date.fromisoformat(day)        # a bad date answers 400 below
                return self._json(explain_day(day or None))
            if route == "/api/template":
                return self._file(*template("inventory" if q.get("kind", ["ads"])[0] == "inventory" else "ads"))
            if route == "/api/listing/export":
                return self._file(*export_listing())
            if route == "/api/master/export":
                return self._file(*export_master("csv" if q.get("fmt", ["xlsx"])[0] == "csv" else "xlsx"))
            if route == "/api/export":
                f, t = q["from"][0], q["to"][0]
                pd.Timestamp(f); pd.Timestamp(t)
                return self._file(*export_report("xlsx" if q.get("kind", ["lines"])[0] == "xlsx" else "lines", f, t))
        except Exception as e:
            return self._json({"ok": False, "error": str(e)}, 400)
        self._send(404, b"Not found", "text/plain")

    def do_POST(self):
        if not self.authorized():
            return
        route = self.path.split("?")[0]
        if route not in ("/api/upload", "/api/master", "/api/master/upload", "/api/sku", "/api/ads/upload", "/api/inventory/upload", "/api/performance/upload", "/api/listing/upload", "/api/po/upload", "/api/grn/upload", "/api/actions"):
            return self._json({"error": "not found"}, 404)
        dry = route == "/api/master/upload" and "mode=apply" not in self.path      # a preview changes nothing
        self._sheet_tabs = None if dry else SHEET_ROUTE_TABS.get(route)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if size > MAX_BODY:
                return self._json({"ok": False, "error": f"File is larger than {MAX_BODY // 1048576} MB"}, 413)
            raw = self.rfile.read(size)
            if route == "/api/master":
                return self._json({"ok": True, **save_master(json.loads(raw)["updates"])})
            if route == "/api/ads/upload":
                aq = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                return self._json({"ok": True, **upload_ads(raw, aq.get("from", [""])[0] or None, aq.get("to", [""])[0] or None)})
            if route == "/api/inventory/upload":
                dq = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("date", [""])[0]
                return self._json({"ok": True, **upload_inventory(raw, dq or None)})
            if route == "/api/performance/upload":
                dq = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("date", [""])[0]
                return self._json({"ok": True, **upload_performance(raw, dq or None)})
            if route == "/api/listing/upload":
                return self._json({"ok": True, **upload_listing(raw)})
            if route == "/api/po/upload":
                src = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("source", [""])[0]
                return self._json({"ok": True, **upload_po(raw, src)})
            if route == "/api/grn/upload":
                return self._json({"ok": True, **upload_grn(raw)})
            if route == "/api/actions":
                b = json.loads(raw)
                if b.get("action") == "delete":
                    STORE.delete_action(str(b.get("id", "")))
                    return self._json({"ok": True})
                return self._json({"ok": True, "row": save_action(b.get("row", {}))})
            if route == "/api/sku":
                b = json.loads(raw)
                act = b.get("action")
                if act == "add":
                    return self._json({"ok": True, **add_sku(b.get("sku_id"), b.get("name"), b.get("category"), b.get("lp"), b.get("sp"))})
                if act in ("delete", "restore"):
                    return self._json({"ok": True, **set_deleted(b.get("sku_id"), act == "delete")})
                raise ValueError("Unknown action")
            if route == "/api/master/upload":
                dry = "mode=apply" not in self.path
                return self._json({"ok": True, "dry": dry, **save_master(sheet_to_updates(raw), dry=dry)})
            self._json({"ok": True, **merge_upload(raw, urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", [""])[0])})
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 400)

    def log_message(self, *a):
        pass


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows True lets two servers share one port


if __name__ == "__main__":
    if HOSTED and not os.environ.get("DASHBOARD_PASSWORD"):
        sys.exit("DASHBOARD_PASSWORD must be set when the dashboard is hosted. Set it in your host's environment settings.")
    if HOSTED and STORE.kind != "mongo":
        sys.exit("MONGODB_URI must be set when the dashboard is hosted, because the host's disk is wiped on every deploy.")
    try:
        srv = Server((HOST, PORT), H)
    except OSError:
        sys.exit(f"Port {PORT} is already in use, so the dashboard is probably already running. Open {URL} in your browser, "
                 f"or stop the other copy first (close its terminal, or press Ctrl+C there).")
    with srv:
        print(f"\nZepto Sale Tracker running ({STORE.kind} storage) at:\n\n    {URL}\n", flush=True)
        if not HOSTED and not os.environ.get("NO_BROWSER"):
            webbrowser.open(URL)
        srv.serve_forever()
