# Speech to Text App

Desktop app for recording speech and showing transcribed text that users can copy and paste.

## Planned Stack

- Python
- PySide6 or PyQt for the desktop UI
- faster-whisper or whisper.cpp for speech recognition
- sounddevice or PyAudio for microphone input

## Initial Goal

Build a minimal app that:

1. Records microphone audio.
2. Allows pause and resume during recording.
3. Converts the full recording to text when the user clicks finish.
4. Shows the text in the app.
5. Lets the user select, copy, and paste the result.

## Run

```powershell
.\run.ps1
```

The first run installs Python dependencies and downloads the Whisper model.
