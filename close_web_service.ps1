$ErrorActionPreference = "Continue"

$listeners = @(Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)
if ($listeners.Count -eq 0) {
    Write-Host "[AIResourceAgent] Web service is not running (port 8765 is not listening)."
    exit 0
}

foreach ($listener in $listeners) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)" -ErrorAction SilentlyContinue
    if ($process -and $process.CommandLine -match "aira\.web") {
        Write-Host "[AIResourceAgent] Stopping Web service process $($process.ProcessId)..."
        Stop-Process -Id $process.ProcessId -Force -ErrorAction Continue
    }
    else {
        Write-Host "[AIResourceAgent] Port 8765 belongs to another process (PID $($listener.OwningProcess)); leaving it untouched."
    }
}

Start-Sleep -Seconds 1
$remaining = @(Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)
if ($remaining.Count -eq 0) {
    Write-Host "[AIResourceAgent] Web service stopped; port 8765 is free."
    exit 0
}

Write-Host "[AIResourceAgent] Port 8765 is still listening."
exit 1
