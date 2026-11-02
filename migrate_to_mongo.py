"""One-time copy of your CSV data (data/*.csv) into MongoDB.

    set MONGODB_URI=mongodb+srv://USER:PASSWORD@CLUSTER.mongodb.net/     (Windows PowerShell:  $env:MONGODB_URI="...")
    python migrate_to_mongo.py

Safe to run again: sales are replaced date by date, so nothing is duplicated.
"""
import os, sys
import pandas as pd
from storage import CsvStore, MongoStore

ROOT = os.path.dirname(os.path.abspath(__file__))


def migrate(src, dst):
    sales = pd.read_csv(src.sales)
    dates = dst.merge_upload(sales)
    print(f"sales: {len(dates)} days copied")
    m = src.master()
    dst.save_master(m, [])
    print(f"price list: {len(m)} SKUs copied")
    h = src.hist()
    dst.load_history_rows(h)
    print(f"monthly history: {sum(len(v) for v in h.values())} rows copied")
    dst.set_day_sources(src.day_sources())
    if os.path.exists(src.log_f):
        log = pd.read_csv(src.log_f)
        if len(dst.db.mapping_log.find_one({}) or []) == 0:
            dst.load_log_rows(log)
        print(f"mapping log: {len(log)} entries")
    a, b = src.facts(), dst.facts()
    ok = (a.days == b.days and len(a.rows) == len(b.rows) and a.rows["Quantity"].sum() == b.rows["Quantity"].sum() and a.rows["GMV"].sum() == b.rows["GMV"].sum()
          and sorted(a.names.index) == sorted(b.names.index) and sorted(a.cities) == sorted(b.cities))
    print(f"check: {len(b.days)} days, {len(b.rows)} sales lines, {int(b.rows['Quantity'].sum())} units, {len(b.names)} SKUs, {len(b.cities)} cities ->", "MATCHES the CSV data" if ok else "DOES NOT MATCH, do not go live")
    return ok


if __name__ == "__main__":
    uri = os.environ.get("MONGODB_URI") or (sys.argv[1] if len(sys.argv) > 1 else "")
    if not uri:
        sys.exit("Set MONGODB_URI first (your MongoDB Atlas connection string).")
    sys.exit(0 if migrate(CsvStore(ROOT), MongoStore(uri, os.environ.get("MONGODB_DB", "zepto_tracker"))) else 1)
