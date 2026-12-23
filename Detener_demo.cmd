@echo off
setlocal
pushd "%~dp0PC4\Demo" || exit /b 1
if not exist ".env" copy /Y ".template.env" ".env" >nul
if not exist ".env" goto error
docker compose -p segcal-demostracion-final --env-file .env -f compose.yml -f compose.compartir.yml -f compose.final.yml stop
if errorlevel 1 goto error
echo Demo detenida. Datos conservados.
popd
exit /b 0
:error
echo Comprueba Docker Desktop y los puertos. Consulta la pagina 16 de la guia.
if not defined SEGCAL_PRUEBA pause
popd
exit /b 1
