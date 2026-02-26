#!/usr/bin/env python3
"""
Dictation Tool — Sprache zu Text
Hotkey: Strg+Shift+Leertaste (Aufnahme starten/stoppen)
"""

import sys
import socket
import threading
import subprocess
import signal
import numpy as np

try:
    import sounddevice as sd
except ImportError:
    print("FEHLER: sounddevice nicht installiert. Bitte install.sh ausführen.")
    sys.exit(1)

try:
    from faster_whisper import WhisperModel
except ImportError:
    print("FEHLER: faster-whisper nicht installiert. Bitte install.sh ausführen.")
    sys.exit(1)

try:
    from pynput import keyboard
except ImportError:
    print("FEHLER: pynput nicht installiert. Bitte install.sh ausführen.")
    sys.exit(1)

try:
    import os
    os.environ.setdefault('PYSTRAY_BACKEND', 'gtk')
    import pystray
    from PIL import Image, ImageDraw
    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False

# ── Konfiguration ──────────────────────────────────────────────────────────────
MODEL_SIZE  = "base"    # tiny | base | small | medium | large-v2
LANGUAGE    = "de"      # "de" | "en" | None = automatisch
SAMPLE_RATE = 16000     # Hz (Whisper erwartet 16 kHz)
HOTKEY      = "<ctrl>+<shift>+<space>"
HOTKEY_QUIT = "<ctrl>+<shift>+<esc>"
# ──────────────────────────────────────────────────────────────────────────────


# ── Single-Instance Lock (Unix Abstract Socket) ────────────────────────────────
_lock_socket = None

def ensure_single_instance():
    global _lock_socket
    _lock_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        _lock_socket.bind('\0dictation_tool')
    except OSError:
        notify("🎤 Diktat", "Läuft bereits — nur eine Instanz möglich.")
        print("Dictation Tool läuft bereits. Beende.", flush=True)
        sys.exit(0)
# ──────────────────────────────────────────────────────────────────────────────


def make_tray_icon(state: str) -> 'Image.Image':
    """Erstellt ein farbiges Kreis-Icon für den Tray. state: 'ready'|'recording'|'processing'"""
    colors = {
        'ready':      (80, 200, 80, 255),    # grün
        'recording':  (220, 50,  50, 255),   # rot
        'processing': (220, 180, 50, 255),   # gelb
    }
    color = colors.get(state, colors['ready'])
    img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([4, 4, 60, 60], fill=color)
    return img


def notify(title: str, body: str, timeout_ms: int = 2500):
    subprocess.run(
        ["notify-send", "-t", str(timeout_ms), title, body],
        capture_output=True,
    )


def output_text(text: str):
    """Text ins aktive Fenster eintippen (xdotool) oder in Zwischenablage."""
    try:
        result = subprocess.run(
            ["xdotool", "type", "--clearmodifiers", "--delay", "12", "--", text],
            capture_output=True,
            timeout=15,
        )
        if result.returncode == 0:
            return
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    try:
        proc = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE)
        proc.communicate(text.encode("utf-8"))
        notify("📋 Diktat", f"In Zwischenablage kopiert:\n{text[:80]}", 4000)
        return
    except FileNotFoundError:
        pass

    try:
        proc = subprocess.Popen(["wl-copy"], stdin=subprocess.PIPE)
        proc.communicate(text.encode("utf-8"))
        notify("📋 Diktat", f"In Zwischenablage (wl-copy):\n{text[:80]}", 4000)
        return
    except FileNotFoundError:
        pass

    print(f"\nERKANNT: {text}\n", flush=True)
    notify("✅ Diktat", text[:120], 5000)


class DictationTool:
    def __init__(self):
        self.recording = False
        self.audio_chunks: list[np.ndarray] = []
        self.lock = threading.Lock()
        self.model: WhisperModel | None = None
        self.stream: sd.InputStream | None = None
        self._transcribing = False
        self.tray: 'pystray.Icon | None' = None
        self.hotkeys = None

    def _set_tray_state(self, state: str):
        if self.tray and HAS_TRAY:
            titles = {
                'ready':      'Diktat - Bereit (Strg+Shift+Leertaste)',
                'recording':  'Diktat - Aufnahme laeuft...',
                'processing': 'Diktat - Verarbeite...',
            }
            self.tray.icon  = make_tray_icon(state)
            self.tray.title = titles.get(state, 'Diktat')

    def load_model(self):
        print(f"Lade Whisper-Modell '{MODEL_SIZE}' (erster Start dauert etwas länger)...", flush=True)
        self.model = WhisperModel(MODEL_SIZE, device="cpu", compute_type="int8")
        print("✓ Modell geladen.", flush=True)

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status):
        if self.recording:
            with self.lock:
                self.audio_chunks.append(indata.copy())

    def toggle(self):
        with self.lock:
            currently_recording = self.recording
        if not currently_recording:
            self._start_recording()
        else:
            self._stop_recording()

    def _start_recording(self):
        if self._transcribing:
            notify("⏳ Diktat", "Noch am Verarbeiten, kurz warten...")
            return

        with self.lock:
            self.recording = True
            self.audio_chunks = []

        print("▶  Aufnahme läuft...", flush=True)
        notify("🎤 Diktat", "Aufnahme läuft...", 1500)
        self._set_tray_state('recording')

    def _stop_recording(self):
        with self.lock:
            self.recording = False
            chunks = list(self.audio_chunks)
            self.audio_chunks = []

        print("⏹  Aufnahme gestoppt.", flush=True)
        self._set_tray_state('processing')
        threading.Thread(target=self._transcribe, args=(chunks,), daemon=True).start()

    def _transcribe(self, chunks: list[np.ndarray]):
        self._transcribing = True
        try:
            if not chunks:
                notify("⚠️ Diktat", "Keine Audiodaten aufgenommen.")
                return

            audio = np.concatenate(chunks, axis=0).flatten().astype(np.float32)
            duration = len(audio) / SAMPLE_RATE

            if duration < 0.3:
                notify("⚠️ Diktat", "Aufnahme zu kurz.")
                return

            print(f"Transkribiere {duration:.1f}s Audio...", flush=True)

            segments, _ = self.model.transcribe(
                audio,
                language=LANGUAGE,
                beam_size=5,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
            )

            text = " ".join(seg.text.strip() for seg in segments).strip()

            if text:
                print(f"✓ Erkannt: {text}", flush=True)
                output_text(text)
            else:
                print("— Kein Text erkannt.", flush=True)
                notify("⚠️ Diktat", "Kein Text erkannt.")
        finally:
            self._transcribing = False
            self._set_tray_state('ready')

    def quit(self):
        print("Beende...", flush=True)
        if self.hotkeys:
            self.hotkeys.stop()
        if self.tray:
            self.tray.stop()

    def run(self):
        self.load_model()

        self.stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype=np.float32,
            callback=self._audio_callback,
            blocksize=1024,
        )
        self.stream.start()

        # Hotkeys in Background-Thread
        self.hotkeys = keyboard.GlobalHotKeys({
            HOTKEY:      self.toggle,
            HOTKEY_QUIT: self.quit,
        })
        self.hotkeys.start()

        signal.signal(signal.SIGINT,  lambda s, f: self.quit())
        signal.signal(signal.SIGTERM, lambda s, f: self.quit())

        print(f"\nBereit. Hotkey: Strg+Shift+Leertaste\nBeenden: Strg+Shift+Esc oder Tray-Rechtsklick\n", flush=True)
        notify("✅ Diktat", "Bereit — Strg+Shift+Leertaste", 2000)

        if HAS_TRAY:
            menu = pystray.Menu(
                pystray.MenuItem("Beenden", lambda icon, item: self.quit()),
            )
            self.tray = pystray.Icon(
                "dictation",
                make_tray_icon('ready'),
                "Diktat - Bereit (Strg+Shift+Leertaste)",
                menu,
            )
            try:
                self.tray.run()  # blockiert Main-Thread
            except Exception as e:
                print(f"Tray nicht verfügbar ({e}), laufe ohne.", flush=True)
                self.hotkeys.join()
        else:
            self.hotkeys.join()

        self.stream.stop()
        self.stream.close()
        print("Beendet.", flush=True)


if __name__ == "__main__":
    ensure_single_instance()
    tool = DictationTool()
    tool.run()
