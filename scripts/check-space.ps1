<#
Checks a deployed Space end to end and prints what is wrong rather than just failing.

    .\scripts\check-space.ps1 -Url https://<user>-<space>.hf.space
#>
param([Parameter(Mandatory=$true)][string]$Url)

$ErrorActionPreference = "Continue"
$Url = $Url.TrimEnd('/')
$ok = $true

function Probe($name, $path, [scriptblock]$check) {
  Write-Host -NoNewline ("{0,-26}" -f $name)
  try {
    $r = Invoke-WebRequest -Uri "$Url$path" -UseBasicParsing -TimeoutSec 90
    $body = $r.Content | ConvertFrom-Json -ErrorAction SilentlyContinue
    $msg = & $check $r $body
    if ($msg) { Write-Host "FAIL  $msg" -ForegroundColor Red; $script:ok = $false }
    else { Write-Host "ok" -ForegroundColor Green }
  } catch {
    Write-Host "FAIL  $($_.Exception.Message)" -ForegroundColor Red
    $script:ok = $false
  }
}

Write-Host "Checking $Url"
Write-Host "(a sleeping Space takes ~30s to wake, so the first check is slow)"
Write-Host ""

Probe "health"      "/api/health" { param($r,$b) if ($r.StatusCode -ne 200) { "HTTP $($r.StatusCode)" } }
Probe "live page"   "/live"       { param($r,$b) if ($r.Content -notmatch "rila") { "page did not render" } }
Probe "ask"         "/api/ask?q=what+is+happening" { param($r,$b)
  if ($null -eq $b.findings) { "no findings field" }
  elseif ($b.searched_claims -eq 0) { "reachable, but the corpus is EMPTY - seed it (see below)" } }
Probe "digest"      "/api/digest" { param($r,$b) if ($null -eq $b.sections) { "no sections field" } }
Probe "live feed"   "/api/live"   { param($r,$b) if ($null -eq $b.findings) { "no findings field" } }

Write-Host ""
if ($ok) {
  Write-Host "All good. Share: $Url/live" -ForegroundColor Green
} else {
  Write-Host "Something is off. Check the Space's Logs tab in the Hugging Face UI." -ForegroundColor Yellow
  Write-Host "Empty corpus? Point a local run at the same database and seed it:"
  Write-Host '  $env:DATABASE_URL="<your neon url>"; python -m app.cli link "jay"; python -m app.cli live-demo "jay"'
}
