param([switch]$Bot, [switch]$NoDemo, [int]$Port = 8765)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$runtimeRoot = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies'
$pythonExe = Join-Path $runtimeRoot 'python\python.exe'
$nodeExe = Join-Path $runtimeRoot 'node\bin\node.exe'
$modules = Join-Path $runtimeRoot 'node\node_modules'
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = (Get-Command python -ErrorAction Stop).Source
}
if (-not (Test-Path -LiteralPath $nodeExe)) {
    $nodeExe = (Get-Command node -ErrorAction Stop).Source
}
$env:LEDGER_NODE = $nodeExe
if ((Test-Path -LiteralPath $modules) -and -not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'node_modules'))) {
    New-Item -ItemType Junction -Path (Join-Path $PSScriptRoot 'node_modules') -Target $modules | Out-Null
}
if ($Bot) { & $pythonExe run.py bot }
elseif ($NoDemo) { & $pythonExe run.py serve --port $Port }
else { & $pythonExe run.py serve --demo --port $Port }
exit $LASTEXITCODE
