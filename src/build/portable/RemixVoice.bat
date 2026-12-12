@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 app\start_remixvoice.py %*
  goto :eof
)
where python >nul 2>nul
if %errorlevel%==0 (
  python app\start_remixvoice.py %*
  goto :eof
)
echo RemixVoiceにはPython 3が必要です。https://www.python.org/downloads/ から入れてから、もう一度開いてください。
echo RemixVoice needs Python 3. Install it from https://www.python.org/downloads/ and open RemixVoice again.
pause
