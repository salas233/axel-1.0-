@echo off
setlocal
cd /d "%~dp0"
title Generar GestoPC.exe

if not exist gestopc.py (
    echo ERROR: no encuentro gestopc.py en esta carpeta.
    echo Pone este .bat junto a gestopc.py y volve a ejecutarlo.
    pause
    exit /b 1
)

echo [0/4] Cerrando GestoPC si esta abierto...
taskkill /f /im GestoPC.exe >nul 2>&1
timeout /t 2 /nobreak >nul

echo Limpiando compilaciones anteriores...
if exist dist rmdir /s /q dist
if exist build rmdir /s /q build
if exist dist\GestoPC.exe (
    echo ERROR: no se puede borrar dist\GestoPC.exe. Algo lo tiene abierto.
    echo Cerra GestoPC desde el icono de la bandeja ^(Salir^), pausa OneDrive
    echo un momento y volve a ejecutar este archivo.
    pause
    exit /b 1
)

if not exist venv\Scripts\python.exe (
    echo [1/4] Creando entorno virtual con Python 3.12...
    py -3.12 -m venv venv
    if errorlevel 1 (
        echo ERROR: no se pudo crear el entorno. Instala Python 3.12 con:
        echo     winget install Python.Python.3.12
        echo y volve a ejecutar este archivo.
        pause
        exit /b 1
    )
) else (
    echo [1/4] Usando el entorno virtual existente.
)

set PY=venv\Scripts\python.exe

echo [2/4] Instalando dependencias...
%PY% -m pip install --upgrade pip
%PY% -m pip install mediapipe==0.10.21 pynput pystray pillow pyinstaller
if errorlevel 1 (
    echo ERROR: fallo la instalacion de dependencias.
    pause
    exit /b 1
)

echo [3/4] Generando el .exe, esto puede tardar varios minutos...
%PY% -m PyInstaller --noconfirm --clean --onefile --noconsole --name GestoPC ^
    --collect-all mediapipe ^
    --hidden-import pystray._win32 ^
    --hidden-import pynput.keyboard._win32 ^
    --hidden-import pynput.mouse._win32 ^
    gestopc.py
if errorlevel 1 (
    echo ERROR: fallo la generacion del .exe.
    echo Si dice "Acceso denegado": cerra GestoPC, pausa la sincronizacion de
    echo OneDrive o mueve esta carpeta fuera de OneDrive ^(por ejemplo a C:\gestos^).
    pause
    exit /b 1
)

echo [4/4] Listo.
echo.
echo Tu programa esta en:  %~dp0dist\GestoPC.exe
echo.
pause
