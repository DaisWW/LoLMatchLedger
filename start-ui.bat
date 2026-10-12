@echo off
cd /d "%~dp0"
python -m lol_match_ledger ui
if errorlevel 1 pause
