<#
Run any Rila command against the hosted (Neon) database, without pasting a connection string.

Setup, once:
    copy .env.cloud.example .env.cloud
    notepad .env.cloud            # paste your Neon URL into DATABASE_URL

Then:
    .\cloud.ps1 status                      what is in the hosted corpus
    .\cloud.ps1 digest                      the briefing, as the live site sees it
    .\cloud.ps1 find "Bengaluru traffic"    search for videos, queue them
    .\cloud.ps1 watch add "flooding" --place Bengaluru
    .\cloud.ps1 worker                      process the queue (Ctrl-C to stop)
    .\cloud.ps1 seed / .\cloud.ps1 unseed   add / remove the demo claims
    .\cloud.ps1 cli <anything>              any other app.cli command

Your local Docker stack is untouched: the hosted URL is passed per command, never written to .env.
.env.cloud is git-ignored.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true, Position = 0)]
  [ValidateSet("status", "digest", "find", "add", "watch", "worker", "seed", "unseed", "link", "doctor", "cli", "shell")]
  [string]$Command,

  [Parameter(ValueFromRemainingArguments = $true)]
  [string[]]$Rest
)

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false
$root = $PSScriptRoot
Set-Location $root

# --- is Docker actually up? ---------------------------------------------------------------------
# Without this the failure surfaces as a named-pipe error that says nothing about the real cause.
docker info *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "Docker is not running." -ForegroundColor Red
  Write-Host "Start Docker Desktop, wait for the whale icon to stop animating, then run this again."
  exit 1
}

# --- the connection string, read once from a git-ignored file ---------------------------------
$cloudEnv = Join-Path $root ".env.cloud"
if (-not (Test-Path $cloudEnv)) {
  Write-Host "No .env.cloud yet. Create it once:" -ForegroundColor Yellow
  Write-Host "    copy .env.cloud.example .env.cloud"
  Write-Host "    notepad .env.cloud     # paste your Neon URL after DATABASE_URL="
  exit 1
}

$dbUrl = $null
$userName = "jay"
foreach ($line in Get-Content $cloudEnv) {
  $t = $line.Trim()
  if (-not $t -or $t.StartsWith("#")) { continue }
  $k, $v = $t -split "=", 2
  switch ($k.Trim()) {
    "DATABASE_URL" { $dbUrl = $v.Trim().Trim('"').Trim("'").Trim('<', '>') }
    "RILA_USER"    { if ($v.Trim()) { $userName = $v.Trim().Trim('"') } }
  }
}
if (-not $dbUrl -or $dbUrl -notlike "postgres*") {
  throw "DATABASE_URL in .env.cloud is missing or does not start with postgresql://"
}
# channel_binding is not supported by psycopg2 and only produces a confusing connection error.
if ($dbUrl -match "channel_binding") {
  $dbUrl = ($dbUrl -replace "[?&]channel_binding=[^&]*", "")
  if ($dbUrl -notmatch "\?") { $dbUrl = $dbUrl -replace "&", "?" }
  Write-Host "(dropped channel_binding from the URL; psycopg2 does not support it)" -ForegroundColor DarkGray
}

$target = if ($dbUrl -match "@([^/?]+)") { $matches[1] } else { "the hosted database" }
Write-Host "-> $target" -ForegroundColor DarkGray

function Invoke-Rila([string[]]$cliArgs, [switch]$Interactive) {
  # --no-deps matters: without it Compose starts the LOCAL Postgres and migrate containers as
  # declared dependencies, which these commands never touch because they talk to the hosted database.
  $common = @("compose", "run", "--rm", "--no-deps",
              "-e", "DATABASE_URL=$dbUrl", "-e", "RUN_MIGRATIONS=1",
              "-e", "INGEST_ENABLED=1", "--entrypoint", "python")
  if (-not $Interactive) { $common += "-T" }
  & docker @common "api" @cliArgs
  $code = $LASTEXITCODE
  if ($code -eq 130 -or $code -eq -1073741510) { return }   # Ctrl-C is how you stop the worker
  if ($code -ne 0) { throw "Command failed (exit $code). Run '.\cloud.ps1 doctor' to check the connection." }
}

switch ($Command) {
  "status"  { Invoke-Rila @("-m", "app.cli", "status") }
  "doctor"  { Invoke-Rila @("-m", "app.cli", "doctor") }
  "digest"  { Invoke-Rila (@("-m", "app.cli", "live-digest") + $Rest) }
  "link"    { Invoke-Rila @("-m", "app.cli", "link", $userName) }
  "seed"    { Invoke-Rila @("-m", "app.cli", "link", $userName)
              Invoke-Rila @("-m", "app.cli", "live-demo", $userName) }
  "unseed"  { Invoke-Rila @("-m", "app.cli", "live-demo", $userName, "--clear") }
  "find"    {
      if (-not $Rest) { throw 'Give a search: .\cloud.ps1 find "Bengaluru traffic today"' }
      # --queue by default: finding videos and not ingesting them is almost never what you meant.
      $a = @("-m", "app.cli", "live-discover") + $Rest
      if ($Rest -notcontains "--queue" -and $Rest -notcontains "--no-queue") { $a += "--queue" }
      # Only claim something was queued if it was. Saying "Queued." after a failed search sends you
      # looking at the worker when the problem was upstream of it.
      try {
        Invoke-Rila ($a | Where-Object { $_ -ne "--no-queue" })
        Write-Host ""
        Write-Host "Queued. Nothing processes them until a worker runs:  .\cloud.ps1 worker" -ForegroundColor Yellow
      } catch {
        Write-Host ""
        Write-Host "Nothing was queued." -ForegroundColor Red
      }
  }
  "add"     {
      if (-not $Rest) { throw 'Give one or more links: .\cloud.ps1 add "https://www.youtube.com/watch?v=..."' }
      Invoke-Rila (@("-m", "app.cli", "live-add") + $Rest)
      Write-Host ""
      Write-Host "A running worker picks these up within seconds:  .\cloud.ps1 worker" -ForegroundColor Yellow
  }
  "watch"   { Invoke-Rila (@("-m", "app.cli", "live-watch") + $Rest) }
  "worker"  {
      Write-Host "Processing the hosted queue. A minute or two per clip, mostly transcription."
      Write-Host "Ctrl-C to stop; anything half-done is retried, not lost." -ForegroundColor DarkGray
      Invoke-Rila @("-m", "app.main", "worker") -Interactive
  }
  "shell"   { Invoke-Rila @("-m", "app.cli", "--help") }
  "cli"     {
      if (-not $Rest) { throw 'Give a command: .\cloud.ps1 cli live-digest --hours 6' }
      Invoke-Rila (@("-m", "app.cli") + $Rest)
  }
}
