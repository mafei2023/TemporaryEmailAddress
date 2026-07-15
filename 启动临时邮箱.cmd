@echo off
setlocal
cd /d "%~dp0"

where pyw.exe >nul 2>nul
if errorlevel 1 goto try_pythonw
start "" pyw.exe -3 "%~dp0mail_api_gui.py"
exit /b 0

:try_pythonw
where pythonw.exe >nul 2>nul
if errorlevel 1 goto try_py
start "" pythonw.exe "%~dp0mail_api_gui.py"
exit /b 0

:try_py
where py.exe >nul 2>nul
if errorlevel 1 goto try_python
start "" py.exe -3 "%~dp0mail_api_gui.py"
exit /b 0

:try_python
where python.exe >nul 2>nul
if errorlevel 1 goto no_python
start "" python.exe "%~dp0mail_api_gui.py"
exit /b 0

:no_python
echo Python 3 was not found. Please install Python 3 first.
echo.
pause
exit /b 1
