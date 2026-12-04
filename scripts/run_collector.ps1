# Runs the Advantage Lab collector every few minutes until you close this window or press Ctrl+C.
# Each run decides for itself what's due, so running it often doesn't spend extra Odds API credits.
#
# From the repo folder:
#   powershell -ExecutionPolicy Bypass -File scripts\run_collector.ps1
# Log: data\collector.log
#
# Stop this loop once the Cloud Run Job collector is running, so the two don't both pull.

param([int]$Minutes = 5)

Set-Location (Split-Path $PSScriptRoot -Parent)
$env:PYTHONIOENCODING = "utf-8"
New-Item -ItemType Directory -Force data | Out-Null

while ($true) {
    $start = Get-Date
    Write-Host "==== Collector run at $($start.ToString('yyyy-MM-dd HH:mm:ss'))"
    uv run --quiet python -m advantagelab.collector --log data\collector.log
    if ($LASTEXITCODE -ne 0) { Write-Host "The collector exited with code $LASTEXITCODE. Trying again next round." }
    $elapsed = ((Get-Date) - $start).TotalSeconds
    $wait = [Math]::Max(10, $Minutes * 60 - $elapsed)
    Write-Host "Next run in $([int]$wait) s. Press Ctrl+C to stop."
    Start-Sleep -Seconds $wait
}
