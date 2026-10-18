<#
.SYNOPSIS
  Remy self-contained installer for Windows (PowerShell 5.1+).

  stable:   Set-ExecutionPolicy Bypass -Scope Process -Force
            irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex
  nightly:  $env:REMY_CHANNEL='nightly'
            Set-ExecutionPolicy Bypass -Scope Process -Force
            irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex

  With parameters (save the file first):
    powershell -ExecutionPolicy Bypass -File install.ps1 -Channel nightly

Trust note: piping a downloaded script into iex executes it with YOUR user
privileges. This script only reads/writes inside your home directory, never
asks for elevation, only downloads from github.com over HTTPS (TLS 1.2+),
verifies SHA-256 checksums before installing anything, and aborts (leaving
the previous install untouched) on any download/verification failure.

Env overrides (testing/troubleshooting only):
  REMY_REPO      owner/repo       (default callenflynn/Remy)
  REMY_API_BASE  GitHub API base  (default https://api.github.com)
  REMY_HOME      install root     (default $env:USERPROFILE\remy)
  REMY_CHANNEL   stable|nightly   (used by the iex one-liner; -Channel wins)
#>
[CmdletBinding()]
param(
  [ValidateSet('stable', 'nightly')]
  [string]$Channel = '',
  [string]$Version = '',
  [string]$Dir = '',
  [switch]$NoPath,
  [switch]$Yes,
  [switch]$AllowStale,
  [switch]$Uninstall,
  [switch]$RemoveData,
  [switch]$Check
)

$ErrorActionPreference = 'Stop'
$InstallerId = 'install.ps1 1.0'
if ($env:REMY_REPO) { $Repo = $env:REMY_REPO } else { $Repo = 'callenflynn/Remy' }
if ($env:REMY_API_BASE) { $ApiBase = $env:REMY_API_BASE.TrimEnd('/') } else { $ApiBase = 'https://api.github.com' }
if (-not $Channel) {
  if ($env:REMY_CHANNEL) { $Channel = $env:REMY_CHANNEL } else { $Channel = 'stable' }
}
# On old Windows PowerShell, ensure TLS 1.2+ (github.com requires it).
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

function Fail([string]$msg) { Write-Error "install.ps1: error: $msg" -ErrorAction Stop }
function Info([string]$msg) { Write-Host "install.ps1: $msg" }

# --- home + platform ---------------------------------------------------------
if ($Dir) { $Root = $Dir }
elseif ($env:REMY_HOME) { $Root = $env:REMY_HOME }
else {
  if (-not $env:USERPROFILE) { Fail 'USERPROFILE is not set; pass -Dir DIR' }
  $Root = Join-Path $env:USERPROFILE 'remy'
}

$arch = $env:PROCESSOR_ARCHITECTURE
if ($arch -eq 'AMD64') { $ArchId = 'x86_64' }
elseif ($arch -eq 'ARM64') { Fail 'Windows ARM64 has no published remy assets yet (see docs/install.md); refusing instead of installing the x86_64 binary' }
else { Fail "unsupported CPU: $arch (supported: x86_64)" }
$Target = "$ArchId-windows"
$Asset = "remy-$Target.exe"

if ($Check) {
  Write-Output "os=windows arch=$ArchId target=$Target asset=$Asset channel=$Channel root=$Root"
  return
}

if ($Uninstall) {
  if (-not (Test-Path $Root)) { Info "nothing to remove ($Root does not exist)"; return }
  if ($RemoveData) {
    Remove-Item -Recurse -Force $Root
    Info "removed $Root entirely (including user data)"
  } else {
    foreach ($d in @('bin', 'cache', 'logs', 'updates', 'manifest.json')) {
      $p = Join-Path $Root $d
      if (Test-Path $p) { Remove-Item -Recurse -Force $p }
    }
    Info "removed binaries, cache, logs, staging, manifest; kept config data memory plugins backups under $Root"
    Info 'to remove everything: install.ps1 -Uninstall -RemoveData'
  }
  # Remove PATH entries this installer added (user scope only).
  try {
    $cur = [Environment]::GetEnvironmentVariable('PATH', 'User')
    if ($cur -and ($cur -split ';' | Where-Object { $_ -eq (Join-Path $Root 'bin') })) {
      $new = ($cur -split ';' | Where-Object { $_ -and ($_ -ne (Join-Path $Root 'bin')) }) -join ';'
      [Environment]::SetEnvironmentVariable('PATH', $new, 'User')
      Info 'removed PATH entry (restart your terminal)'
    }
  } catch { Info "warning: could not update user PATH: $($_.Exception.Message)" }
  return
}

# --- resolve what to download -------------------------------------------------
$Tag = ''; $Commit = ''; $Label = ''
if ($Channel -eq 'stable') {
  if ($Version) {
    $Tag = $Version
    if ($Tag -notmatch '^v[0-9]+\.[0-9]+\.[0-9]+$') { Fail "--Version must look like v1.2.3 (got $Tag)" }
    if ($Tag -match '-') { Fail "$Tag is not a stable release tag; refusing on the stable channel" }
  } else {
    # GitHub's /releases/latest = newest published non-prerelease non-draft.
    try {
      $req = [Net.HttpWebRequest]::Create("https://github.com/$Repo/releases/latest")
      $req.AllowAutoRedirect = $false
      $resp = $req.GetResponse()
      $loc = $resp.GetResponseHeader('Location')
      $resp.Close()
    } catch {
      Fail 'could not resolve the latest stable release (network or no stable release yet)'
    }
    if ($loc -match '/tag/(.+)$') { $Tag = $Matches[1] } else { Fail "could not parse latest release redirect ($loc)" }
    if ($Tag -notmatch '^v[0-9]+\.[0-9]+\.[0-9]+$') { Fail "latest release tag '$Tag' is not a stable version; refusing (see docs/install.md)" }
  }
  $Label = $Tag
  $BaseUrl = "https://github.com/$Repo/releases/download/$Tag"
} else {
  try {
    $meta = Invoke-RestMethod -Uri "$ApiBase/repos/$Repo" -Headers @{ Accept = 'application/vnd.github+json' }
    $branch = $meta.default_branch
    if (-not $branch) { $branch = 'main' }
    $commits = Invoke-RestMethod -Uri "$ApiBase/repos/$Repo/commits?sha=$branch&per_page=1" -Headers @{ Accept = 'application/vnd.github+json' }
    $HeadSha = $commits[0].sha
  } catch { Fail "could not reach the GitHub API (network?): $($_.Exception.Message)" }
  if (-not $HeadSha) { Fail "could not determine HEAD commit of $branch" }
  try {
    $night = Invoke-RestMethod -Uri "https://github.com/$Repo/releases/download/nightly/nightly.json"
    $BuiltSha = $night.sha
  } catch { Fail 'no nightly build published yet (see docs/install.md)' }
  if (-not $BuiltSha) { Fail 'nightly metadata is malformed; refusing' }
  if ($BuiltSha -ne $HeadSha) {
    $msg = "newest nightly artifact is $BuiltSha but HEAD is $HeadSha (latest commit has no successful build yet)"
    if ($AllowStale) { Info "warning: $msg; installing newest available" }
    else { Fail "$msg; re-run later or pass -AllowStale" }
  }
  $Commit = $BuiltSha
  $BaseUrl = "https://github.com/$Repo/releases/download/nightly"
  $Label = 'nightly+' + $Commit.Substring(0, 7)
}

Info "channel=$Channel target=$Target label=$Label root=$Root"

# --- download + verify (before touching any installed file) -------------------
$Tmp = Join-Path ([IO.Path]::GetTempPath()) ("remy-inst-" + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp | Out-Null
try {
  Invoke-WebRequest -Uri "$BaseUrl/$Asset" -OutFile (Join-Path $Tmp $Asset) -UseBasicParsing
  Invoke-WebRequest -Uri "$BaseUrl/$Asset.sha256" -OutFile (Join-Path $Tmp "$Asset.sha256") -UseBasicParsing
} catch {
  Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
  Fail "download failed ($BaseUrl/$Asset): $($_.Exception.Message)"
}
$sumLine = Get-Content (Join-Path $Tmp "$Asset.sha256") -Raw
if ($sumLine -match '([0-9a-fA-F]{64})') { $Expected = $Matches[1].ToLower() }
else {
  Remove-Item -Recurse -Force $Tmp
  Fail "checksum file has no valid sha256 for $Asset"
}
$Actual = (Get-FileHash -Algorithm SHA256 -Path (Join-Path $Tmp $Asset)).Hash.ToLower()
if ($Actual -ne $Expected) {
  Remove-Item -Recurse -Force $Tmp
  Fail "checksum mismatch for $Asset (corrupt or tampered); refusing install"
}
# Health check the DOWNLOADED binary before it replaces anything.
try { $VerOut = & (Join-Path $Tmp $Asset) --version 2>$null }
catch {
  Remove-Item -Recurse -Force $Tmp
  Fail 'downloaded binary failed to run (--version)'
}
Info "verified: $VerOut"

# --- install (idempotent; user data never deleted) ------------------------------
foreach ($d in @('bin', 'config', 'data', 'memory', 'plugins', 'cache', 'logs', 'updates', 'backups')) {
  $p = Join-Path $Root $d
  if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p | Out-Null }
}
$Dest = Join-Path $Root 'bin\remy.exe'
if (Test-Path $Dest) {
  # A running remy.exe cannot be overwritten, but it CAN be renamed aside.
  $stamp = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
  $aside = Join-Path $Root "backups\remy-$stamp.exe"
  Move-Item -Force $Dest $aside
  Info "backed up previous binary to backups\remy-$stamp.exe"
}
try {
  # Temp dir is same-volume? Not guaranteed: copy then remove temp copy.
  Copy-Item (Join-Path $Tmp $Asset) $Dest -Force
} catch {
  Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
  Fail "cannot install to $Dest : $($_.Exception.Message)"
}
Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
try { $null = & $Dest --version 2>$null }
catch { Fail 'installed binary failed its health check' }

# --- manifest -------------------------------------------------------------------
$manifest = [ordered]@{
  layout_version = 1
  version        = $Label
  channel        = $Channel
  tag            = $Tag
  commit         = $Commit
  os             = 'windows'
  arch           = $ArchId
  target         = $Target
  installed_at   = ([DateTime]::UtcNow.ToString('o'))
  installer      = $InstallerId
}
$mfTmp = Join-Path $Root '.manifest-tmp'
($manifest | ConvertTo-Json) | Set-Content -Path $mfTmp -Encoding utf8
Move-Item -Force $mfTmp (Join-Path $Root 'manifest.json')

# --- PATH (user scope, optional, idempotent) --------------------------------------
$BinDir = Join-Path $Root 'bin'
if (-not $NoPath) {
  try {
    $cur = [Environment]::GetEnvironmentVariable('PATH', 'User')
    if (-not $cur) { $cur = '' }
    if (($cur -split ';') -notcontains $BinDir) {
      $new = if ($cur) { "$BinDir;$cur" } else { $BinDir }
      [Environment]::SetEnvironmentVariable('PATH', $new, 'User')
      Info 'added user PATH entry (restart your terminal)'
    } else { Info 'PATH entry already present' }
  } catch { Info "warning: could not update user PATH (use the absolute path): $($_.Exception.Message)" }
} else {
  Info "skipped PATH integration (-NoPath); run with an absolute path: $Dest"
}

Info "installed $(& $Dest --version) to $Dest"
Info 'next: restart your terminal (for PATH), then run: remy setup'
