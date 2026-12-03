@echo off
rem Locates a usable POSIX bash on the Windows laptop and exports it as %BASH%.
rem Works with Git for Windows (typical: C:\Program Files\Git\bin\bash.exe) and MSYS2.
rem The Windows Store WSL relay (WindowsApps\bash.exe) is intentionally not used.
setlocal EnableDelayedExpansion
set "BASH="
call :try "%INPUT_MSYS_ROOT%"
call :try "C:\Program Files\Git"
call :try "%LOCALAPPDATA%\Programs\Git"
call :try "%ProgramFiles%\Git"
call :try "C:\msys64"
call :try "C:\msys2"
call :try "%USERPROFILE%\msys64"
if not defined BASH (
  for /f "delims=" %%i in ('where git 2^>nul') do (
    if not defined BASH call :try "%%~dpi.."
  )
)
if not defined BASH (
  echo ERROR: Git Bash / MSYS2 bash not found.>&2
  echo Install Git for Windows or MSYS2, or set the msys_root input to its installation root.>&2
  exit /b 2
)
endlocal & set "BASH=%BASH%"
exit /b 0

:try
if defined BASH exit /b 0
if "%~1"=="" exit /b 0
if exist "%~1\bin\bash.exe" set "BASH=%~1\bin\bash.exe"
if not defined BASH if exist "%~1\usr\bin\bash.exe" set "BASH=%~1\usr\bin\bash.exe"
if not defined BASH if exist "%~1\bash.exe" set "BASH=%~1\bash.exe"
exit /b 0
