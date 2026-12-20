<#
Checks a deployed instance end to end and prints what is wrong rather than just failing.

    .\scripts\check-space.ps1 -Url https://rila-live.onrender.com
#>
param([Parameter(Mandatory=$true)][string]$Url)

$ErrorActionPreference = "Continue"
$Url = $Url.TrimEnd('/')
$ok = $true

# $Json says whether to parse the body. The live page is HTML, and running it through
# ConvertFrom-Json reports "Invalid JSON primitive" as though the page were broken when it is fine.
function Probe($name, $path, [scriptblock]$check, [switch]$Json) {
  Write-Host -NoNewline ("{0,-26}" -f $name)
  try {
    $r = Invoke-WebRequest -Uri "$Url$path" -UseBasicParsing -TimeoutSec 120
    $body = $null
    if ($Json) {
      try { $body = $r.Content | ConvertFrom-Json }
      catch { Write-Host "FAIL  response was not JSON"; $script:ok = $false; return }
    }
    $msg = & $check $r $body
    if ($msg) { Write-Host "FAIL  $msg" -ForegroundColor Red; $script:ok = $false }
    else { Write-Host "ok" -ForegroundColor Green }
  } catch {
    Write-Host "FAIL  $($_.Exception.Message)" -ForegroundColor Red
    $script:ok = $false
  }
}

Write-Host "Checking $Url"
Write-Host "(a sleeping free instance takes 30-60s to wake, so the first check is slow)"
Write-Host ""

Probe "health"      "/api/health" { param($r,$b) if ($r.StatusCode -ne 200) { "HTTP $($r.StatusCode)" } } -Json
Probe "live page"   "/live"       { param($r,$b)
  if ($r.Content -notmatch "rila/live") { "the page did not render" }
  elseif ($r.Content -notmatch "tabBrief") { "the page rendered but its script is missing" } }
Probe "ask"         "/api/ask?q=what+is+happening" { param($r,$b)
  if ($null -eq $b.findings) { "no findings field" }
  elseif ($b.searched_claims -eq 0) { "reachable, but the corpus is EMPTY - seed it (see below)" } } -Json
Probe "digest"      "/api/digest" { param($r,$b) if ($null -eq $b.sections) { "no sections field" } } -Json
Probe "live feed"   "/api/live"   { param($r,$b) if ($null -eq $b.findings) { "no findings field" } } -Json
Probe "instance mode" "/api/live/status" { param($r,$b)
  if ($null -eq $b.ingest_enabled) { "no status field" }
  else {
    Write-Host -NoNewline ("ingest={0} discovery={1} queued={2}  " -f $b.ingest_enabled, $b.discovery_enabled, $b.queued)
    $null
  } } -Json

Write-Host ""
if ($ok) {
  Write-Host "All good. Share: $Url/live" -ForegroundColor Green
} else {
  Write-Host "Something is off. Open the service's Logs tab in the Render dashboard." -ForegroundColor Yellow
  Write-Host "Empty corpus? Point a local run at the same database and seed it:"
  Write-Host '  $env:DATABASE_URL="<your neon url>"; python -m app.cli link "jay"; python -m app.cli live-demo "jay"'
}
