@echo off
setlocal
cd /d "%~dp0"

rem ============================================================
rem  Compile the installer with Inno Setup 6 (ISCC.exe)
rem  Prerequisite: run build.bat first, dist\LegionRing\ must exist
rem  Output:       D:\Tools\LegionRing\installer\LegionRing-Setup-<version>.exe
rem  IMPORTANT: this file MUST keep CRLF line endings.
rem ============================================================

echo [1/3] locating ISCC.exe ...
set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" (
    echo [FAILED] ISCC.exe not found.
    echo          Install it with:  winget install JRSoftware.InnoSetup
    exit /b 1
)
echo        %ISCC%

echo.
echo [2/3] checking bundle ...
if not exist "dist\LegionRing\LegionRing.exe" (
    echo [FAILED] dist\LegionRing\LegionRing.exe missing. Run build.bat first.
    exit /b 1
)
if not exist "build\LegionRing.ico" (
    echo [FAILED] build\LegionRing.ico missing. Run build.bat first.
    exit /b 1
)

echo.
echo [3/3] compiling installer ...
"%ISCC%" "installer.iss"
if errorlevel 1 goto fail

echo.
echo [done] installer compiled, existing setup files:
dir /b /o-d "D:\Tools\LegionRing\installer\LegionRing-Setup-*.exe" 2>nul
for %%F in ("D:\Tools\LegionRing\installer\LegionRing-Setup-*.exe") do echo        %%~nxF  %%~zF bytes  %%~tF
exit /b 0

:fail
echo.
echo [FAILED] installer compilation failed, see the ISCC output above.
exit /b 1
