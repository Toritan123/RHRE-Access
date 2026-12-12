@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 app\start.py %*
  goto :eof
)
where python >nul 2>nul
if %errorlevel%==0 (
  python app\start.py %*
  goto :eof
)
echo RHRE AccessにはPython 3が必要です。https://www.python.org/downloads/ から入れてから、もう一度開いてください。
echo RHRE Access needs Python 3. Install it from https://www.python.org/downloads/ and open RHRE Access again.
pause
