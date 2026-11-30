@echo off
setlocal
cd /d "%~dp0"
title WMS IMG Equipamientos v3

echo ==========================================
echo     WMS - IMG EQUIPAMIENTOS S.A.C.  v3
echo ==========================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (
    set "PYTHON=py -3"
) else (
    where python >nul 2>nul
    if errorlevel 1 goto NO_PYTHON
    set "PYTHON=python"
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Preparando entorno de Python por primera vez...
    %PYTHON% -m venv .venv
    if errorlevel 1 goto ERROR
)

echo [2/3] Verificando dependencias...
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo No se pudieron verificar las dependencias. Si ya estaban instaladas, el sistema intentara iniciar igual.
)

echo [3/3] Iniciando el sistema...
echo El navegador se abrira automaticamente en http://127.0.0.1:5000
echo NO cierres esta ventana mientras uses el sistema. Para apagarlo presiona CTRL+C.
echo.
".venv\Scripts\python.exe" app.py
echo.
echo El sistema se detuvo. Si aparecio un error arriba, toma una captura y enviala a soporte.
pause
exit /b 0

:NO_PYTHON
echo No se encontro Python instalado.
echo Instala Python 3.10 o superior desde https://www.python.org/downloads/
echo IMPORTANTE: durante la instalacion marca "Add Python to PATH".
pause
exit /b 1

:ERROR
echo Ocurrio un error al preparar el entorno. Revisa el mensaje anterior.
pause
exit /b 1
