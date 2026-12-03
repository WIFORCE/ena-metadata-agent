@echo off
REM Builds dist\ENA-Metadata-Agent.exe : one file, no Python needed on the target PC.
REM Run this ONCE on a Windows machine that has Python 3.10+ from python.org.
cd /d "%~dp0"
py -m pip install --upgrade pyinstaller pypdf || goto :error
py -m PyInstaller --noconfirm --onefile --windowed --name ENA-Metadata-Agent --collect-submodules ena_agent --hidden-import pypdf ena_gui.py || goto :error
echo.
echo Built: %~dp0dist\ENA-Metadata-Agent.exe
pause
exit /b 0
:error
echo Build failed.
pause
exit /b 1
