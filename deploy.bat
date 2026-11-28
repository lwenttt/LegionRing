@echo off
setlocal
cd /d "%~dp0"

rem ============================================================
rem  Deploy the freshly built onedir bundle to D:\Tools\LegionRing (the dev copy we actually run).
rem  Mirror only LegionRing.exe + _internal\ ; config.json,
rem  legionring.log, probe.log and installer\ are left untouched.
rem  Called automatically at the end of build.bat.
rem  IMPORTANT: this file MUST keep CRLF line endings.
rem ============================================================

set "SRC=%~dp0dist\LegionRing"
set "DST=D:\Tools\LegionRing"

if not exist "%SRC%\LegionRing.exe" (
    echo [deploy] FAILED: %SRC%\LegionRing.exe not found, run build.bat first.
    exit /b 1
)

if not exist "%DST%" mkdir "%DST%"

echo [deploy] closing running instance (if any) ...
taskkill /IM LegionRing.exe /F >nul 2>&1

echo [deploy] copying LegionRing.exe ...
robocopy "%SRC%" "%DST%" LegionRing.exe /NJH /NJS /NP /R:2 /W:1 >nul
if errorlevel 8 (
    echo [deploy] FAILED: robocopy returned %errorlevel%
    exit /b 1
)

echo [deploy] mirroring _internal\ ...
robocopy "%SRC%\_internal" "%DST%\_internal" /MIR /NFL /NDL /NJH /NJS /NP /R:2 /W:1 >nul
if errorlevel 8 (
    echo [deploy] FAILED: robocopy returned %errorlevel%
    exit /b 1
)

rem 文档一起同步，避免 D 盘那份 README 长期停留在旧版
if exist "%~dp0README.md" copy /Y "%~dp0README.md" "%DST%\README.md" >nul

echo [deploy] done
for %%F in ("%DST%\LegionRing.exe") do echo         exe: %%~zF bytes   modified %%~tF
echo         dir: %DST%
exit /b 0
