<div align="center">

# AAKI

**A living, liquid-chrome voice companion for Windows.**

Powered by the **Gemini Live API** and an ultra-light offline **Vosk** wake-word listener — one fast Python process, zero clutter, zero idle quota burn.

![Python](https://img.shields.io/badge/Python-3.13+-3776AB?style=flat-square&logo=python&logoColor=white)
![Windows](https://img.shields.io/badge/Platform-Windows-0078D6?style=flat-square&logo=windows&logoColor=white)
![Gemini Live](https://img.shields.io/badge/Voice-Gemini%20Live-8E75B2?style=flat-square)
![Wake Word](https://img.shields.io/badge/Wake%20Word-Custom%20ONNX%20%2B%20Vosk-222?style=flat-square)
![Tools](https://img.shields.io/badge/Built--in%20Tools-41-111?style=flat-square)

</div>

---

## Why AAKI?

- **Real-time voice that feels alive:** Bidirectional Gemini Live WebSocket audio with continuous multi-turn conversation.
- **Hands-free, battery-friendly wake word:** Custom **`aaki.onnx`** wake-word detector (trained on synthetic + your own voice, **`~1.55 ms`** per 100 ms chunk via `onnxruntime`), paired with offline **Vosk** for instant 0-token commands — ignores laptop speaker audio automatically via Windows WASAPI so videos, music, and calls won't trigger false wakes.
- **Built to stay out of your way:** One lightweight Python process—no Node/Vite, no browser tab, no bulky dashboard.
- **Quota-smart by design:** Change-detected Vision snapshots (`1024 px`), compact tool schemas, **instant offline voice commands** (`"AAKI mute / pause / next / volume up / hide / dictate"` at **0 API tokens**), and automatic sleep after **8 s of silence** (`5 s` post-task).

---

## Quick Start

1. **Install dependencies:**
   ```powershell
   uv sync
   ```
2. **Configure `.env`:** copy `.env.example` to `.env` and add your `GEMINI_API_KEY` from [Google AI Studio](https://aistudio.google.com/apikey).
   - *Optional fallback pool:* set `GEMINI_API_KEYS=key2,key3,...` (or `GEMINI_API_KEY_2=...`) to auto-rotate when quota hits a limit.
   - *Optional Gmail (read & draft only):* add `GMAIL_ADDRESS` and a 16-character [App Password](https://myaccount.google.com/apppasswords).
3. **Launch:** double-click **`Start AAKI.cmd`** (auto-downloads the ~40 MB Vosk model into `.models/` on first run).

---

## Controls & Sleep Flow

| Input | Action |
|---|---|
| Say **`"AAKI"`** / **`"Hey AAKI"`** | Wake up hands-free |
| **`Ctrl + Space`** | Start / stop live voice |
| **`Ctrl + Shift + Space`** | Start voice with live screen vision |
| **`Ctrl + Alt + Space`** | Dedicated verbatim dictation (Groq `whisper-large-v3-turbo` + FLAC, Gemini Flash fallback; **smart hold-to-talk**: hold `Space >= 0.45 s` stops instantaneously on release, quick tap toggles; auto-hides after paste & chimes) |
| **Left-click / Drag** | Talk / reposition anywhere (position saved) |
| **Right-click / Tray icon** | Mute, toggle Wake Word, edit configs, or quit |

Once idle, AAKI **closes the live session** and dissolves off-screen (**0% UI CPU, zero cloud listening**) until you wake it again — with an instant **silver-cyan wake acknowledge pulse** the moment `"AAKI"` is heard offline and **Echo Dot–style audio ducking** (lowers other apps to `22%` while talking/dictating, restores automatically). Dragging snaps cleanly near screen edges (`24 px` margin, multi-monitor safe). Say *"stay on screen"* to pin, *"ghost mode"* for click-through, or *"disappear"* / *"go away"* to vanish **instantly & silently**.

---

## A Living Orb — 10 Visual States

Procedural HiDPI shaders in pure NumPy—no videos, no image sequences, silky-smooth transitions:

| State | Look & Feel |
|---|---|
| **Idle** | Calm obsidian liquid-chrome droplet with oil-slick iridescence |
| **Connecting** | Tight silver-cyan & violet gathering swirl |
| **Listening** | Alert expansion with electric cyan ridges reacting to your voice |
| **Thinking** | Fast fine ripples in focused amber-gold & violet |
| **Speaking** | Peak fluid contour flex & vivid chromatic oil-slick shimmer |
| **Muted** | Frozen matte gunmetal sphere with brushed-silver lens slash |
| **Error** | Agitated crimson/scarlet liquid-chrome orb (same fluid shader as speaking, red accent & restless unrest motion) |
| **Appear / Disappear** | 60 FPS 23-droplet obsidian-silver ferrofluid split & merge (`SNAP` rupture, taut hum, liquid-tension recoil) |
| **Action FX** | Kinetic liquid-chrome pulses (`aaki/action_fx.py`) on every action — swell/settle (volume), freeze/melt slash (mute/unmute), ripple & lean whip (play/pause/skip), pearl bloom (brightness), confirm rim (tools/paste) |
| **Vision Mode** | Fluid alien magnetic-lens eye with morphing void pupil, warped flow lines & RGB chromatic shockwaves |
| **Timer Mode** | 5-band refractive crystal-sphere countdown with spring reactions & golden bloom at `0` |

> Hover the orb anytime for a live status tooltip.

---

## What AAKI Can Do (41 Tools)

| Category | Try Saying... |
|---|---|
| **Apps & Windows** | *"Open VS Code"*, *"Search YouTube for..."*, *"Put Chrome on the left"*, *"Switch to my last app"* (MRU Z-order), *"Minimize everything"* |
| **System & Dev** | *"Open Night Light"*, *"What's eating my RAM?"*, *"Organize my Downloads"*, *"Check git status in AAKI"*, *"Lock my PC"* |
| **Audio & Media** | *"Volume 40"*, *"Brightness 60"*, *"Next / Pause / Restart / Skip ahead"*, *"What song is playing?"*, *"Play Starboy on Spotify"* |
| **Screen & Vision** | *"What's on my screen?"*, *"Watch my screen"* (continuous Vision Mode), *"Stop watching my screen"* |
| **Web & Weather** | *"Search the web for..."*, *"What's the weather?"*, *"Check CPU, RAM & battery"* |
| **Gmail (safe)** | *"Check my inbox"*, *"Search emails from..."*, *"Draft an email to..."* — **never sends automatically** |
| **Phone Link** | *"Open my phone"*, *"Call Mom"* (confirms first), *"Text Sam running late"* (pre-fills only), *"Save Mom's number as..."* |
| **Files & Dictation** | *"Open Downloads"* (focuses Explorer), *"Copy / cut the latest entry"*, *"Paste / move it to Desktop"*, *"Find resume in Downloads"*, *"Type hi in the message box"* (Windows **UIA-first** locator `~87 ms`, `0` tokens, Gemini Vision fallback; asks before sending if a Send button is visible), *"Clear / undo / delete last word"*, *"Go into dictation mode"* (Groq Whisper Turbo + FLAC, strict self-correction, hold-to-talk release, chime & auto-hide on hotkey) |
| **Profile & Forms** | *"Save my GitHub link to my profile"*, *"What's in my profile?"*, *"Fill this form"* / *"Undo that form"* / *"Switch to last tab"* / *"Switch to YouTube tab"* (Zen/Firefox WebExtension in `extension/` — local matcher `<1 ms`, `0` tokens, skips already-filled fields, never auto-submits) |
| **Focus & DND** | *"Turn on Do Not Disturb"*, *"Turn off Do Not Disturb"*, *"Is DND on?"* (native Windows 11 toggle) |
| **Timers** | *"Set a 5-min timer"*, *"Add 2 min"*, *"Take off 30 s"*, *"Pause / resume / cancel"* — plays `timer_complete.mp3` at `0` |
| **Reminders** | *"Every weekday at 9 AM stretch"*, *"Drink water every 2h, high priority"*, *"Snooze 15 min"*, *"What's due today?"*, *"Mark water done"*, *"Clear done"* |
| **Memory & Notes** | *"Remember that..."*, *"Forget..."*, *"Note: ..."* (stored locally in `memory.json` & `notes.md`) |
| **Routines** | *"Run focus mode"*, *"Wind down"*, *"Morning brief"* (customizable in `routines.yaml`) |
| **Self & Previews** | *"Is something wrong with you?"*, *"Preview vision mode"*, *"Simulate error state"*, *"Preview appear / disappear state"* |

**Reminders include:** recurrence (`hourly`, `daily`, `weekdays`, `weekends`, `weekly`, `monthly`, `every 2h/30m/3d`), snooze, edit/reschedule, priorities (`low`/`normal`/`high`), smart filters, completed history, missed catch-up after sleep, atomic saves, **native Windows 11 interactive toasts** (`Snooze 10m` / `Done` buttons), and local `reminder.mp3` chime.

---

## Audio & Config Tips

- **Echo cancellation & barge-in (default):** `aec_enabled: true` runs a pure-NumPy overlap-save FDNLMS Acoustic Echo Canceller (`0.25 ms` per 40 ms chunk, tracks delays up to `360 ms`) with crash-safe `.duck_state.json` recovery.
- **Manual fallback:** set `aec_enabled: false` to use the classic `echo_guard: true` gate on speakers.
- **Full command reference:** see [`AAKI_GUIDE.txt`](AAKI_GUIDE.txt) (updated alongside every feature).

---

## Project Layout

```text
aaki/
  main.py            App entry point (orb, hotkeys, live engine, wake word, reminders)
  tray_launcher.py   Permanent lightweight system tray launcher (Turn On/Off anytime)
  orb.py             Frameless transparent orb UI & 30/60 FPS animation clock
  orb_shader.py      7-state liquid-chrome oil-slick shader
  vision_shader.py   Fluid alien magnetic-lens Vision Mode shader
  timer_shader.py    5-band refractive crystal-sphere timer shader
  dissolve_shader.py 60 FPS 23-droplet ferrofluid appear/disappear shader
  dictation_shader.py Monochrome bone-white ASCII dictation orb + paste streaks
  action_fx.py       Design 1 kinetic liquid-chrome action feedback overlays
  aec.py             Pure-NumPy overlap-save FDNLMS Acoustic Echo Canceller
  audio_duck.py      Echo Dot-style audio ducking with crash-safe recovery
  voice_live.py      Gemini Live WebSocket engine with API key fallback pool
  dictation.py       Fast dictation (Groq Whisper Turbo + FLAC, smart hold-to-talk)
  screen_text.py     UIA-first text box locator (`~87 ms`, 0 tokens) + Vision fallback
  wakeword.py        Custom aaki.onnx wake-word detector + Vosk offline commands
  hotkeys.py         Native Win32 global hotkeys
  tools.py           All 41 tool declarations and handlers
  file_ops.py        Explorer foreground focus & real CF_HDROP copy/cut/paste/move
  profile.py         Git-ignored local profile.json vault with safety guards
  form_bridge.py     Localhost-only DOM form-filling bridge for Zen/Firefox
  gmail_tool.py      Read & draft-only IMAP Gmail helper
  reminders.py       Persistent recurring/snoozable reminder engine
  toast.py           Interactive Windows Action Center toasts (Snooze 10m / Done)
  config.py          Config, memory, routines & self-knowledge prompt builder
config.yaml          Identity, voice, city, hotkeys, timeouts & echo guard
routines.yaml        Custom voice macros
AAKI_GUIDE.txt       Plain-text quick reference
```
