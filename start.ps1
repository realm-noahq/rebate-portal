# Starts Rebate Portal on http://127.0.0.1:8000  (Ctrl+C to stop)
Set-Location -LiteralPath $PSScriptRoot
.\.venv\Scripts\python.exe manage.py migrate --noinput | Out-Null
Start-Process "http://127.0.0.1:8000/"
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
