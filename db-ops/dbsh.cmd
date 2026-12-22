@echo off
rem dbsh - Windows launcher (uses seele-backend venv python)
rem Usage: dbsh.cmd [options...]   same as: python db-ops\dbsh.py [options...]
rem Add this directory to PATH to call `dbsh` directly.
rem NOTE: keep this file ASCII-only; cmd.exe parses batch files with the
rem system ANSI codepage and UTF-8 multibyte chars break line parsing.

set "DB_SH_SCRIPT=%~dp0dbsh.py"
set "DB_SH_PY=%~dp0..\seele-backend\.venv\Scripts\python.exe"

if not exist "%DB_SH_PY%" (
    echo [dbsh] venv python not found: %DB_SH_PY%
    echo [dbsh] create seele-backend/.venv first, or run: python "%DB_SH_SCRIPT%" %*
    exit /b 1
)

"%DB_SH_PY%" "%DB_SH_SCRIPT%" %*
exit /b %ERRORLEVEL%
