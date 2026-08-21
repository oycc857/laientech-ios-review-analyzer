@echo off
setlocal
cd /d "%~dp0"

echo ==============================================
echo  LaienTech iOS Review Analyzer - Windows Run
echo ==============================================
echo.

where python >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Python was not found in PATH.
  echo Install Python 3.10+ and enable "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)

if not exist .venv (
  echo [1/4] Creating virtual environment...
  python -m venv .venv
  if errorlevel 1 (
    echo [ERROR] Failed to create .venv.
    pause
    exit /b 1
  )
) else (
  echo [1/4] Virtual environment already exists.
)

call .venv\Scripts\activate.bat
if errorlevel 1 (
  echo [ERROR] Failed to activate .venv.
  pause
  exit /b 1
)

echo [2/4] Installing/checking dependencies...
python -m pip install -r requirements.txt
if errorlevel 1 (
  echo [ERROR] Dependency installation failed. Read the error above.
  pause
  exit /b 1
)

if not exist .env (
  copy .env.example .env >nul
  echo [3/4] Created .env. Offline demo works without an API key.
) else (
  echo [3/4] Existing .env kept unchanged.
)

echo [4/4] Starting Streamlit...
echo Open http://localhost:8501 if the browser does not open automatically.
echo.
python -m streamlit run app.py

if errorlevel 1 (
  echo.
  echo [ERROR] Streamlit stopped with an error. Read the message above.
  pause
  exit /b 1
)
