# Speech to Text App

Web and desktop app for recording speech and showing transcribed text that users can copy and paste.

## Planned Stack

- Python
- PySide6 or PyQt for the desktop UI
- faster-whisper or whisper.cpp for speech recognition
- sounddevice or PyAudio for microphone input

## Initial Goal

Build a minimal app that:

1. Records microphone audio.
2. Allows pause and resume during recording.
3. Converts speech to text while recording is still running.
4. Saves completed recordings inside the app database.
5. Shows past recordings on the home screen.
6. Exports saved recordings as TXT, WAV, or JSON from the home screen.
7. Lets the user select, copy, and paste the result.

## Run

### Web app

```powershell
.\run-web.ps1
```

Open `http://localhost:8000`.

### Desktop app

```powershell
.\run.ps1
```

The first run installs Python dependencies and downloads the Whisper model.
