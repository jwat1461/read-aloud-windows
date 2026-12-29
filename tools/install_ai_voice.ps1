# Optional AI voices (Kokoro). Creates .venv, installs two packages and fetches
# the model, about 354 MB, once. Speech then runs offline.
# Undo: delete the .venv and models folders.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent

py -3.12 -m venv "$root\.venv"
if ($LASTEXITCODE) { throw 'Python 3.12 is required (py -3.12).' }
& "$root\.venv\Scripts\python.exe" -m pip install kokoro-onnx==0.6.1 sounddevice==0.5.6
if ($LASTEXITCODE) { throw 'pip install failed.' }

New-Item -ItemType Directory -Force "$root\models" | Out-Null
$base = 'https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0'
foreach ($file in 'kokoro-v1.0.onnx', 'voices-v1.0.bin') {
    if (-not (Test-Path "$root\models\$file")) {
        # Download to a side name so a broken transfer is not mistaken for a model.
        curl.exe -fL -o "$root\models\$file.part" "$base/$file"
        if ($LASTEXITCODE) { throw "download failed: $file" }
        Move-Item "$root\models\$file.part" "$root\models\$file"
    }
}
Write-Host 'Done. Restart Read Aloud and pick an "AI ..." voice.'
