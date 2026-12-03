@echo off
rem Sets up Windows Task Scheduler to run zepto_sync.bat every 20 minutes while you are signed in to this PC.
rem It runs without opening a window. Run this file again to update the task; run it with "remove" to delete the task.
cd /d "%~dp0"
set TASK=Zepto PO GRN sync
if /i "%~1"=="remove" (
  schtasks /Delete /TN "%TASK%" /F
  goto :eof
)
schtasks /Create /TN "%TASK%" /SC MINUTE /MO 20 /F /TR "conhost.exe --headless \"%~dp0zepto_sync.bat\""
if errorlevel 1 (
  echo Could not create the task.
  goto :eof
)
rem Windows stops or skips a task on battery by default. Allow it to run and keep running on battery.
powershell -NoProfile -Command "Set-ScheduledTask -TaskName '%TASK%' -Settings (New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries)" >nul
if errorlevel 1 (
  echo The task was created, but its battery settings could not be changed.
)
echo.
echo The task "%TASK%" now runs zepto_sync.bat every 20 minutes.
echo First, one run that looks back 14 days in Gmail:
call "%~dp0zepto_sync.bat" --days 14
