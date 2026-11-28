@echo off
setlocal
cd /d "%~dp0"

rem ============================================================
rem  LegionRing one-click build: icon -> unit tests -> onedir bundle -> deploy
rem  Output: dist\LegionRing\LegionRing.exe (+ _internal\)
rem          D:\Tools\LegionRing\   (auto-deployed copy, always latest)
rem  Notes:
rem    * onedir (not onefile): starts instantly, no %TEMP% extraction,
rem      fewer AV false positives, and the task-scheduler path stays stable.
rem    * --uac-admin embeds requireAdministrator in the manifest: WMI on
rem      root\WMI is unreadable without elevation, so this is mandatory.
rem  IMPORTANT: this file MUST be saved with CRLF line endings.
rem             cmd.exe does not accept LF-only .bat files: it swallows the
rem             first character of every line and tries to execute rem text.
rem ============================================================

set "PY=C:\Users\legion\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo [env] interpreter: %PY%
"%PY%" --version
if errorlevel 1 goto fail

echo.
echo [1/5] generating build\LegionRing.ico ...
"%PY%" MakeIcon.py
if errorlevel 1 goto fail

echo.
echo [2/5] running unit tests ...
"%PY%" -m unittest discover -s tests -t . -p "Test*.py"
if errorlevel 1 goto fail

echo.
echo [3/5] archiving previous bundle (rename, no delete) ...
rem PyInstaller wipes dist\LegionRing before rebuilding, and a ~200-file recursive
rem delete is refused by the host delete policy. Moving the old bundle out of the
rem way is a pure rename: it always succeeds, and the previous build stays on disk
rem for rollback. dist\archive is never read by the build - delete it any time.
"%PY%" "%~dp0build_fs.py" --archive
if errorlevel 1 goto fail

echo.
echo [4/5] packaging onedir bundle ...
rem The .spec is hand-maintained: it filters out unused Qt payload *before*
rem COLLECT, so the bundle is lean from the start and no post-trim is needed.
rem Options that conflict with a spec file (--name/--onedir/--icon/...) must not
rem be passed here - they live inside build\LegionRing.spec now.
set "DIST=%~dp0dist"
set "WORK=%~dp0build\pyi"
set "SPEC=%~dp0build\LegionRing.spec"

"%PY%" -m PyInstaller --noconfirm --distpath "%DIST%" --workpath "%WORK%" "%SPEC%"
if errorlevel 1 goto fail

echo.
echo [done] dist\LegionRing\LegionRing.exe
if exist "dist\LegionRing\LegionRing.exe" for %%F in ("dist\LegionRing\LegionRing.exe") do echo        exe size: %%~zF bytes
"%PY%" "%~dp0build_fs.py" --report

echo.
echo [5/5] deploying to D:\Tools\LegionRing ...
call "%~dp0deploy.bat"
if errorlevel 1 echo [warn] deploy failed, dist\ is still up to date.

echo.
echo Next: run build_installer.bat to produce the setup exe.
exit /b 0

:fail
echo.
echo [FAILED] build aborted, check the output above.
exit /b 1
