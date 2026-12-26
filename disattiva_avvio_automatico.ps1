# Rimuove l'avvio automatico e ferma guardiano e server.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Unregister-ScheduledTask -TaskName 'AgenteOllama' -Confirm:$false -ErrorAction SilentlyContinue
$pidFile = Join-Path $root 'data\guardiano.pid'
if (Test-Path $pidFile) {
    $id = [int](Get-Content $pidFile)
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
    if ($proc -and $proc.CommandLine -like '*guardiano.pyw*') { taskkill /PID $id /T /F | Out-Null }
    Remove-Item $pidFile -ErrorAction SilentlyContinue
}
Write-Host 'Avvio automatico disattivato e agente fermato.'
