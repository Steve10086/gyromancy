# Symbolic-template pretraining round: corpus -> arms -> S200/S100 training -> comparison.
# Uses the project venv (torch cu124). Every step is skipped when its completion
# marker already exists, so the script can simply be re-run after an interruption.
# Training settings are the unchanged topo_bq_sync_pretrain.py settings (arm A).
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repo 'venv\Scripts\python.exe'
$round = Join-Path $repo 'build\topo_vector_calibration_round11'
$log = Join-Path $round 'symbolic_pretrain_run.log'
$env:PYTHONUNBUFFERED = '1'
$env:PYTHONIOENCODING = 'utf-8'
Set-Location (Join-Path $repo 'tools')

function Note([string]$message) {
    $line = "$(Get-Date -Format o) $message"
    Add-Content -LiteralPath $log -Value $line
    Write-Host $line
}

function Step([string]$name, [string]$marker, [string]$arguments) {
    if ($marker -and (Test-Path -LiteralPath $marker)) { Note "SKIP $name (done: $marker)"; return }
    Note "START $name :: python $arguments"
    cmd /c "`"$python`" -u $arguments >> `"$log`" 2>&1"
    if ($LASTEXITCODE -ne 0) { Note "FAILED $name (exit $LASTEXITCODE)"; exit $LASTEXITCODE }
    Note "DONE $name"
}

Note '==== symbolic pretraining round ===='
Step 'determinism check' '' 'topo_pretrain_symbolic_templates.py --dry-run'
Step 'family corpus' (Join-Path $round 'corpus_pretrain_postrules_symbolic_v1_family\AUDIT.json') 'topo_bq_sync_pretrain_corpus_symbolic.py family --workers 6'
Step 'arms' (Join-Path $round 'corpus_pretrain_postrules_symbolic_S100\AUDIT.json') 'topo_bq_sync_pretrain_corpus_symbolic.py arms'

$expected = @{
    'corpus_pretrain_postrules_symbolic_v1_family' = '54831397630e375b91cb6a899abd13fd3ec5d2cfb3dac81c95ad14c0b72beed8'
    'corpus_pretrain_postrules_symbolic_S200' = '79fc45bd2e4dca00933cc256bfc9d89788d2afe441172113fc82b322aa607199'
    'corpus_pretrain_postrules_symbolic_S100' = 'de82cd71877e40a2bc8e5a974c24f1a44556e4619d2951da94e94da44831f402'
}
foreach ($dir in $expected.Keys) {
    $actual = (Get-FileHash -Algorithm SHA256 (Join-Path $round "$dir\manifest.tsv")).Hash.ToLower()
    if ($actual -eq $expected[$dir]) { Note "HASH OK $dir" } else { Note "HASH DIFFERS $dir actual=$actual expected=$($expected[$dir])" }
}

foreach ($arm in @('S200', 'S100')) {
    $out = Join-Path $round "bq_sync_pretrain_4x4_symbolic_$arm"
    Step "preflight $arm" (Join-Path $out 'METRICS.json') "topo_bq_sync_pretrain_symbolic_train.py $arm --preflight"
    if ((Test-Path -LiteralPath (Join-Path $out 'CHECKPOINT.pt')) -and -not (Test-Path -LiteralPath (Join-Path $out 'METRICS.json'))) {
        Step "train $arm (resume)" (Join-Path $out 'METRICS.json') "topo_bq_sync_pretrain_symbolic_train.py $arm --resume"
    } else {
        Step "train $arm" (Join-Path $out 'METRICS.json') "topo_bq_sync_pretrain_symbolic_train.py $arm"
    }
}
Step 'comparison' (Join-Path $round 'bq_sync_pretrain_symbolic_comparison\COMPARISON.json') 'topo_bq_sync_pretrain_symbolic_compare.py'
Note '==== round complete ===='
