$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$uvicornArgs = @(
    "-m", "uvicorn", "app.main:app",
    "--host", "127.0.0.1",
    "--port", "8005",
    "--workers", "1",
    "--ws", "websockets",
    "--ws-per-message-deflate", "true",
    "--proxy-headers"
)

Write-Host "Starting WikiRace server on http://127.0.0.1:8005 ..." -ForegroundColor Cyan
$server = Start-Process -FilePath "python" -ArgumentList $uvicornArgs -NoNewWindow -PassThru

try {
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8005/health" -UseBasicParsing -TimeoutSec 1
            if ($resp.StatusCode -eq 200) { break }
        } catch {
            Start-Sleep -Milliseconds 250
        }
    }

    Write-Host "Starting Cloudflare Tunnel -> https://wikirace.gouthamsreekumar.dev ..." -ForegroundColor Green
    & cloudflared tunnel --config (Join-Path $PSScriptRoot "cloudflared.yml") run wikirace
}
finally {
    if ($server -and -not $server.HasExited) {
        Write-Host "Stopping WikiRace server..." -ForegroundColor Yellow
        Stop-Process -Id $server.Id -Force
    }
}
