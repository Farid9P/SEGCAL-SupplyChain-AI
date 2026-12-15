# Demo integrada de la PC4

El panel abre Comercial, Logística y Finanzas, y muestra la decisión del Orquestador. El ensayo usa bases dedicadas y documentos sintéticos. Los documentos del repositorio sirvieron para identificar los campos de la OC, la guía y la factura. Esta demo usa importes sin impuestos y conformidad previa como supuestos de prueba.

## Un archivo local para la clave de OpenAI

Desde la raíz del proyecto, en PowerShell:

```powershell
Set-Location ".\PC4\Demo"
if (!(Test-Path .env)) { Copy-Item .template.env .env }
notepad .env
```

Escribe la clave del proyecto a la derecha de `OPENAI_API_KEY=` y guarda el archivo local. Compose pasa esta configuración a Comercial, Logística y Finanzas. La verificación del Orquestador y los casos de la demo se pueden ensayar con la clave vacía. El chat con IA y la lectura de PDF o imágenes usan la clave cuando haces esas pruebas.

Para GitHub, incluye `.template.env` con el campo de la clave vacío. Git y Docker excluyen el `.env` local. Si el archivo ya estaba versionado en un repositorio, verifica su estado con `git ls-files -- PC4/Demo/.env` antes de publicar. Publica el código y las muestras sintéticas de la demo. El ZIP original de Comercial incluye configuración local y queda excluido por `.gitignore`.

## Arrancar los agentes

### Semana 16

Con Docker Desktop actualizado y desde esta carpeta, ejecuta:

```powershell
if (!(Test-Path .env)) { Copy-Item .template.env .env }
docker compose -p segcal-demostracion-semana16 --env-file .env -f compose.yml -f compose.compartir.yml -f compose.semana16.yml up --build -d --wait --wait-timeout 180
```

Abre el [panel de Semana 16](http://127.0.0.1:15026/). Los accesos a los tres agentes están en el panel. Docker crea los volúmenes `segcal-demostracion-semana16_ensayo` (SQLite) y `segcal-demostracion-semana16_postgres-demo` (PostgreSQL). La instancia de Semana 15 puede seguir atendiendo en el puerto 15020. Para empezar otra corrida de Semana 16 desde cero, detén la instancia que ocupa el puerto 15026 y utiliza un nombre nuevo con `-p`.

### Puertos individuales

Con Docker Desktop abierto y desde `PC4\Demo`, ejecuta:

```powershell
docker info --format '{{.ServerVersion}}'
docker compose -p segcal-pc4 --env-file .env config --quiet
docker compose -p segcal-pc4 --env-file .env up --build -d --wait --wait-timeout 180
docker compose -p segcal-pc4 ps
```

Cuando los servicios estén listos, abre el [panel](http://127.0.0.1:15010).

| Servicio | Página local | Verificación |
|---|---|---|
| Comercial | [Abrir Comercial](http://127.0.0.1:15000) | Junto a **Armar cotización**, usa **Elegir perfil** y pulsa **Entrar**. Puedes seleccionar un cliente de prueba activo del directorio, Asesor o Supervisor. La opción **Cambiar perfil** está en la cabecera de cada área. Supervisor puede revisar escalamientos. |
| Logística | [Abrir Logística](http://127.0.0.1:18000) | Usa **Consultar pedido** con la referencia mostrada en el panel. Revisa el folio comercial, la cotización de origen, la guía y el saldo de unidades. |
| Orquestador | Resultado en el panel | Consulta el pedido de Comercial y la guía de Logística. Verifica la OC, el folio PED, la versión, las variantes y las cantidades. Si hay diferencias, devuelve el motivo y el responsable de corregirlas. |
| Finanzas | [Abrir Finanzas](http://127.0.0.1:15001) | Pulsa **Sincronizar despachos**. En **Expedientes despachados**, elige **Abrir expediente** en la fila de la OC. Revisa el resultado del Orquestador y la conformidad antes de registrar la factura de prueba. |

Para revisar un arranque fallido, usa `docker compose -p segcal-pc4 logs --tail 60`.

### Repetir con bases nuevas

Desde `PC4\Demo`, detén el proyecto actual para liberar los puertos y arranca otro con un nombre que aún no hayas usado.

```powershell
docker compose -p segcal-pc4 --env-file .env stop
docker compose -p segcal-pc4-repeticion --env-file .env up --build -d --wait
```

El proyecto nuevo usa los mismos archivos, la misma clave y la misma URL del panel. Compose crea volúmenes propios para sus bases. Para volver a la primera corrida, detén `segcal-pc4-repeticion` y ejecuta `docker compose -p segcal-pc4 --env-file .env up -d --wait`.

## Caso normal · La OC coincide con la versión vigente

1. Pulsa **Ejecutar caso normal** en el panel. La OC `2026-910101` tiene 10 pares a S/ 23. Comercial la acepta contra la versión 3 y envía el pedido a Logística. El panel simula el registro de la guía `GR-PC4-01`.
2. Muestra **Orquestador: expediente verificado** en el panel. En Comercial y Logística puedes consultar los documentos que usó para verificar el folio PED, la OC y la **cotización v3**. Logística muestra saldo por despachar de cero.
3. En Finanzas, sincroniza y abre `2026-910101`. Registra la conformidad de 10 pares el **11/12/2026**, con un operador y un receptor ficticios. Puedes descargar la constancia sintética del panel. Si tienes clave, súbela mediante **Leer y revisar PDF**. Revisa los datos y guarda. También puedes introducirlos en el formulario manual.
4. Registra la factura ficticia `FV-PC4-01` por **S/ 230.00**, emisión **11/12/2026**, vencimiento **26/12/2026**. Verifica la bitácora y **S/ 230.00 por cobrar**. Al volver al panel, aparece el folio de la factura.

## Excepción · La OC usa el precio anterior

1. Pulsa **Probar precio anterior**. La OC `2026-910102` trae S/ 25 de la versión 2 frente a S/ 23 de la versión 3. Aparece un escalamiento `OC_NO_COINCIDE` por `PRECIO_DIFERENTE`. Muestra el importe recibido y el vigente. Todavía no hay pedido, guía ni factura para esa referencia.
2. Para mostrar el trabajo del supervisor, abre Comercial con el perfil **Supervisor**, entra en **Escalamientos** y abre la diferencia de precio. En **Registrar la OC corregida**, ingresa 10 pares a S/ 23 y propone los datos de entrega. Cambia al cliente de prueba de la OC y abre **Mis documentos → Mis pedidos → Confirmar entrega**. Completa la fecha, quién recibe, la dirección y el horario, y confirma. Entonces se crea el pedido con la v3 y se cierra el escalamiento con el folio vinculado. Puedes usar **Volver a verificar el expediente** en el panel para registrar la guía de prueba y consultar al Orquestador.

Los botones **Ejecutar caso normal** y **Procesar OC corregida** del panel simulan la confirmación del cliente con los datos de prueba precargados. Si el asesor o el supervisor ya solicitó una confirmación para la OC, el panel espera a que la complete el cliente.

## Operar fuera de los botones de la demo

- En Comercial, valida la OC de la cotización vigente. Si la registra un asesor o supervisor, queda en espera hasta que el cliente confirme quién recibe, dónde, cuándo y en qué horario. Si el cliente envía la OC desde el asistente, confirma esos datos en el mismo formulario. Usa una referencia numérica o el formato `AAAA-NNNNNN` para que se vincule automáticamente a Logística.
- En Logística, abre **Pedidos y entregas**. Los pedidos aceptados llegan desde Comercial. Si falta un dato acordado, abre **Acciones manuales → Confirmar datos de entrega**. Logística prepara y registra la guía. Inventario y Abastecimiento tienen sus propias vistas.
- En Finanzas, la OC aparece tras sincronizar el evento de despacho. El Orquestador comprueba el vínculo entre pedido, versión y guía. Finanzas revisa la conformidad del cliente antes de facturar y dispone de vistas para el auxiliar y la conciliación bancaria.
- La demo reutiliza sus OC y guías fijas. **Volver a verificar el expediente** conserva las referencias sin crear duplicados. Usa un proyecto Compose nuevo para repetir la creación de ambos casos desde cero y mantener la corrida anterior.

## Probar OpenAI por separado

- **Comercial**. En la cotización vigente del caso que todavía no hayas procesado, abre **Registrar una OC recibida → Leer y revisar archivo** y carga la OC sintética en PDF que descargaste del panel. Comprueba el precio, consulta stock y revisa los datos. Para dejar que el panel ejecute el caso, vuelve al expediente sin confirmar el pedido.
- **Logística**. Carga el mismo PDF con **Subir documento → Orden de compra**. Revisa la tabla y pulsa **Verificar stock**. El panel guarda la orden y la guía durante la demo.
- **Finanzas**. Prueba la constancia del caso normal y revisa que la OC, la guía, el receptor y la cantidad se puedan corregir antes de guardar.

Para verificar los chats con IA, en Comercial pregunta por el producto de prueba sin usar un botón. En Logística, después del caso normal, pregunta «¿Qué guía se registró para la OC 910101?». Contrasta la respuesta con la ficha del pedido.
