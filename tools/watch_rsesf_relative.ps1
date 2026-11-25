param(
    [int]$MaxRestarts = 4,
    [int]$StallSeconds = 180,
    [int]$FirstAttempt = 1
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$dir = Join-Path $repo 'build\topo_vector_calibration_round10'
$run = Join-Path $dir 'bq_tran_rsesf_relative_400'
$python = Join-Path $repo 'venv\Scripts\python.exe'
$script = Join-Path $repo 'tools\topo_bq_rsesf_relative_train.py'
$watchlog = Join-Path $dir 'bq_tran_rsesf_relative_400.watch.log'

function Note([string]$message) {
    Add-Content -LiteralPath $watchlog -Value "$(Get-Date -Format o) $message"
}

for ($attempt = $FirstAttempt; $attempt -le ($FirstAttempt + $MaxRestarts); $attempt++) {
    if (Test-Path -LiteralPath (Join-Path $run 'METRICS.json')) {
        Note 'Training completed.'
        exit 0
    }
    if (-not (Test-Path -LiteralPath (Join-Path $run 'CHECKPOINT.pt'))) {
        Note 'Stopped: no checkpoint.'
        exit 1
    }
    $suffix = "watch$attempt"
    $stdout = Join-Path $dir "bq_tran_rsesf_relative_400.$suffix.stdout.log"
    $stderr = Join-Path $dir "bq_tran_rsesf_relative_400.$suffix.stderr.log"
    if ((Test-Path -LiteralPath $stdout) -or (Test-Path -LiteralPath $stderr)) {
        Note "Stopped: refusing to overwrite existing $suffix logs."
        exit 1
    }
    $proc = Start-Process -FilePath $python -ArgumentList @('-u', $script, '--max-steps', '400', '--resume') `
        -WorkingDirectory $repo -RedirectStandardOutput $stdout -RedirectStandardError $stderr `
        -WindowStyle Hidden -PassThru
    Note "Started attempt $attempt, pid $($proc.Id)."
    $started = Get-Date
    while ($true) {
        Start-Sleep -Seconds 15
        if (Test-Path -LiteralPath (Join-Path $run 'METRICS.json')) {
            Note 'Training completed.'
            exit 0
        }
        $proc.Refresh()
        if ($proc.HasExited) {
            Note "Stopped: training exited unexpectedly with code $($proc.ExitCode); inspect $stderr."
            exit 1
        }
        $updated = $started
        if (Test-Path -LiteralPath $stdout) {
            $updated = (Get-Item -LiteralPath $stdout).LastWriteTime
        }
        if (((Get-Date) - $updated).TotalSeconds -gt $StallSeconds) {
            Note "No training output for $StallSeconds seconds; stopping attempt $attempt and resuming the saved checkpoint."
            $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $($proc.Id)" |
                Where-Object { $_.Name -match '^python(?:\.exe)?$' }
            foreach ($child in $children) { Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue }
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
            break
        }
    }
}
Note 'Stopped: restart limit reached.'
exit 1
