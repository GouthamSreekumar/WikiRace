@echo off
setlocal
cd /d "%~dp0"

if not exist "%~dp0logs" mkdir "%~dp0logs"

echo Stopping any existing WikiRace server or tunnel...
call "%~dp0stop.bat" >nul 2>&1

echo Starting WikiRace server in background (http://127.0.0.1:8005)...
powershell -NoProfile -Command "Start-Process -FilePath 'python' -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8005','--workers','1','--ws','websockets','--ws-per-message-deflate','true','--proxy-headers' -WorkingDirectory '%~dp0' -WindowStyle Hidden -RedirectStandardOutput '%~dp0logs\server.out.log' -RedirectStandardError '%~dp0logs\server.err.log'"

powershell -NoProfile -Command "for ($i=0; $i -lt 30; $i++) { try { if ((Invoke-WebRequest -Uri 'http://127.0.0.1:8005/health' -UseBasicParsing -TimeoutSec 1).StatusCode -eq 200) { exit 0 } } catch {}; Start-Sleep -Milliseconds 250 }; exit 1"
if errorlevel 1 (
    echo ERROR: WikiRace server failed to start on port 8005. Check logs\server.err.log
    exit /b 1
)

echo Starting Cloudflare Tunnel in background (https://wikirace.gouthamsreekumar.dev)...
powershell -NoProfile -Command "Start-Process -FilePath 'cloudflared' -ArgumentList 'tunnel','--config','%~dp0cloudflared.yml','run','wikirace' -WorkingDirectory '%~dp0' -WindowStyle Hidden -RedirectStandardOutput '%~dp0logs\tunnel.out.log' -RedirectStandardError '%~dp0logs\tunnel.err.log'"

echo.
echo WikiRace is running silently in the background!
echo   Local:  http://127.0.0.1:8005
echo   Public: https://wikirace.gouthamsreekumar.dev
echo   Logs:   %~dp0logs\
echo Run stop.bat to stop both.
endlocal
