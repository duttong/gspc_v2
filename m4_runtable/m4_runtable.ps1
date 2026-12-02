# M4 Run Table launcher (as m4_flaskquery's flaskquery.ps1)
#   .\m4_runtable.ps1          normal use: saves into the MassHunter folders
#   .\m4_runtable.ps1 -Test    saves into test_output next to the program (windows_test.json)
param([switch]$Test)

& 'C:\ProgramData\anaconda3\shell\condabin\conda-hook.ps1'

conda activate flaskq
if ($env:CONDA_DEFAULT_ENV -ne 'flaskq') {
    Write-Host "ERROR: could not activate conda environment 'flaskq'." -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}

Set-Location -Path $PSScriptRoot
if ($Test) {
    python .\m4_runtable.py --config .\windows_test.json
} else {
    python .\m4_runtable.py
}

if ($LASTEXITCODE -ne 0) {
    Write-Host "`nm4_runtable.py exited with code $LASTEXITCODE" -ForegroundColor Red
    Read-Host "Press Enter to close"
}
