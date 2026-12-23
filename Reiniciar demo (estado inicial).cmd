@echo off
setlocal
pushd "%~dp0PC4\Demo" || exit /b 1
echo ============================================================
echo  BORRAR LOS DATOS DE LA DEMO Y EMPEZAR DE CERO
echo ============================================================
echo Se eliminaran pedidos, guias, facturas, conformidades,
echo movimientos bancarios y todas las pruebas hechas hasta ahora.
echo Esta accion NO se puede deshacer.
echo Se conservan: el codigo, los Excel de la carpeta datos y el archivo .env.
echo.
choice /c SN /n /m "Confirmas borrar los datos? (S = si, N = no): "
if errorlevel 2 goto cancelado
if not exist ".env" copy /Y ".template.env" ".env" >nul
if not exist ".env" goto error
echo.
echo Deteniendo la demo y borrando los datos...
docker compose -p segcal-demostracion-final --env-file .env -f compose.yml -f compose.compartir.yml -f compose.final.yml down -v --remove-orphans
if errorlevel 1 goto error
echo Datos borrados.
echo.
echo Levantando la demo limpia (inventario y proveedores se cargan solos)...
popd
call "%~dp0Iniciar_demo.cmd"
exit /b %errorlevel%
:cancelado
echo No se borro nada.
if not defined SEGCAL_PRUEBA pause
popd
exit /b 0
:error
echo Comprueba que Docker Desktop este abierto y en estado "Engine running".
if not defined SEGCAL_PRUEBA pause
popd
exit /b 1
