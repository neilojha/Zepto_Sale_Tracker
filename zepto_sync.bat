@echo off
rem One sync of Zepto POs and GRNs into the dashboard: portal downloads in data\portal_drop, PO emails, GRN receipt emails.
rem Task Scheduler runs this every 20 minutes (set up by install_sync_task.bat). Double-click it to run a sync now.
rem What each run did is in data\sync_log.txt.
cd /d "%~dp0"
".venv\Scripts\python.exe" tools\zepto_sync.py %*
