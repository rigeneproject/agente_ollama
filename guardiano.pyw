"""Guardiano: tiene acceso il server dell'agente (porta 5000).
Gira in background senza finestre; se il server non risponde lo (ri)avvia.
Viene lanciato dall'attività pianificata di Windows «AgenteOllama»."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
PORT = int(os.environ.get("PORT", "5000"))
LOG = DATA / "server.log"
PID = DATA / "guardiano.pid"
CHECK_EVERY = 5  # secondi


def port_open():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", PORT)) == 0


def python_exe():
    # il guardiano gira con pythonw.exe (senza console); il server usa python.exe
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


def start_server():
    if LOG.exists() and LOG.stat().st_size > 2_000_000:
        LOG.write_bytes(LOG.read_bytes()[-200_000:])
    with open(LOG, "ab") as log:
        log.write(f"\n--- avvio del server: {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
        log.flush()
        return subprocess.Popen(
            [python_exe(), "-u", "app.py"], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def main():
    DATA.mkdir(exist_ok=True)
    PID.write_text(str(os.getpid()), encoding="utf-8")
    child = None
    while True:
        try:
            child_dead = child is None or child.poll() is not None
            # se la porta risponde già (server avviato a mano o da un altro guardiano) non fa nulla
            if child_dead and not port_open():
                child = start_server()
        except Exception:
            pass  # riprova al prossimo giro
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
