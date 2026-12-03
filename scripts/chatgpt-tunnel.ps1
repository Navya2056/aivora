# Open or close the public tunnel ChatGPT uses to reach AIVORA.
#
#   powershell -File scripts\chatgpt-tunnel.ps1          # start: prints the URL for the ChatGPT plugin
#   powershell -File scripts\chatgpt-tunnel.ps1 -Stop    # stop: AIVORA is no longer reachable from the internet
#
# Only the OAuth pages and /chatgpt/mcp/ are reachable through the tunnel (see app/chatgpt_connector.py);
# the dashboard and REST API stay local. The address changes every time the tunnel starts, so update the
# AIVORA plugin's server URL in ChatGPT (Plugins -> AIVORA -> Settings) after starting it.
param([switch]$Stop)

$log = Join-Path $env:USERPROFILE ".aivora\tunnel.log"

function Get-Tunnel {
    Get-CimInstance Win32_Process -Filter "name = 'cloudflared.exe'" |
        Where-Object { $_.CommandLine -match "127\.0\.0\.1:8000" }
}

if ($Stop) {
    $t = Get-Tunnel
    if ($t) { $t | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; "Tunnel stopped. ChatGPT can no longer reach AIVORA." }
    else { "No tunnel was running." }
    return
}

try { Invoke-WebRequest http://127.0.0.1:8000/health -UseBasicParsing -TimeoutSec 5 | Out-Null }
catch { "AIVORA is not running on 127.0.0.1:8000. Start it first."; exit 1 }

if (Get-Tunnel) { "A tunnel is already running. Run with -Stop first to get a new one."; exit 1 }

$cf = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $cf) { $cf = "C:\Program Files (x86)\cloudflared\cloudflared.exe" }
if (-not (Test-Path $cf)) { "cloudflared is not installed (winget install Cloudflare.cloudflared)."; exit 1 }

Remove-Item $log -ErrorAction SilentlyContinue
Start-Process -FilePath $cf -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8000" `
    -WindowStyle Hidden -RedirectStandardError $log -RedirectStandardOutput "$log.out"

$url = $null
for ($i = 0; $i -lt 30 -and -not $url; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $log) {
        $m = Select-String -Path $log -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
        if ($m) { $url = $m.Matches[0].Value }
    }
}
if (-not $url) { "Tunnel did not start in 30 seconds. See $log"; exit 1 }

$mcp = "$url/chatgpt/mcp/"
try { Set-Clipboard -Value $mcp } catch {}
""
"Tunnel is open. ChatGPT plugin server URL (copied to clipboard):"
"  $mcp"
""
"In ChatGPT: Plugins -> AIVORA -> Settings -> paste the URL, then Connect if asked."
"Close it when done:  powershell -File scripts\chatgpt-tunnel.ps1 -Stop"
