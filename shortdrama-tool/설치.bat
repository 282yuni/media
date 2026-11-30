@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/3] 파이썬 확인 중...
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% --version || (echo 파이썬이 없습니다. https://www.python.org 에서 Python 3.12 를 설치하세요. 설치할 때 "Add python.exe to PATH" 를 꼭 체크하세요. & pause & exit /b 1)
echo [2/3] 가상환경 만드는 중...
if not exist .venv %PY% -m venv .venv
echo [3/3] 필요한 프로그램 설치 중 (몇 분 걸려요)...
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements.txt
echo.
echo 설치 완료! 이제 "실행.bat" 을 더블클릭하세요.
pause
