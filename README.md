# AAKI

A minimal, real-time floating orb voice assistant for Windows, powered by the **Gemini Live API**.

- **One lightweight Python process** (no Node/Vite, no heavy server stack)
- **Bidirectional live audio** with natural barge-in (no separate Whisper / Edge-TTS delay)
- **Clean, label-free floating orb** (placeholder design—custom AAKI visuals coming next)
- **Local tools:** open apps/URLs, volume & media controls, system status, weather, clipboard, timers (radial ring around the orb), quick notes (`notes.md`), local memory (`memory.json`), custom routines (`routines.yaml`), and on-demand screen inspection

## Quick Start

1. Install dependencies:
   ```powershell
   uv sync
   ```
2. Copy `.env.example` to `.env` and add your Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey):
   ```ini
   GEMINI_API_KEY=your-key-here
   ```
3. Double-click **`Start AAKI.cmd`**.

## Controls

- **Click the orb** or press **`Alt+Space`** — start / stop live voice
- **Press `Alt+Shift+Space`** — start voice and immediately share your screen
- **Drag the orb** — reposition anywhere (position is saved automatically)
- **Right-click the orb** — mute, edit `config.yaml` / `routines.yaml` / `memory.json`, or quit

## Customize

- `config.yaml` — name, wake word (`aaki`), voice (`Charon`, `Aoede`, `Fenrir`, `Kore`, `Puck`), city, personality, hotkeys, and orb colors/size
- `routines.yaml` — one-phrase voice macros (`focus mode`, `wind down`, `morning brief`)
- `memory.json` — local facts AAKI remembers across sessions
