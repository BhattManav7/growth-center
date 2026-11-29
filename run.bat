@echo off
cd /d "%~dp0"
if not exist data\growth_original.db python scripts\seed.py
start "" http://localhost:8000
python gc_server.py
