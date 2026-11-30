"""The DSD cities: store POs from these city codes count as fully delivered (no GRN email comes for them).

    .venv\\Scripts\\python tools\\dsd_cities.py                 list the cities
    .venv\\Scripts\\python tools\\dsd_cities.py add NEW          add a city code, e.g. BLR (the code in the store code: BLR073)
    .venv\\Scripts\\python tools\\dsd_cities.py remove NEW       take a city back to GRN emails

Changes apply to the dashboard at once on this computer, and on Render once the database is shared (same database).
"""
import os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import serve
from storage import make_store

serve._load_dotenv(os.path.join(ROOT, ".env"))
STORE = serve.STORE = make_store(ROOT)


def main(a):
    cities = serve.dsd_cities()
    if not a or a[0] == "list":
        print("DSD cities:", ", ".join(cities))
    elif a[0] in ("add", "remove") and len(a) == 2:
        code = a[1].strip().upper()
        if not code.isalpha() or len(code) != 3:
            sys.exit("A city code is 3 letters, like IDR.")
        if a[0] == "add":
            if code in cities:
                sys.exit(f"{code} is already a DSD city.")
            cities = cities + [code]
        else:
            if code not in cities:
                sys.exit(f"{code} is not a DSD city.")
            cities = [c for c in cities if c != code]
        STORE.set_setting("dsd_cities", cities)
        print(f"{a[0].capitalize()}ed {code}. DSD cities now: {', '.join(cities)}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
