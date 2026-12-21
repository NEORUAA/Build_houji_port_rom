@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py >nul 2>nul
if errorlevel 1 (
    python flash.py %*
) else (
    py -3 flash.py %*
)
set "result=%errorlevel%"
popd
if "%~1"=="" pause
exit /b %result%
