@echo off
setlocal DisableDelayedExpansion
call "%~dp0portable-environment.bat"
if errorlevel 1 exit /b 1
set "ELECTRON_RUN_AS_NODE="
set "ELECTRON_LOG_FILE="
set "NODE_OPTIONS="
set "NODE_PATH="
set "THINKFLOW_TEST_USER_DATA="
set "THINKFLOW_ELECTRON=%THINKFLOW_PORTABLE_ROOT%\.runtime\electron\electron.exe"
if not exist "%THINKFLOW_ELECTRON%" (
    echo Bundled Electron is missing. Use the complete ThinkFlow portable folder. 1>&2
    exit /b 1
)
if not exist "%THINKFLOW_HOME%\desktop" mkdir "%THINKFLOW_HOME%\desktop"
if not exist "%THINKFLOW_HOME%\desktop" exit /b 1
"%THINKFLOW_ELECTRON%" --user-data-dir="%THINKFLOW_HOME%\desktop" "%THINKFLOW_PORTABLE_ROOT%\desktop"
exit /b %errorlevel%
