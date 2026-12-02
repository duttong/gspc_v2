# M4 Run Table launcher (as m4_flaskquery's flaskquery.ps1)
& 'C:\ProgramData\anaconda3\shell\condabin\conda-hook.ps1'

conda activate flaskq
if ($env:CONDA_DEFAULT_ENV -ne 'flaskq') {
    Write-Host "ERROR: could not activate conda environment 'flaskq'." -ForegroundColor Red
    Read-Host "Press Enter to close"
    exit 1
}

Set-Location -Path $PSScriptRoot
python .\m4_runtable.py

if ($LASTEXITCODE -ne 0) {
    Write-Host "`nm4_runtable.py exited with code $LASTEXITCODE" -ForegroundColor Red
    Read-Host "Press Enter to close"
}
