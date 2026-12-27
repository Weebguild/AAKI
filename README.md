# AAKI

A minimal, real-time floating orb voice assistant for Windows, powered by the **Gemini Live API** and an ultra-lightweight offline **Vosk** wake-word listener.

- **One lightweight Python process** — no Node/Vite, no heavy server stack, no HUD popups
- **True real-time voice** — bidirectional Gemini Live WebSocket audio with continuous multi-turn conversation
- **Offline `"AAKI"` wake word** — energy-gated Vosk grammar listener (<1% idle CPU, 1-click toggle)
- **34 ultra-lean built-in tools** (trimmed from 51 — zero bloat, ~35% lower schema quota) — upgraded media concierge, apps & quick settings, window snapping, system care, dev workspace, clipboard paste, live web search, screen vision + live Vision Mode, files, full crystal-sphere timer controls, full recurring/snoozable reminders, notes, memory, routines, read/draft Gmail, auto-hide/pin, visual state previews, and self-diagnostics

---

## Quick Start

1. **Install dependencies:**
   ```powershell
   uv sync
   ```
2. **Add your API key(s):** copy `.env.example` to `.env` and fill in `GEMINI_API_KEY` from [Google AI Studio](https://aistudio.google.com/apikey).
   - *(Fallback keys)* Add `GEMINI_API_KEYS=key2,key3,...` (or `GEMINI_API_KEY_2=...`, `GEMINI_API_KEY_3=...`) so AAKI automatically rotates to the next key when quota runs out.
   - *(Optional)* Add `GMAIL_ADDRESS` and a 16-character [Google App Password](https://myaccount.google.com/apppasswords) for read/draft-only Gmail support.
3. **Launch:** double-click **`Start AAKI.cmd`**.
   *(On first run, AAKI downloads the ~40 MB offline Vosk wake-word model into `.models/`.)*

---

## Controls

| Input | Action |
|---|---|
| Say **`"AAKI"`** or **`"Hey AAKI"`** | Wake up hands-free and start talking |
| **`Ctrl + Space`** | Start / stop live voice |
| **`Ctrl + Shift + Space`** | Start voice and share your screen |
| **Left-click orb** | Start / stop live voice |
| **Drag orb** | Reposition anywhere (saved automatically) |
| **Right-click orb** | Mute, toggle Wake Word On/Off, edit configs, or quit |

- **Quota-smart sleep:** stays open naturally until **10 s of real silence** (`idle_timeout_s`), or just **4 s after completing a quick task** (`post_task_timeout_s`, e.g. setting a timer—the countdown keeps ticking **100% locally at 0 API cost**!).
- **Alexa-style auto-hide & sleep:** once idle and done with all tasks, AAKI **always closes the live Gemini session** and smoothly dissolves into the background **4 seconds** later (**0% UI CPU and zero cloud listening while hidden**). Only the offline `"AAKI"` wake word, `Ctrl + Space`, or clicking the **system tray icon** brings it right back. Say *"stay on screen"* to pin it, or *"disappear"* / *"go away"* to finish its reply and vanish immediately.

### Orb Design & States

AAKI renders a **real-time HiDPI dark liquid-chrome oil-slick orb** (`aaki/orb_shader.py`) in pure NumPy—smoothly interpolating across 7 distinct physical states:

| State | Visual Signature |
|---|---|
| **Idle** | Calm flowing obsidian droplet with balanced oil-slick iridescence |
| **Connecting** | Tight cool silver-cyan/violet gathering swirl |
| **Listening** | Alert expansion, electric cyan/cobalt ridges reacting to your voice |
| **Thinking** | Faster fine ripples with focused amber/gold + violet sheen |
| **Speaking** | Peak fluid flex & vivid chromatic oil-slick boost synced to AAKI's voice |
| **Muted** | Frozen matte gunmetal sphere, 0% color, diagonal brushed-silver lens slash |
| **Error** | Symmetrical crimson/amber/gold solar-torus caustic with concentric loops, pulsing molten-gold rim & electric-cyan core spark |
| **Appear / Disappear** | 60 FPS 23-droplet liquid-chrome split & merge (`aaki/dissolve_shader.py`): 4 hero lobes, 7 neck beads & 12 micro-pearls in obsidian-silver chrome with taut hum, SNAP rupture/merge & silky liquid-tension recoil |
| **Vision Mode** | Separate magnetic-lens eye shader (`aaki/vision_shader.py`): fluid alien full-orb contour morphing synced to voice energy, morphing dark void pupil, domain-warped laminar flow lines, RGB chromatic aberration shockwaves |
| **Timer Mode** | Scratch-built 5-band refractive crystal-sphere countdown (`aaki/timer_shader.py`): giant digit refracts & folds into concentric cobalt/cyan/yellow/red prism halos, physical spring reactions (+time cyan expand, -time amber compress, pause freeze, final-5s pulse) & golden bloom at `0` |

- **Hover the orb** for the live state tooltip.

---

## What AAKI Can Do (34 Ultra-Lean Tools)

### Apps, Windows & System Care
- **Open apps & sites:** *"Open Chrome / VS Code / Spotify / Calculator"*, *"Open YouTube"*, *"Search YouTube for..."*
- **Close / switch / snap:** *"Close Spotify"*, *"Switch to Chrome"*, *"Put Chrome on the left"*, *"Minimize everything"*
- **System care:** *"Open Night Light / Bluetooth / Wi-Fi / DND"*, *"What's eating my RAM?"*, *"Organize my Downloads"* *(previews first)*
- **Dev workspace:** *"Open AAKI in VS Code"*, *"Check git status in AAKI"*
- **Power:** *"Lock my PC"*, *"Put my PC to sleep"* *(asks confirmation first)*

### Sound, Display & Media
- **Volume:** *"Volume up"*, *"Volume down"*, *"Mute"*, *"Volume 40"*
- **Brightness:** *"Set brightness to 60"*
- **Media concierge:** *"Play / Pause / Next / Previous / Restart / Skip ahead / Go back"*, *"What song is playing?"*, *"Play Starboy on Spotify"*

### Screen & Vision
- **Live screen:** press **`Ctrl + Shift + Space`** or ask *"What's on my screen?"*
- **Vision Mode (continuous):** say *"Watch my screen"* / *"Switch to vision mode"* to morph smoothly into the magnetic-lens eye shader (sends periodic snapshots). Say *"Stop watching my screen"* / *"Exit vision mode"* to return to the normal orb. *(Also toggleable from right-click / tray menu.)*
- **Screenshots:** *"Take a screenshot"* → saves PNG to `Pictures\AAKI\`

### Web & Info
- **Web search & reading:** *"Search the web for..."*, *"Read this URL and summarize it..."* (DuckDuckGo, free, no API key)
- **Weather:** *"What's the weather?"* (Open-Meteo, defaults to your city in `config.yaml`)
- **System status:** *"Check my CPU, RAM, and battery"*

### Gmail (Read & Draft Only — Never Sends)
- **Inbox & search:** *"Check my inbox"*, *"Search emails from..."*
- **Drafts:** *"Draft an email to ... saying ..."*

### Files, Folders & Clipboard
- **Folders:** *"Open Downloads / Documents / Desktop / Pictures / AAKI"*
- **Search & read:** *"Find files named resume in Downloads"*, *"Summarize C:\path\to\file.md"*
- **Clipboard:** *"Explain what I just copied"*, *"Copy that to my clipboard"*

### Memory, Notes, Timers & Reminders
- **Memory:** *"Remember that..."* / *"Forget..."* (stored locally in `memory.json`)
- **Notes:** *"Note: ..."* (appended with timestamp to `notes.md`)
- **Timers (full control):** *"Set a 5-minute timer"*, *"Add 2 minutes"*, *"Take off 30 seconds"*, *"Pause / resume timer"*, *"How much time is left?"*, *"Cancel timer"* — fisheye chromatic glass-lens countdown with curved neighboring digits, RGB refraction, golden bloom, and custom `timer_complete.mp3` alert at `0` (sound also used for reminders)
- **Reminders (full suite):** *"Remind me at 9 PM to..."*, *"Every weekday at 9 AM stretch"*, *"Drink water every 2 hours (high priority)"*, *"Snooze that for 15 minutes"*, *"Move my dentist reminder to Friday"*, *"Mark stretch done"*, *"What's due today?"*, *"Clear done reminders"* — supports recurrence (`daily`, `weekdays`, `weekends`, `weekly`, `monthly`, `hourly`, `every 2h/30m/3d`), snooze, edit/reschedule, priorities (`low`/`normal`/`high`), smart filters (`today`/`tomorrow`/`high`/`recurring`/`done`/`all`), completed history, missed catch-up on startup, Windows tray toast notifications, and `timer_complete.mp3` alert sound

### Custom Routines (`routines.yaml`)
- *"Run focus mode"* → Volume 25 + opens YouTube lo-fi
- *"Wind down"* → Pauses media + Volume 15
- *"Morning brief"* → Weather + system status

### Self-Awareness, Visibility & Diagnostics
- **State preview (visual only):** *"Simulate error state"*, *"Preview vision mode"*, *"Show timer state"*, *"Preview appear state"*, *"Preview disappear state"* (10 s visual simulation — returns cleanly without altering real state)
- **Pin / auto-hide:** *"Stay on screen"*, *"Don't disappear"*, *"You can hide now"*
- Ask *"How do you work?"* or *"Is something wrong with you?"* — AAKI checks its API key status, Gmail setup, wake-word model, config, and recent `aaki.log` entries and reports plainly.

---

## Audio & Battery Notes

- **Laptop speakers (default):** `echo_guard: true`, `barge_in_enabled: false` prevents speaker echo from cutting AAKI off mid-sentence. Interrupt manually with click or `Ctrl + Space`.
- **Headphones:** set `echo_guard: false` in `config.yaml` for true hands-free barge-in.
- **Battery:** wake word ON uses **<1% idle CPU** (energy-gated Vosk grammar mode, ~10–20 min on an 8-hour charge). Right-click → **Wake Word: Off** drops it to ~0%.

---

## Project Structure

```text
aaki/
  main.py            Entry point (PySide6 orb + hotkeys + live engine + wake word + reminders)
  orb.py             Frameless transparent floating orb UI & 30/60 FPS animation loop
  orb_shader.py      HiDPI dark liquid-chrome oil-slick 7-state orb shader
  vision_shader.py   Fluid alien magnetic-lens Vision Mode shader
  timer_shader.py    5-band refractive crystal-sphere countdown timer shader
  dissolve_shader.py 60 FPS 23-droplet obsidian-silver ferrofluid appear/disappear shader
  voice_live.py      Gemini Live WebSocket audio streaming engine (with key fallback pool)
  wakeword.py        Energy-gated offline Vosk wake-word listener
  hotkeys.py         Native Win32 global hotkey listener
  tools.py           All 34 tool declarations and local handlers
  gmail_tool.py      Safe IMAP read + draft-only Gmail helper
  reminders.py       Persistent reminders (recurrence, snooze, edit, priority, history)
  config.py          Config, memory, routines, and self-knowledge prompt builder
config.yaml          Identity, voice, city, hotkeys, idle timeout, echo guard, orb palette
routines.yaml        Custom voice macros
AAKI_GUIDE.txt       Plain-text quick reference (kept in sync with every update)
```
