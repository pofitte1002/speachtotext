$ErrorActionPreference = "Stop"

$python = "C:\Users\jjiwo\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if (-not (Test-Path $python)) {
    $pythonCommand = Get-Command py -ErrorAction SilentlyContinue
    if ($pythonCommand) {
        $python = "py"
    } else {
        $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
        if (-not $pythonCommand -or $pythonCommand.Source -like "*WindowsApps*") {
            throw "Python is not installed. Install Python 3.11 or newer, or run this from Codex where the bundled Python is available."
        }
        $python = "python"
    }
}

Write-Host "Open http://localhost:8000"
& $python -m http.server 8000
