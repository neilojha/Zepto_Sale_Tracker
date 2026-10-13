"""Checks your MongoDB connection string before you migrate or deploy.

    $env:MONGODB_URI = "mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority"
    python check_mongo.py

It prints what went wrong in plain words and never prints your password.
"""
import os, re, sys

uri = (os.environ.get("MONGODB_URI") or (sys.argv[1] if len(sys.argv) > 1 else "")).strip()
if not uri:
    sys.exit("MONGODB_URI is not set. Set it to your Atlas connection string first (see DEPLOY.md, step 1).")
if not uri.startswith(("mongodb://", "mongodb+srv://")):
    sys.exit("The connection string must start with mongodb+srv:// (Atlas) or mongodb://. Copy it again from Atlas > Connect > Drivers.")
if "<password>" in uri or "PASSWORD@" in uri or "<db_password>" in uri:
    sys.exit("The connection string still has the placeholder password. Replace it with your database user's real password.")
shown = re.sub(r"//([^:/@]+):[^@]*@", r"//\1:*****@", uri)
print("Connecting to", shown)

from pymongo import MongoClient
from pymongo.errors import ConfigurationError, OperationFailure, ServerSelectionTimeoutError

try:
    client = MongoClient(uri, serverSelectionTimeoutMS=10000)
    client.admin.command("ping")
except OperationFailure as e:
    sys.exit("Connected, but the login was refused. Check the database user's name and password, and that the password's special characters "
             "(@ : / ? # %) are URL-encoded in the string. Details: " + str(e)[:160])
except ServerSelectionTimeoutError:
    sys.exit("Could not reach the cluster within 10 seconds. In Atlas, open Network Access and allow access from anywhere (0.0.0.0/0), "
             "wait a minute for it to apply, and check that this computer is online.")
except ConfigurationError as e:
    sys.exit("The connection string could not be read (often a wrong cluster address). Copy it again from Atlas. Details: " + str(e)[:160])
except Exception as e:
    sys.exit("Unexpected problem: " + str(e)[:200])

db = client[os.environ.get("MONGODB_DB", "zepto_tracker")]
try:
    names = db.list_collection_names()
    print("OK: connected and logged in.")
    print(f"Database '{db.name}' has {len(names)} collection(s)" + (": " + ", ".join(sorted(names)) if names else " (empty, as expected before the migration)."))
    db["_connection_check"].insert_one({"ok": True})
    db["_connection_check"].drop()
    print("OK: this user can write data.")
except OperationFailure as e:
    sys.exit("Connected, but this user cannot write. In Atlas > Database Access, give the user 'Read and write to any database'. Details: " + str(e)[:160])
print("\nNext: python migrate_to_mongo.py")
