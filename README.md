# SEGCAL · Demo integrada de la semana 16

Prototipo académico de GE703V (UNI). Integra Comercial, Logística, Finanzas y el Orquestador en un panel web local.

## Arrancar en Windows

Con Git y Docker Desktop instalados, abre Docker Desktop. En PowerShell ejecuta:

```powershell
git clone https://github.com/Farid9P/SEGCAL-Cadena-de-sumistro.git
Set-Location ".\SEGCAL-Cadena-de-sumistro\PC4\Demo"
if (!(Test-Path .env)) { Copy-Item .template.env .env }
docker compose -p segcal-demostracion-semana16 --env-file .env -f compose.yml -f compose.compartir.yml -f compose.semana16.yml up --build -d --wait --wait-timeout 180
```

Abre el [panel de la demo](http://127.0.0.1:15026/). Para probar el chat con IA o la lectura de PDF e imágenes, agrega tu propia clave en `OPENAI_API_KEY=` dentro de `PC4/Demo/.env` y vuelve a ejecutar el comando `up`. Los dos casos de prueba funcionan con la clave vacía.

## Probar los casos

1. **Normal.** Pulsa **Ejecutar caso normal**. Revisa el pedido, la guía y la decisión del Orquestador. En Finanzas, sincroniza y abre la OC `2026-910101`. Registra la conformidad y la factura de prueba por S/ 230.00. Puedes descargar el PDF y preparar el mensaje de WhatsApp para adjuntarlo en un chat de prueba.
2. **Excepción.** Pulsa **Probar precio anterior**. Comercial escala la diferencia de S/ 25 frente a S/ 23. Pulsa **Procesar OC corregida** para continuar con la cotización vigente.

Consulta los [folios, fechas y valores de la demo](PC4/Demo/README.md). El panel genera las OC y la constancia de prueba. Los datos de esta instancia quedan en sus propios volúmenes de Docker. La Semana 15 puede seguir funcionando en el puerto 15020.

## Hacer cambios

Si ya clonaste el repositorio, actualiza tu rama principal con `git switch main` y `git pull --ff-only`.

Crea una rama con `git switch -c mi-cambio`. Si quieres publicar tus cambios y no tienes permiso de escritura, haz un fork y abre un pull request desde allí.

| Componente | Carpeta |
|---|---|
| Comercial | [Agente Comercial/AgenteComercial](Agente%20Comercial/AgenteComercial/) |
| Logística | [Agente de logistica/AgenteLogistica-main](Agente%20de%20logistica/AgenteLogistica-main/) |
| Finanzas | [Agente de Finanzas](Agente%20de%20Finanzas/) |
| Orquestador | [Orquestador SIE](Orquestador%20SIE/) |
| Contratos y lector de documentos | [Integracion SIE](Integracion%20SIE/) |
| Panel y Docker Compose | [PC4/Demo](PC4/Demo/) |

Desde `PC4/Demo`, aplica cambios con estos comandos:

```powershell
docker compose -p segcal-demostracion-semana16 --env-file .env -f compose.yml -f compose.compartir.yml -f compose.semana16.yml up --build -d
docker compose -p segcal-demostracion-semana16 --env-file .env -f compose.yml -f compose.compartir.yml -f compose.semana16.yml restart comercial finanzas orquestador panel
```

El primer comando reconstruye las imágenes y aplica cambios de configuración. El segundo recarga el código Python montado. Usa `docker compose -p segcal-demostracion-semana16 --env-file .env -f compose.yml -f compose.compartir.yml -f compose.semana16.yml stop` para detener la demo y conservar los datos. Para repetir desde cero, detén la instancia de Semana 16 y usa un nombre nuevo después de `-p`. El nuevo nombre crea bases propias y usa el mismo puerto 15026.
