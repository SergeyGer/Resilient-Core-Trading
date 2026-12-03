# ЗАПУСКАТЬ ТОЛЬКО В POWERSHELL (Windows), НЕ в Ubuntu/WSL bash.
# One-time Windows 11 setup helper for the 64 GiB laptop (PowerShell as administrator).
# Installs WSL2 + Ubuntu 24.04, sets the 48 GiB / 12 vCPU limit and stops WSL so it takes effect.
$ErrorActionPreference = "Stop"
Write-Host "== installing WSL2 with Ubuntu 24.04 (this can take a few minutes)"
wsl --install -d Ubuntu-24.04
wsl --update
$wslconfig = @"
[wsl2]
memory=48GB
processors=12
swap=8GB
pageReporting=true
sparseVhd=true
localhostForwarding=true
"@
$target = Join-Path $env:USERPROFILE ".wslconfig"
if (Test-Path $target) {
  Copy-Item $target "$target.backup-$(Get-Date -Format yyyyMMddHHmmss)"
}
Set-Content -Path $target -Value $wslconfig -Encoding ascii
Write-Host "== wrote $target (48 GiB, 12 vCPUs, 8 GiB swap)"
wsl --shutdown
Write-Host ""
Write-Host "Next: install Docker Desktop, enable WSL integration for Ubuntu 24.04, open Ubuntu,"
Write-Host "clone the repository and run deploy/laptop/runner-bootstrap.sh."
Write-Host "Full instructions: deploy/laptop/WINDOWS-QUICKSTART.md"
