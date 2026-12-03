@echo off
REM Double-click to start the ENA metadata agent GUI (needs Python from python.org).
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw ena_gui.py & exit /b)
where py >nul 2>nul && (start "" py ena_gui.py & exit /b)
start "" python ena_gui.py
