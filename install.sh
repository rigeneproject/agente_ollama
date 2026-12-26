#!/bin/sh
# Installa (o aggiorna) Agente Ollama su Linux e macOS.
#   curl -fsSL https://raw.githubusercontent.com/rigeneproject/agente_ollama/main/install.sh | sh
set -e
REPO="rigeneproject/agente_ollama"
DEST="${AGENTE_OLLAMA_DIR:-$HOME/agente_ollama}"

command -v python3 >/dev/null 2>&1 || { echo "Serve Python 3.10 o successivo: installalo e riprova (https://www.python.org/downloads/)."; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || { echo "Serve Python 3.10 o successivo (trovato: $(python3 --version))."; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "Serve curl."; exit 1; }
command -v tar >/dev/null 2>&1 || { echo "Serve tar."; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "Scarico l'ultima versione..."
curl -fsSL "https://github.com/$REPO/releases/latest/download/agente_ollama.tar.gz" -o "$TMP/agente_ollama.tar.gz"
mkdir -p "$DEST"
# i dati locali (cartelle data/ e workspace/) non sono nell'archivio e restano intatti
tar -xzf "$TMP/agente_ollama.tar.gz" -C "$DEST" --strip-components=1
chmod +x "$DEST/avvia.sh" "$DEST/install.sh"

echo
echo "Agente Ollama installato in $DEST"
command -v ollama >/dev/null 2>&1 || echo "ATTENZIONE: Ollama non risulta installato. Scaricalo da https://ollama.com/download e installa almeno un modello, ad esempio: ollama pull qwen3:4b"
echo "Per avviarlo:  $DEST/avvia.sh"
echo "Su macOS la porta 5000 può essere occupata da AirPlay: in quel caso usa  PORT=5050 $DEST/avvia.sh"
