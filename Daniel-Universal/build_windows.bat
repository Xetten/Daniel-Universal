@echo off
setlocal

rem Builds dist\Daniel-Universal.exe: XDC1 with MSVC, then Daniel with PyInstaller.

set "ROOT_DIR=%~dp0"
cd /d "%ROOT_DIR%"

call "%ROOT_DIR%build_xdc1.bat"
if errorlevel 1 exit /b 1
cd /d "%ROOT_DIR%"

rem quaver_reader (memory reading) needs the .NET 8 SDK. Without it Daniel still works from Quaver's files.
where dotnet >nul 2>nul
if errorlevel 1 goto no_dotnet
dotnet publish "%ROOT_DIR%quaver_reader\QuaverReader.csproj" -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -o "%ROOT_DIR%build\quaver_reader"
if errorlevel 1 exit /b 1
copy /y "%ROOT_DIR%build\quaver_reader\quaver_reader.exe" "%ROOT_DIR%src\quaver_reader.exe" >nul
goto dotnet_done
:no_dotnet
echo Warning: .NET 8 SDK not found, building without quaver_reader (no song-select map, estimated time).
:dotnet_done

set "VENV_DIR=%ROOT_DIR%.venv-windows-build"
if not exist "%VENV_DIR%\Scripts\python.exe" (
  python -m venv "%VENV_DIR%"
  if errorlevel 1 (
    echo Failed to create a virtualenv. Install Python 3 and rerun.
    exit /b 1
  )
)

"%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip >nul
"%VENV_DIR%\Scripts\python.exe" -m pip install pyinstaller numpy pillow websocket-client
if errorlevel 1 exit /b 1

set "ADD_DATA=--add-data src\xdc1.exe;."
if exist src\quaver_reader.exe set "ADD_DATA=%ADD_DATA% --add-data src\quaver_reader.exe;."
if exist src\icon.png set "ADD_DATA=%ADD_DATA% --add-data src\icon.png;."
if exist src\icon.ico set "ADD_DATA=%ADD_DATA% --add-data src\icon.ico;. --icon src\icon.ico"

"%VENV_DIR%\Scripts\python.exe" -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --noconsole ^
  --name "Daniel-Universal" ^
  --collect-all numpy ^
  --collect-all PIL ^
  %ADD_DATA% ^
  src\daniel.py
if errorlevel 1 exit /b 1

echo Build complete: dist\Daniel-Universal.exe
