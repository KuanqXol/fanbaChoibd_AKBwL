param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoRoot

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "Chua tim thay .venv. Hay chay lenh cai dat trong README.md truoc." -ForegroundColor Yellow
    exit 1
}

$Url = "http://${BindHost}:${Port}"
Write-Host "Khoi dong Luy AKB tai $Url (nhan Ctrl+C de dung)..." -ForegroundColor Cyan

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($TargetUrl)
        Start-Sleep -Seconds 2
        Start-Process $TargetUrl
    } -ArgumentList $Url | Out-Null
}

& $VenvPython -m uvicorn app.main:app --host $BindHost --port $Port
