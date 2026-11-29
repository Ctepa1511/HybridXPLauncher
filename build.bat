@echo off
rem Сборка HybridXPLauncher.exe. На Windows XP используйте Python 3.4.4 и PyInstaller 3.2.1:
rem   pip install pyinstaller==3.2.1
cd /d "%~dp0"
pyinstaller --onefile --noconsole --name HybridXPLauncher --icon assets\icon.ico launcher.py
if exist dist\HybridXPLauncher.exe (
  copy /y dist\HybridXPLauncher.exe .
  echo Готово: HybridXPLauncher.exe лежит рядом с папками data и assets (иконка окна берётся из assets)
)
pause
