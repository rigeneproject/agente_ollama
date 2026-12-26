#!/bin/sh
# Avvia l'agente (Linux e macOS) e apre l'interfaccia nel browser.
cd "$(dirname "$0")" || exit 1
PORT="${PORT:-5000}"
URL="http://localhost:$PORT"
apri() { (command -v xdg-open >/dev/null 2>&1 && xdg-open "$URL") || (command -v open >/dev/null 2>&1 && open "$URL") || echo "Apri $URL nel browser"; }
if python3 -c "import socket,sys; s=socket.socket(); s.settimeout(1); sys.exit(0 if s.connect_ex(('127.0.0.1', $PORT))==0 else 1)"; then
  apri
  exit 0
fi
(sleep 2; apri) >/dev/null 2>&1 &
PORT="$PORT" exec python3 app.py
