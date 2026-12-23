@echo off
setlocal
pushd "%~dp0PC4\Demo" || exit /b 1
if not exist ".env" copy /Y ".template.env" ".env" >nul
if not exist ".env" goto error
docker compose -p segcal-demostracion-final --env-file .env -f compose.yml -f compose.compartir.yml -f compose.final.yml up --build -d --wait --wait-timeout 180
if errorlevel 1 goto error
set "PORT=15029"
for /f "tokens=2 delims=:" %%P in ('docker compose -p segcal-demostracion-final --env-file .env -f compose.yml -f compose.compartir.yml -f compose.final.yml port acceso 8080') do set "PORT=%%P"
echo Demo disponible en http://127.0.0.1:%PORT%/
if not defined SEGCAL_PRUEBA start "" "http://127.0.0.1:%PORT%/"
popd
exit /b 0
:error
echo Comprueba Docker Desktop y los puertos. Consulta la pagina 16 de la guia.
if not defined SEGCAL_PRUEBA pause
popd
exit /b 1
