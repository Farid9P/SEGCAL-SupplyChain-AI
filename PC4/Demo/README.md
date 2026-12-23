# Demo integrada de la PC4

El panel abre Comercial, Logística, Finanzas y Mantenimiento, y muestra la decisión del Orquestador. El ensayo usa bases dedicadas y documentos sintéticos. Los documentos del repositorio sirvieron para identificar los campos de la OC, la guía y la factura. Esta demo usa importes sin impuestos y conformidad previa como supuestos de prueba.

## Un archivo local para la clave de OpenAI

Desde la raíz del proyecto, en PowerShell:

```powershell
Set-Location ".\PC4\Demo"
if (!(Test-Path .env)) { Copy-Item .template.env .env }
notepad .env
```

Escribe la clave del proyecto a la derecha de `OPENAI_API_KEY=` y guarda el archivo local. Compose pasa esta configuración a Comercial, Logística, Finanzas y Mantenimiento. La verificación del Orquestador y los casos de la demo se pueden ensayar con la clave vacía. El chat con IA y la lectura de PDF o imágenes usan la clave cuando haces esas pruebas.

Para GitHub, incluye `.template.env` con el campo de la clave vacío. Git y Docker excluyen el `.env` local. Si el archivo ya estaba versionado en un repositorio, verifica su estado con `git ls-files -- PC4/Demo/.env` antes de publicar. Publica el código y las muestras sintéticas de la demo. El ZIP original de Comercial incluye configuración local y queda excluido por `.gitignore`.

## Arrancar los agentes

### Demostración final

Con Docker Desktop actualizado y desde esta carpeta, ejecuta:

```powershell
if (!(Test-Path .env)) { Copy-Item .template.env .env }
docker compose -p segcal-demostracion-final --env-file .env -f compose.yml -f compose.compartir.yml -f compose.final.yml up --build -d --wait --wait-timeout 180
```

Abre el [panel de Demostración final](http://127.0.0.1:15029/). Los accesos a los cuatro agentes están en el panel. Docker crea los volúmenes `segcal-demostracion-final_ensayo` (SQLite) y `segcal-demostracion-final_postgres-demo` (PostgreSQL), flota (SQLite) y enlace-flota (token local). Si el puerto está ocupado, configura SEGCAL_PUERTO=15030 en .env y vuelve a iniciar. Para empezar otra corrida de Demostración final desde cero, detén la instancia que ocupa el puerto 15029 y utiliza un nombre nuevo con `-p`.

## Caso normal · La OC coincide con la versión vigente

1. Pulsa **Ejecutar caso normal** en el panel. La OC `2026-910101` tiene 10 pares a S/ 23. Comercial la acepta contra la versión 3 y envía el pedido a Logística. El panel simula el registro de la guía `GR-PC4-01`.
2. Muestra **Orquestador: expediente verificado** en el panel. En Comercial y Logística puedes consultar los documentos que usó para verificar el folio PED, la OC y la **cotización v3**. Logística muestra saldo por despachar de cero.
3. En Finanzas, sincroniza y abre `2026-910101`. Registra la conformidad de 10 pares el **día del despacho**, con un operador y un receptor ficticios. Puedes descargar la constancia sintética del panel. Si tienes clave, súbela mediante **Leer y revisar PDF**. Revisa los datos y guarda. También puedes introducirlos en el formulario manual.
4. Registra la factura de prueba por **S/ 230.00** (el folio lo asigna el sistema, serie `FP01`), emisión **el día de la conformidad** y vencimiento **15 días después de la emisión**. Verifica la bitácora y **S/ 230.00 por cobrar**. Al volver al panel, aparece el folio de la factura.

## Excepción · La OC usa el precio anterior

1. Pulsa **Probar precio anterior**. La OC `2026-910102` trae S/ 25 de la versión 2 frente a S/ 23 de la versión 3. Aparece un escalamiento `OC_NO_COINCIDE` por `PRECIO_DIFERENTE`. Muestra el importe recibido y el vigente. Todavía no hay pedido, guía ni factura para esa referencia.
2. Para mostrar el trabajo del supervisor, abre Comercial con el perfil **Supervisor**, entra en **Escalamientos** y abre la diferencia de precio. En **Registrar la OC corregida**, ingresa 10 pares a S/ 23 y propone los datos de entrega. Cambia al cliente de prueba de la OC y abre **Mis documentos → Mis pedidos → Confirmar entrega**. Completa la fecha, quién recibe, la dirección y el horario, y confirma. Entonces se crea el pedido con la v3 y se cierra el escalamiento con el folio vinculado. Puedes usar **Volver a verificar el expediente** en el panel para registrar la guía de prueba y consultar al Orquestador.

Los botones **Ejecutar caso normal** y **Procesar OC corregida** del panel simulan la confirmación del cliente con los datos de prueba precargados. Si el asesor o el supervisor ya solicitó una confirmación para la OC, el panel espera a que la complete el cliente.

## Operar fuera de los botones de la demo

- En Comercial, valida la OC de la cotización vigente. Si la registra un asesor o supervisor, queda en espera hasta que el cliente confirme quién recibe, dónde, cuándo y en qué horario. Si el cliente envía la OC desde el asistente, confirma esos datos en el mismo formulario. Usa una referencia numérica o el formato `AAAA-NNNNNN` para que se vincule automáticamente a Logística.
- En Logística usa **Registrar despacho** con el PED o la OC, selecciona una placa y confirma. Revisa **Guías** para descargar el PDF o Excel. Si hay faltantes, consulta el plan de abastecimiento.
- En Finanzas, la OC aparece tras sincronizar el evento de despacho. El Orquestador comprueba el vínculo entre pedido, versión y guía. Finanzas revisa la conformidad del cliente antes de facturar y dispone de vistas para el auxiliar y la conciliación bancaria.
- La demo reutiliza sus OC y guías fijas. **Volver a verificar el expediente** conserva las referencias sin crear duplicados. Usa un proyecto Compose nuevo para repetir la creación de ambos casos desde cero y mantener la corrida anterior.

## Probar OpenAI por separado

- **Comercial**. En la cotización vigente del caso que todavía no hayas procesado, abre **Registrar una OC recibida → Leer y revisar archivo** y carga la OC sintética en PDF que descargaste del panel. Comprueba el precio, consulta stock y revisa los datos. Para dejar que el panel ejecute el caso, vuelve al expediente sin confirmar el pedido.
- **Logística**. Usa **Subir PDF** para revisar la OC. Evita volver a registrar los documentos que ya ingresaron por el panel.
- **Finanzas**. Prueba la constancia del caso normal y revisa que la OC, la guía, el receptor y la cantidad se puedan corregir antes de guardar.

Para verificar los chats con IA, en Comercial pregunta por el producto de prueba sin usar un botón. En Logística, después del caso normal, pregunta «¿Qué guía se registró para la OC 910101?». Contrasta la respuesta con la ficha del pedido.

## Recepción, plazos y excepciones

1. En Logística, abre las acciones manuales. Después de la última salida indica la OC, fecha real y responsable. Marca la verificación de recepción y pulsa **Confirmar entrega**. Hazlo únicamente con evidencia de recepción. El indicador de Comercial compara esa fecha con el plazo inicial. La reprogramación conserva la referencia original.
2. Para ensayar una avería, registra en Mantenimiento una falla que inmovilice TR-01 antes de despachar. Prueba PC4DEMO y luego PC4RESP. Si cambia el plazo, registra también la reprogramación en Logística. Revisa la campana de Comercial con la pestaña activa. El contador se consulta cada 20 segundos. Abre el pedido para ver el detalle.
3. Si faltan unidades, solicita al supervisor proponer la entrega parcial. El cliente debe aceptarla. Despacha el primer lote, completa el abastecimiento, registra la recepción del proveedor y despacha el saldo. Sincroniza Finanzas tras cada salida. Antes de la segunda guía, la facturación debe seguir bloqueada. Registra una conformidad por el total de ambas y emite una única factura.
4. En el perfil asesor consulta Finanzas desde la ficha de atención. Una factura vencida con saldo produce una alerta de mora. Si no hay facturas vinculadas, la consulta queda sin datos. La demo no dispone de límites de crédito bancarios. El supervisor sigue autorizando el crédito por operación.
