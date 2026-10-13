# Taking the Zepto Sale Tracker live

The live dashboard keeps all its data in MongoDB and runs on a hosting service, so it stays up without your computer.
Running it on your own computer still works exactly as before (`python serve.py`, data in `data/*.csv`).

You need two free accounts: **MongoDB Atlas** (the database) and **Render** (the web host). Render reads the code from a private **GitHub** repository.

## 1. Create the database (MongoDB Atlas, about 5 minutes)

1. Sign up at cloud.mongodb.com and create a free **M0** cluster. Pick a region close to you (Mumbai).
2. **Database Access** > add a database user with a password. Choose "Read and write to any database".
3. **Network Access** > Add IP Address > **Allow access from anywhere** (0.0.0.0/0). Render has no fixed address. The database is still protected by the user and password, and the dashboard by its own login.
4. **Connect** > Drivers > copy the connection string. It looks like
   `mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority`
   Put your real password in place of `PASSWORD`.

### Check the connection first

Before copying any data, make sure the connection string works:

```powershell
$env:MONGODB_URI = "mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority"
.\.venv\Scripts\python check_mongo.py
```

It says `OK: connected and logged in.` and `OK: this user can write data.`, or tells you in plain words what to fix. The usual causes are the wrong password, special characters in the password that need URL-encoding, or Network Access in Atlas not yet allowing your address.

## 2. Copy your current data into it (once)

In PowerShell, in the project folder:

```powershell
$env:MONGODB_URI = "mongodb+srv://USER:PASSWORD@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority"
.\.venv\Scripts\python migrate_to_mongo.py
```

It prints how many days, sales lines, SKUs and cities it copied and ends with
`MATCHES the CSV data`. If it says `DOES NOT MATCH`, do not go live; tell me.
It is safe to run again.

Want to try the live database from your own computer first? In the same PowerShell window run `.\.venv\Scripts\python serve.py`. It now reads and writes MongoDB.

## 3. Put the code on GitHub (private repository)

Create a **private** repository, then push this folder. `data/` is excluded on purpose, so your sales never leave your computer through GitHub.

## 4. Deploy on Render

1. render.com > New > **Blueprint** > pick the repository. It reads `render.yaml`.
2. When asked for `MONGODB_URI`, paste the connection string from step 1.
3. `DASHBOARD_PASSWORD` is generated for you. Read it under the service's **Environment** tab.
4. After the first deploy, open `https://zepto-sale-tracker.onrender.com` (or the address Render shows) and sign in with any username and that password.

The free Render plan goes to sleep after about 15 minutes without visits and takes about 30 seconds to wake. The paid plan stays awake.

## Day to day

* Upload each day's sales CSV in the dashboard, exactly as now. It goes straight into MongoDB.
* Edits on the Mapping tab are saved in MongoDB. The change log is the `mapping_log` collection and the last 50 price lists are kept in `master_backups`.
* MongoDB Atlas free clusters are not backed up automatically. In Atlas you can export, or upgrade for continuous backups.
* To change the password, edit `DASHBOARD_PASSWORD` under Environment on Render and redeploy.

## What protects the live site

* Every page and download needs the password. Ten wrong tries from one address lock it out for five minutes.
* The server hands out only the dashboard page. Sales files, the code and the password are never downloadable.
* It refuses to start on a host unless a password and a database are set.
* Render serves it over HTTPS.

## What the Growth Control Tower stores

Advertising rows, stock snapshots and the Action tracker are saved with the rest of your data (MongoDB when live, `data/*.csv` on your computer). Upload them from the **Ads** and **Inventory** tabs; the tracker lives on the **Actions** tab, so everyone who opens the live dashboard sees the same actions. Per-SKU Target ROAS and daily unit targets are edited on the **Mapping** tab.

## Checking the code

`python test_storage.py` loads your real data into a test copy of MongoDB and checks that every figure, download and edit matches the CSV version.
