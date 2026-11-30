@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 원본 영상에서 중국어 목소리만 빼고 배경음을 살리는 기능(Demucs)을 설치합니다.
echo 용량이 2GB 정도 되고 시간이 걸려요. 선택 사항입니다.
.venv\Scripts\python -m pip install demucs soundfile
echo 설치 완료!
pause
