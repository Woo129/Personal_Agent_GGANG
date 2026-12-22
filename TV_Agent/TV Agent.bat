@echo off
chcp 65001 > nul
set PYTHONIOENCODING=utf-8
title TV Agent
cd /d "%~dp0"

rem 가상환경이 이 폴더의 venv_h에 있으면 켭니다. 없으면 PATH의 python을 씁니다.
if exist "%~dp0venv_h\Scripts\activate.bat" call "%~dp0venv_h\Scripts\activate.bat"

echo TV Agent 감시를 시작합니다. 이 창을 닫으면 감시가 멈춥니다.
echo.
python main.py

echo.
echo TV Agent가 종료되었습니다.
pause
