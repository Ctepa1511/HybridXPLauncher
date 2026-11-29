@echo off
chcp 65001 >nul
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw launcher.py & exit /b)
where py >nul 2>nul && (start "" py -3 launcher.py & exit /b)
echo Python 3 не найден. Для Windows XP поставьте Python 3.4.4, для Windows 7+ - Python 3.8.10.
pause
