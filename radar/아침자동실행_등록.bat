@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 윈도우를 켤 때 떡상 레이더가 창 없이 자동으로 켜지게 등록합니다.
set "TARGET=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\떡상레이더.vbs"
> "%TARGET%" echo CreateObject("WScript.Shell").Run """%~dp0.venv\Scripts\pythonw.exe"" ""%~dp0app.py"" --no-browser", 0, False
echo 등록했습니다. 이제 컴퓨터를 켜면 레이더가 뒤에서 켜지고,
echo 정해 둔 시각(기본 아침 7시)에 알아서 수집합니다. 꺼져 있었던 날은 켤 때 수집합니다.
echo 화면은 브라우저에서 http://127.0.0.1:8765 로 여세요.
pause
