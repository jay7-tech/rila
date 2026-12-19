<#
Builds the Hugging Face Space image locally and smoke-tests it, so a broken image is found here
rather than after a 15-minute build on Hugging Face.

    .\scripts\test-space.ps1

It uses a throwaway SQLite database inside the container, so it touches nothing real. It does not
need a Groq key: it only checks that the image boots, serves the page and answers the API.
#>
param([int]$Port = 7861, [switch]$KeepRunning)

$ErrorActionPreference = "Stop"
# PowerShell 7.3+ turns a native command's non-zero exit into a terminating error, which makes
# "remove the container if it happens to exist" fatal on the very first run. Exit codes are checked
# explicitly below instead.
$PSNativeCommandUseErrorActionPreference = $false

$root = Split-Path -Parent $PSScriptRoot
$name = "rila-space-test"

function Remove-TestContainer {
    docker rm -f $name *> $null
}

Push-Location $root
try {
  Write-Host "Building the Space image (first run pulls apt and pip layers, ~5-10 min)..."
  docker build -f deploy/space/Dockerfile -t rila-space:test .
  if ($LASTEXITCODE -ne 0) { throw "The Space image did not build. Hugging Face would fail the same way." }

  Remove-TestContainer
  Write-Host "Starting it on port $Port..."
  # A Space has no persistent database, so this proves the image boots without one.
  docker run -d --name $name -p "${Port}:7860" `
    -e "DATABASE_URL=sqlite:////tmp/space-test.db" `
    -e "PUBLIC_URL=http://localhost:$Port" `
    -e "WATCH_INTERVAL_SECONDS=0" `
    rila-space:test | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "Could not start the container. Is port $Port already in use? Pass -Port <other>." }

  Write-Host "Waiting for it to come up..."
  $up = $false
  foreach ($i in 1..60) {
    Start-Sleep -Seconds 3
    try {
      $r = Invoke-WebRequest -Uri "http://localhost:$Port/api/health" -UseBasicParsing -TimeoutSec 5
      if ($r.StatusCode -eq 200) { $up = $true; break }
    } catch { }
  }
  if (-not $up) {
    Write-Host "It never became healthy. Last 40 log lines:" -ForegroundColor Red
    docker logs --tail 40 $name
    throw "The Space image boots but does not serve. Fix this before pushing."
  }

  $fail = $false
  foreach ($path in @("/api/health", "/live", "/api/ask?q=test", "/api/digest", "/api/live")) {
    try {
      $r = Invoke-WebRequest -Uri "http://localhost:$Port$path" -UseBasicParsing -TimeoutSec 30
      Write-Host ("  {0,-26} {1}" -f $path, $r.StatusCode) -ForegroundColor Green
    } catch {
      Write-Host ("  {0,-26} FAILED: {1}" -f $path, $_.Exception.Message) -ForegroundColor Red
      $fail = $true
    }
  }

  Write-Host ""
  if ($fail) {
    docker logs --tail 40 $name
    throw "Some endpoints failed. Do not push yet."
  }
  Write-Host "The Space image works. Safe to push." -ForegroundColor Green
  Write-Host "Look at it: http://localhost:$Port/live"
}
finally {
  Pop-Location
  if (-not $KeepRunning) {
    Remove-TestContainer
    Write-Host "(test container removed; pass -KeepRunning to leave it up)"
  }
}
