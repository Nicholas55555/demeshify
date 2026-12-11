@echo off
setlocal
if exist "%~dp0release\Demeshify-v0.6.0\Demeshify.exe" (
    start "" "%~dp0release\Demeshify-v0.6.0\Demeshify.exe"
    exit /b
)
if exist "%~dp0release\Demeshify-Windows-x64-v0.6.0\Demeshify.exe" (
    start "" "%~dp0release\Demeshify-Windows-x64-v0.6.0\Demeshify.exe"
    exit /b
)
if exist "%~dp0release\Demeshify\Demeshify.exe" (
    start "" "%~dp0release\Demeshify\Demeshify.exe"
    exit /b
)
echo Extract release\Demeshify-Windows-x64-v0.6.0.zip to release\Demeshify-v0.6.0.
echo Then open Demeshify.exe in the extracted folder.
echo To build from source, see docs\PORTABLE_WINDOWS_RELEASE.md.
pause
endlocal
