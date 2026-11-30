@echo off
cd /d "%~dp0"
echo Starting SQLCheck Web at http://localhost:8080 ...
".venv\Scripts\python.exe" -m uvicorn api.index:app --host 0.0.0.0 --port 8080 --reload
if errorlevel 1 pause
