@echo off
setlocal

echo Stopping WikiRace server (port 8005)...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name = 'python.exe'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*uvicorn*' -and $_.CommandLine -like '*app.main:app*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8005 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"

echo Stopping WikiRace Cloudflare tunnel...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name = 'cloudflared.exe'\" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -like '*wikirace*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

taskkill /FI "WINDOWTITLE eq WikiRace-Server*" /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq WikiRace-Tunnel*" /F >nul 2>&1

echo WikiRace server and tunnel stopped.
endlocal
