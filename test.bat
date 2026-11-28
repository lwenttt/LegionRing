@echo off
setlocal
cd /d "%~dp0"

rem Unit tests only (no packaging). Requires CRLF line endings - see build.bat.
rem Note: tests\SmokeTest.py does NOT match the "Test*.py" pattern and is never
rem run from here. Launch it manually with: python tests\SmokeTest.py
set "PY=C:\Users\legion\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

"%PY%" -m unittest discover -s tests -t . -p "Test*.py" -v
exit /b %errorlevel%
