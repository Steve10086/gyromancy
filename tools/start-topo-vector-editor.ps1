param(
    [string]$Templates = "build\topo_vector_templates\user",
    [int]$Port = 8771
)

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root "venv\Scripts\python.exe"
$Server = Join-Path $Root "tools\topo_vector_editor_server.py"
$Out = "build\topo_vector_editor"

Write-Host "=== Gyromancy WI-30/WI-32 Vector Template Editor ==="
Write-Host "Usage:"
Write-Host "  .\tools\start-topo-vector-editor.ps1"
Write-Host "  .\tools\start-topo-vector-editor.ps1 -Templates 'build\topo_vector_templates\user'"
Write-Host "  .\tools\start-topo-vector-editor.ps1 -Templates 'build\topo_vector_templates\user' -Port 8772"
Write-Host "Default library: build\topo_vector_templates\user"
Write-Host "Samples: build\topo_vector_templates\samples (read-only reference)"
Write-Host ""

if (-not (Test-Path $Python)) {
    Write-Host "ERROR: Python virtual environment not found:"
    Write-Host "  $Python"
    Write-Host "Create the repository venv first, then rerun this launcher."
    Read-Host "Press Enter to close"
    exit 1
}
if (-not (Test-Path $Server)) {
    Write-Host "ERROR: editor server not found:"
    Write-Host "  $Server"
    Read-Host "Press Enter to close"
    exit 1
}
if ($Port -lt 1 -or $Port -gt 65535) {
    Write-Host "ERROR: invalid port '$Port'. Use an integer from 1 to 65535."
    Read-Host "Press Enter to close"
    exit 1
}

Write-Host "Root:      $Root"
Write-Host "Templates: $Templates"
Write-Host "Output:    $Out"
Write-Host "URL:       http://127.0.0.1:$Port/"
Write-Host ""
Write-Host "Starting localhost-only editor. Keep this window open; closing it stops the server."
Write-Host "CPU only. No GPU/training. JSON vector templates only; no image input."
Write-Host ""

& $Python $Server --templates $Templates --out $Out --port $Port
$ExitCode = $LASTEXITCODE

if ($ExitCode -ne 0) {
    Write-Host ""
    Write-Host "The vector template editor stopped with exit code $ExitCode."
    Write-Host "If this was a port conflict, rerun with a different -Port value, e.g.:"
    Write-Host "  .\tools\start-topo-vector-editor.ps1 -Templates '$Templates' -Port 8772"
    Read-Host "Press Enter to close"
}
exit $ExitCode
