@echo off
for %%I in ("%~dp0.") do set "THINKFLOW_PORTABLE_ROOT=%%~fI"
set "THINKFLOW_HOME=%THINKFLOW_PORTABLE_ROOT%\.thinkflow-home"
set "THINKFLOW_PYTHON=%THINKFLOW_PORTABLE_ROOT%\.runtime\python\python.exe"
if not exist "%THINKFLOW_PYTHON%" (
  >&2 echo Embedded Python is missing. Run the launcher from the complete ThinkFlow portable folder.
  exit /b 1
)

set "TEMP=%THINKFLOW_HOME%\tmp"
set "TMP=%TEMP%"
set "USERPROFILE=%THINKFLOW_HOME%\profile"
set "HOME=%USERPROFILE%"
set "APPDATA=%USERPROFILE%\Roaming"
set "LOCALAPPDATA=%USERPROFILE%\Local"
set "GIT_CONFIG_GLOBAL=%THINKFLOW_HOME%\gitconfig"
set "GIT_CONFIG_NOSYSTEM=1"
for %%D in ("%TEMP%" "%APPDATA%" "%LOCALAPPDATA%") do (
  if not exist "%%~D\." mkdir "%%~D"
  if not exist "%%~D\." exit /b 1
)

set "PATH=%THINKFLOW_PORTABLE_ROOT%\.runtime\git\cmd;%THINKFLOW_PORTABLE_ROOT%\.runtime\python;%PATH%"
exit /b 0
