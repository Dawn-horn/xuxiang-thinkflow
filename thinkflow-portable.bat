@echo off
setlocal DisableDelayedExpansion
call "%~dp0portable-environment.bat" || exit /b 1
"%THINKFLOW_PYTHON%" -B -X utf8 "%THINKFLOW_PORTABLE_ROOT%\run.py" %*
exit /b %errorlevel%
