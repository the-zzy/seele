@echo off
rem dbsh - repo root launcher (forwards to db-ops\dbsh.cmd)
rem Usage: dbsh.cmd [options...]   same as: python db-ops\dbsh.py [options...]
rem ASCII-only file, see db-ops\dbsh.cmd for details.

call "%~dp0db-ops\dbsh.cmd" %*
exit /b %ERRORLEVEL%
