@echo off
setlocal
cd /d "%~dp0"
title WMS IMG - Inicio

echo ==========================================
echo       MINI WMS - IMG EQUIPAMIENTOS
echo ==========================================
echo.

REM Detectar Python
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 --version
    if errorlevel 1 goto NO_PYTHON
    set "PYTHON=py -3"
) else (
    where python >nul 2>nul
    if errorlevel 1 goto NO_PYTHON
    python --version
    if errorlevel 1 goto NO_PYTHON
    set "PYTHON=python"
)

REM Crear entorno virtual solo la primera vez
if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Preparando entorno de Python...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto ERROR
)

echo.
echo [2/3] Verificando e instalando dependencias...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto ERROR
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto ERROR

echo.
echo [3/3] Iniciando WMS IMG...
echo.
echo Cuando aparezca el mensaje de servidor activo, abre:
echo http://127.0.0.1:5000
echo.
echo Para cerrar el sistema, vuelve a esta ventana y presiona CTRL+C.
start "" "http://127.0.0.1:5000"
".venv\Scripts\python.exe" app.py
goto FIN

:NO_PYTHON
echo No se encontro Python instalado.
echo Instala Python 3.10 o superior desde:
echo https://www.python.org/downloads/
echo IMPORTANTE: durante la instalacion marca "Add Python to PATH".
echo Luego vuelve a ejecutar INICIAR_WMS.bat.
pause
exit /b 1

:ERROR
echo.
echo Ocurrio un error al preparar o iniciar el WMS.
echo Revisa el mensaje anterior. Si es un problema de conexion,
echo verifica tu internet y vuelve a ejecutar este archivo.
pause
exit /b 1

:FIN
pause
endlocal
