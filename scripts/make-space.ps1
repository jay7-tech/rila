<#
Assembles a Hugging Face Space repo from this one, into a sibling folder, and commits it.

A Space is its own git repo with the Dockerfile at the root, so it cannot just be this repository:
docker-compose.yml, the tests, eval cases and the launcher do not belong there, and the Dockerfile
has to be the Space variant that listens on 7860.

    .\scripts\make-space.ps1                      # build ..\rila-space and commit
    .\scripts\make-space.ps1 -Remote https://huggingface.co/spaces/<user>/<space>   # and push

Run it again after any change to app/ or web/ to refresh the Space and push an update.
#>
param(
  [string]$Target = "",
  [string]$Remote = "",
  [switch]$Push
)

$ErrorActionPreference = "Stop"
# git writes progress to stderr, which PowerShell 7.3+ would otherwise treat as a fatal error.
$PSNativeCommandUseErrorActionPreference = $false

$root = Split-Path -Parent $PSScriptRoot
if (-not $Target) { $Target = Join-Path (Split-Path -Parent $root) "rila-space" }

Write-Host "Source : $root"
Write-Host "Target : $Target"

if (-not (Test-Path (Join-Path $root "deploy\space\Dockerfile"))) {
  throw "deploy\space\Dockerfile is missing. Are you running this from inside the rila repo?"
}

New-Item -ItemType Directory -Force -Path $Target | Out-Null

# Code the Space needs. Everything else (tests, eval, compose, launcher) stays out: a Space builds
# faster and leaks less when it only carries what it runs.
$dirs = @("app", "web", "migrations")
foreach ($d in $dirs) {
  $dest = Join-Path $Target $d
  if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
  Copy-Item (Join-Path $root $d) $dest -Recurse
  # __pycache__ bloats the push and can carry stale bytecode into the image.
  Get-ChildItem $dest -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force
}

Copy-Item (Join-Path $root "alembic.ini")       (Join-Path $Target "alembic.ini")      -Force
Copy-Item (Join-Path $root "requirements.txt")  (Join-Path $Target "requirements.txt") -Force
Copy-Item (Join-Path $root "deploy\space\Dockerfile") (Join-Path $Target "Dockerfile") -Force
Copy-Item (Join-Path $root "deploy\space\README.md")  (Join-Path $Target "README.md")  -Force

@"
__pycache__/
*.pyc
.env
.env.*
*.db
data/
"@ | Set-Content -Path (Join-Path $Target ".gitignore") -Encoding utf8

# A stray .env in the Space repo would be published to anyone who can see the Space.
foreach ($leak in @(".env", "cookies")) {
  $p = Join-Path $Target $leak
  if (Test-Path $p) { Remove-Item $p -Recurse -Force; Write-Host "Removed $leak from the Space copy." }
}

Push-Location $Target
try {
  if (-not (Test-Path ".git")) { git init -q -b main }
  git add -A
  $staged = git diff --cached --name-only
  if ($staged) {
    git -c user.email="space@local" -c user.name="rila" commit -q -m "Rila Live: deploy $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
    Write-Host "Committed $(($staged | Measure-Object).Count) file(s)."
  } else {
    Write-Host "Nothing changed since the last run."
  }

  if ($Remote) {
    if (git remote | Select-String -Quiet '^origin$') { git remote set-url origin $Remote }
    else { git remote add origin $Remote }
    Write-Host "Remote set to $Remote"
  }

  if ($Push -or $Remote) {
    if (-not (git remote | Select-String -Quiet '^origin$')) {
      throw "No remote. Re-run with -Remote https://huggingface.co/spaces/<user>/<space>"
    }
    Write-Host "Pushing. Username = your Hugging Face username, password = an access token with write scope."
    git push -u origin main
    if ($LASTEXITCODE -ne 0) { throw "Push failed. Check the Space URL and that your token has write scope." }
    Write-Host "Pushed. The Space builds now; first build takes 10-15 minutes."
  } else {
    Write-Host ""
    Write-Host "Ready at $Target. To publish:"
    Write-Host "  .\scripts\make-space.ps1 -Remote https://huggingface.co/spaces/<user>/<space>"
  }
}
finally { Pop-Location }
