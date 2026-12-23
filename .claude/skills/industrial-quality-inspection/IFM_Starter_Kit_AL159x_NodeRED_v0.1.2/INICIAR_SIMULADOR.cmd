@echo off
setlocal
pushd "%~dp0" || exit /b 1
start "" "%~dp0LEEME.html"
:done
set "rc=%errorlevel%"
popd
exit /b %rc%
:python
where py >nul 2>nul
if errorlevel 1 (python -B kit.py %1) else (py -3 -B kit.py %1)
exit /b %errorlevel%
