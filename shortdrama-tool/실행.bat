@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv (echo 먼저 "설치.bat" 을 실행하세요. & pause & exit /b 1)
echo 숏드라마 스튜디오를 여는 중... 잠시 뒤 브라우저가 열려요. 이 창은 닫지 마세요.
.venv\Scripts\python app.py
pause
