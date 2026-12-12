# Documentos y conciliación · SEGCAL

## Configurar el lector

Desde la raíz del repositorio, instala el lector una vez en el mismo entorno Python que usan Comercial y Finanzas.

```powershell
python -m pip install -e ".\Integracion SIE"
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "Clave OpenAI" -AsSecureString)).Password
```

Configura la variable en cada terminal que vaya a llamar a OpenAI. El modelo predeterminado es `gpt-4.1-mini`; se puede cambiar con `OPENAI_DOCUMENT_MODEL` por un modelo compatible con visión y salidas estructuradas. La clave se toma del entorno. PDF e imágenes se envían a la API con `store: false`. Usa archivos sintéticos o autorizados. La aplicación limita los archivos a 4 MB y los PDF que envía a OpenAI a 12 páginas. Excel y CSV se procesan localmente.

En Logística con Docker, desde `AgenteLogistica-main`, configura la misma clave en la terminal y ejecuta `docker compose up --build`. Compose monta el lector compartido automáticamente. Si usas Logística sin Docker, instala Integracion SIE en su entorno Python.

La lectura de PDF e imágenes y los chats con IA usan OpenAI. Puedes elegir el modelo de chat con `OPENAI_CHAT_MODEL` (por defecto `gpt-4.1-mini`). Comercial activa OpenAI con `MODO_IA=auto` cuando tiene clave. Si eliges `MODO_IA=reglas`, conserva el chat guiado. Los botones de Logística, la conciliación y los cálculos del negocio se ejecutan localmente.

## Subir y revisar documentos

- **Finanzas**. Abre el expediente verificado por el Orquestador, selecciona la constancia PDF y pulsa **Leer y revisar PDF**. Compara el resultado con el archivo, corrige los campos y confirma la aceptación expresa. La bitácora conserva la huella del PDF, los datos revisados y el resultado del Orquestador.
- **Comercial**. En **Gestión comercial → Cotizaciones**, abre una cotización vigente y elige **Leer y revisar archivo**. Corrige el SKU, la cantidad y el precio. Puedes volver a consultar el stock y finalmente registrar la OC con el motor comercial. Los pedidos aceptados conservan sus enlaces al pedido y a la OT en PDF. **Preparar mensaje en WhatsApp** abre un chat con el teléfono del cliente y el texto listo para revisar. El operador envía el mensaje y puede adjuntar el PDF descargado.
- **Logística**. Usa **Subir documento**, selecciona OC o guía y corrige la tabla. Para una OC puedes consultar stock por variante antes de confirmar. Se conserva la descarga a Excel, el registro de guías y el notificador de WhatsApp de Logística.

El indicador **Campos completos** significa que la lectura devolvió los campos esperados para revisión. **Revisión necesaria** señala campos faltantes, dudosos o sin correspondencia. La disponibilidad consultada y la confirmación humana se comprueban aparte.

Para importar una OC en Excel o CSV, usa estos encabezados en la primera hoja o línea. Coloca una sola OC por archivo y repite la cabecera de negocio o déjala vacía después de la primera línea.

```csv
numero_oc,fecha_orden,fecha_entrega,cliente_ruc,nombre_cliente,sku,descripcion,cantidad,unidad,precio_unitario
2398,2026-12-10,2026-12-11,00000000000,CLIENTE DEMO,B86025321,GUANTE NITRILO 18 PUL (LARGO)VERDE T8,10,PAR,25
```

En Comercial, usa el SKU o código fuente de la cotización. En Logística, verifica que el código y la descripción correspondan a la misma variante de su catálogo.

## Conciliar desde Finanzas

En **Conciliación bancaria**, importa el extracto y los auxiliares de cuentas por cobrar y por pagar como XLSX o CSV UTF-8. Los saldos importados corresponden al inicio del intervalo que estás conciliando. Las facturas registradas en Finanzas ya aparecen en cuentas por cobrar.

**Extracto**. Usa importe positivo para abonos, negativo para cargos. `cuenta` puede ser un alias. `tercero` es opcional y ayuda a distinguir referencias repetidas.

```csv
cuenta,id_movimiento,fecha,moneda,importe,referencia,tercero
CTA-DEMO,M-01,2026-12-11,PEN,100,FV-DEMO-01,
CTA-DEMO,M-02,2026-12-12,PEN,-200,FP-DEMO-01,PROVEEDOR DEMO
```

**Auxiliares CxC y CxP**. Selecciona el tipo de auxiliar al subir el archivo. En ambos, el saldo pendiente se expresa como importe positivo.

```csv
referencia,tercero,fecha,moneda,saldo_pendiente
FP-DEMO-01,PROVEEDOR DEMO,2026-12-10,PEN,200
```

1. Abre **Revisar** en un movimiento. El agente propone un documento cuando la referencia coincide de forma única y el signo, la moneda, la fecha y el saldo son compatibles.
2. Confirma la aplicación como operador. Las aplicaciones parciales reducen el saldo pendiente. Para una referencia faltante, ambigua o distinta, selecciona un candidato y registra el motivo con su evidencia.
3. Introduce los saldos inicial y final del extracto y el periodo en **Comprobar el cierre**. Finanzas compara el saldo informado con el saldo inicial más los movimientos importados.

Cada movimiento se aplica a un solo documento. Los pagos agrupados, comisiones sin auxiliar y movimientos aún sin respaldo quedan pendientes de revisión. La versión trabaja con archivos exportados y registros locales de prueba, sin conexión a un banco ni ejecución de transferencias.
