# Installa (o aggiorna) Agente Ollama su Windows.
#   irm https://raw.githubusercontent.com/rigeneproject/agente_ollama/main/install.ps1 | iex
$ErrorActionPreference = 'Stop'
$repo = 'rigeneproject/agente_ollama'
$dest = if ($env:AGENTE_OLLAMA_DIR) { $env:AGENTE_OLLAMA_DIR } else { Join-Path $env:USERPROFILE 'agente_ollama' }

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw 'Serve Python 3.10 o successivo. Installalo con:  winget install Python.Python.3.13  e riapri il terminale.' }
& python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Serve Python 3.10 o successivo.' }

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("agente_ollama_" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    Write-Host "Scarico l'ultima versione..."
    $zip = Join-Path $tmp 'agente_ollama.zip'
    Invoke-WebRequest -UseBasicParsing "https://github.com/$repo/releases/latest/download/agente_ollama.zip" -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    New-Item -ItemType Directory -Path $dest -Force | Out-Null
    # i dati locali (cartelle data\ e workspace\) non sono nell'archivio e restano intatti
    Copy-Item -Path (Join-Path $tmp 'agente_ollama\*') -Destination $dest -Recurse -Force
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}

try {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Agente Ollama.lnk'))
    $link.TargetPath = Join-Path $dest 'avvia.bat'
    $link.WorkingDirectory = $dest
    $link.Save()
} catch { }

Write-Host ''
Write-Host "Agente Ollama installato in $dest"
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host 'ATTENZIONE: Ollama non risulta installato. Scaricalo da https://ollama.com/download e installa almeno un modello, ad esempio: ollama pull qwen3:4b'
}
Write-Host "Per avviarlo: doppio clic su 'Agente Ollama' sul Desktop, oppure $dest\avvia.bat"
Write-Host "Per tenerlo sempre acceso (avvio all'accesso e riavvio automatico): $dest\attiva_avvio_automatico.bat"
