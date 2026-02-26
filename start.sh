#!/bin/bash
DIR="$(cd "$(dirname "$0")" && pwd)"

if [ ! -d "$DIR/.venv" ]; then
    echo "Venv nicht gefunden. Bitte zuerst install.sh ausführen."
    exit 1
fi

exec "$DIR/.venv/bin/python" "$DIR/dictation.py" "$@"
