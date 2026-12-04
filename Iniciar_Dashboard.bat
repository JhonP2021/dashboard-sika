@echo off
setlocal
cd /d "%~dp0"

rem Ruta de la base de Access de produccion. Es lo unico que hay que configurar.
rem Ejemplo: set "RUTA_ACCESS=C:\Datos\Produccion.accdb"
set "RUTA_ACCESS=C:\Users\Public\Wonderware\Intouch Applications\Sika\database\reportba.mdb.accdb"
if defined RUTA_ACCESS set "ACCESS_DB_PATH=%RUTA_ACCESS%"

rem --- Logs ---------------------------------------------------------------
rem Un archivo por dia en la carpeta logs. Se borran los de mas de 30 dias.
if not exist "%~dp0logs" mkdir "%~dp0logs"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "HOY=%%i"
set "LOG=%~dp0logs\dashboard_%HOY%.log"
forfiles /p "%~dp0logs" /m *.log /d -30 /c "cmd /c del @path" >nul 2>&1

rem Salida de Python sin buffer, para que el log se escriba en tiempo real.
set "PYTHONUNBUFFERED=1"

call :log "=================================================="
call :log "Inicio del Dashboard SIKA"
call :log "Usuario: %USERNAME%  Equipo: %COMPUTERNAME%"
call :log "Ruta Access: %ACCESS_DB_PATH%"

if not defined ACCESS_DB_PATH (
    call :log "ERROR: Debes ingresar la ruta del archivo .accdb en RUTA_ACCESS."
    echo Ejemplo: set "RUTA_ACCESS=C:\Datos\Produccion.accdb"
    pause
    exit /b 1
)

if not exist "%ACCESS_DB_PATH%" (
    call :log "ERROR: No existe la base de Access: %ACCESS_DB_PATH%"
    pause
    exit /b 1
)

where python >nul 2>&1
if errorlevel 1 (
    call :log "ERROR: Python no esta instalado o no esta en PATH."
    pause
    exit /b 1
)

for /f "delims=" %%v in ('python --version 2^>^&1') do call :log "Python: %%v"
call :log "Iniciando Streamlit en http://localhost:8501"
echo Log: %LOG%
echo.

rem Muestra la salida en pantalla y la guarda en el log al instante, linea a
rem linea, con fecha y hora (scripts\run_with_log.py). Cambia de archivo a
rem medianoche si el dashboard queda abierto varios dias.
python "%~dp0scripts\run_with_log.py" "%~dp0logs" app.py --server.address=localhost --server.port=8501 --server.headless=false

call :log "Dashboard detenido."
pause
exit /b 0

rem --- Escribe en pantalla y en el log con fecha y hora ---------------------
:log
echo %~1
for /f "delims=" %%t in ('powershell -NoProfile -Command "Get-Date -Format 'yyyy-MM-dd HH:mm:ss'"') do >>"%LOG%" echo %%t  %~1
exit /b 0