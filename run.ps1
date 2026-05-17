$ErrorActionPreference = "Stop"

$pythonCommand = Get-Command py -ErrorAction SilentlyContinue
if ($pythonCommand) {
    $python = "py"
} else {
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pythonCommand -or $pythonCommand.Source -like "*WindowsApps*") {
        throw "Python is not installed. Install Python 3.11 or newer from https://www.python.org/downloads/ and run this script again."
    }
    $python = "python"
}

if (-not (Test-Path ".venv")) {
    & $python -m venv .venv
}

.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
