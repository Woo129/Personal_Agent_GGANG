@echo off
chcp 65001 > nul
set PYTHONIOENCODING=utf-8
title TV Agent
cd /d "%~dp0"

rem 1. Python 확인
python --version > nul 2>&1
if errorlevel 1 (
  echo Python이 없습니다. python.org에서 설치할 때 Add python.exe to PATH를 체크하세요.
  pause
  exit /b 1
)

rem 2. 처음 한 번만: 가상환경 만들기와 패키지 설치
if not exist "venv_h\Scripts\python.exe" (
  echo 처음 실행이라 준비 중입니다. 몇 분 걸릴 수 있습니다.
  python -m venv venv_h
)
if not exist "venv_h\installed.txt" (
  "venv_h\Scripts\python.exe" -m pip install -r requirements.txt && echo done> "venv_h\installed.txt"
)
if not exist "venv_h\installed.txt" (
  echo 패키지 설치에 실패했습니다. 위의 오류 메시지를 확인하세요.
  pause
  exit /b 1
)

rem 3. 처음 한 번만: Gemini API 키 입력. 다음부터는 저장된 값을 씁니다.
set "NEWKEY="
if not defined GOOGLE_API_KEY set "NEWKEY=1"
if defined NEWKEY set /p "GOOGLE_API_KEY=Gemini API 키를 붙여넣고 Enter: "
if not defined GOOGLE_API_KEY (
  echo API 키가 없어 종료합니다.
  pause
  exit /b 1
)
if defined NEWKEY setx GOOGLE_API_KEY "%GOOGLE_API_KEY%" > nul

rem 4. 감시 시작
echo TV Agent 감시를 시작합니다. 이 창을 닫으면 감시가 멈춥니다.
echo.
"venv_h\Scripts\python.exe" main.py

echo.
echo TV Agent가 종료되었습니다.
pause
