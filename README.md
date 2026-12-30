# Basic HWI

![Basic HWI widget](Capture.PNG)

A lightweight, always-on-top hardware monitor widget for Windows. Shows CPU, GPU and RAM stats in a small overlay you can position anywhere on screen.

## Features

- CPU, GPU and RAM sections with live readings
- Pulls GPU/CPU data via NVML and Open Hardware Monitor (`http://localhost:8085/data.json`) — OHM is optional, the widget degrades gracefully when it isn't running
- Always-on-top overlay (Windows topmost enforcement via win32)
- Configurable section colors, background color/alpha, text alpha
- Settings window with reset-to-defaults
- Settings persist to `widget_config.json` next to the executable

## Requirements

- Windows
- Python 3.10+ with: `pip install -r requirements.txt` (PyQt6, psutil)
- Optional: [Open Hardware Monitor](https://www.openhardwaremonitor.info/) running for extra sensor data

## Run from source

```
python BasicHWI.py
```

## Build the exe

```
pyinstaller BasicHWI.spec
```

Output lands in `dist/BasicHWI.exe`.

## Notes

- `widget_config.json` is generated at runtime and ignored by git.
- The widget remembers its position between runs.
