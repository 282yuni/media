@echo off
chcp 65001 >nul
setlocal
title 영상 나누기 (메일 첨부용)

if "%~1"=="" (
  echo.
  echo  사용법: 영상 파일을 이 아이콘 위에 끌어다 놓으세요.
  echo.
  pause
  exit /b
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo.
  echo  영상 도구가 없어서 지금 설치합니다. 잠시 기다려 주세요...
  winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
  echo.
  echo  설치가 끝났습니다. 이 창을 닫고, 영상을 다시 끌어다 놓아 주세요.
  pause
  exit /b
)

set "SRC=%~1"
set "OUT=%~dp1%~n1_나눔"
if not exist "%OUT%" mkdir "%OUT%"

echo.
echo  영상을 2분씩 나누는 중입니다. 10분 영상이면 몇 분 걸립니다...
echo.
ffmpeg -hide_banner -loglevel error -stats -y -i "%SRC%" ^
  -vf "scale=-2:720" -c:v libx264 -preset veryfast -b:v 1000k -maxrate 1200k -bufsize 2000k ^
  -c:a aac -b:a 96k ^
  -f segment -segment_time 120 -reset_timestamps 1 -force_key_frames "expr:gte(t,n_forced*120)" ^
  "%OUT%\조각_%%02d.mp4"

if errorlevel 1 (
  echo.
  echo  나누다가 문제가 생겼습니다. 이 창 내용을 캡처해서 보내 주세요.
  pause
  exit /b
)

echo.
echo  끝났습니다. 아래 폴더의 조각 파일들을 순서대로 지메일에 첨부해서 보내 주세요.
echo  (메일 한 통에 조각 하나씩, 제목에 1/5, 2/5 처럼 번호를 붙여 주세요)
echo.
echo  %OUT%
explorer "%OUT%"
pause
