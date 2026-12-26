# Registra l'attivita' pianificata di Windows "AgenteOllama":
# parte all'accesso e ogni minuto controlla che il guardiano sia attivo.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = (& python -c "import sys; print(sys.executable)").Trim()
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "pythonw.exe non trovato accanto a $python" }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$root\guardiano.pyw`"" -WorkingDirectory $root
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
$triggers = @($repeat)
try { $triggers = @((New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"), $repeat) } catch {}

try {
    Register-ScheduledTask -TaskName 'AgenteOllama' -Action $action -Trigger $triggers -Settings $settings `
        -Description 'Tiene acceso l''agente Ollama su http://localhost:5000' -Force | Out-Null
} catch {
    # senza diritti di amministratore il trigger "all'accesso" puo' essere rifiutato: basta quello ogni minuto
    Register-ScheduledTask -TaskName 'AgenteOllama' -Action $action -Trigger $repeat -Settings $settings `
        -Description 'Tiene acceso l''agente Ollama su http://localhost:5000' -Force | Out-Null
}
Start-ScheduledTask -TaskName 'AgenteOllama'
Write-Host 'Avvio automatico attivato: http://localhost:5000'
