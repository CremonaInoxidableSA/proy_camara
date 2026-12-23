@echo off
setlocal
pushd "%~dp0" || exit /b 1
call :python verify
if errorlevel 1 goto done
call :python test
:done
set "rc=%errorlevel%"
popd
pause
exit /b %rc%
:python
where py >nul 2>nul
if errorlevel 1 (python -B kit.py %1) else (py -3 -B kit.py %1)
exit /b %errorlevel%
