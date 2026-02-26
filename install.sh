#!/bin/bash
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"

echo "=== Dictation Tool — Installation ==="

# System-Pakete
echo ""
echo "Installiere System-Pakete (xdotool, xclip)..."
sudo apt-get install -y xdotool xclip

# Python-Venv
echo ""
echo "Erstelle Python-Umgebung..."
python3 -m venv "$DIR/.venv"
source "$DIR/.venv/bin/activate"

pip install --upgrade pip -q
pip install -r "$DIR/requirements.txt"

echo ""
echo "=== Installation abgeschlossen ==="
echo ""
echo "Starten mit:  $DIR/start.sh"
echo "Oder:         cd $DIR && .venv/bin/python dictation.py"
