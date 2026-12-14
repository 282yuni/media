@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 떡상 레이더 (이 창을 닫으면 꺼집니다)
if not exist .venv\Scripts\python.exe (echo 먼저 "설치.bat" 을 실행해 주세요. & pause & exit /b 1)
.venv\Scripts\python -m pip install -q -U yt-dlp >nul 2>nul
.venv\Scripts\python app.py
pause
