# Finanzas · SEGCAL · GE703 PC4

Finanzas recibe del Orquestador el pedido y el despacho ya cruzados. El operador revisa la conformidad registrada por Administración y registra una factura de prueba. SmartClic conserva la emisión oficial. La regla de conformidad previa y el cálculo del vencimiento en días calendario son supuestos de la demo.

La [guía compartida](../Integracion%20SIE/README.md) explica la lectura de constancias con OpenAI y la conciliación de extractos con cuentas por cobrar y pagar. El ensayo de facturación manual sigue disponible sin clave.

## Ensayo local

Desde `Agente de Finanzas`:

```powershell
python -m pip install -r requirements.txt
python -m pip install -e "..\Integracion SIE"
python app.py --demo
```

Abrir [Finanzas](http://127.0.0.1:5001). El modo de ensayo carga dos órdenes sintéticas a través de las mismas funciones que procesan el flujo integrado. Persiste los cambios en `finanzas-demo.sqlite`. Para repetir desde cero, iniciar con un archivo SQLite nuevo mediante `--db`.

| Paso | Ensayo | Resultado esperado |
|---|---|---|
| Caso normal | Abrir `2026-002398`. Registrar conformidad `CONF-DEMO-01`, fecha 10/12/2026, confirmante ficticio y 10 pares aceptados. | Estado **Listo para facturar**. |
| Cierre normal | Registrar la factura de S/ 250.00 (folio automático `FP01-000001`), emisión 10/12/2026 y vencimiento 25/12/2026. | Factura de prueba y **S/ 250.00 por cobrar**. |
| Excepción | Abrir `2026-002399`. Dejar la conformidad pendiente e intentar registrar `FV-DEMO-02` con los mismos importes y fechas. | **Pendiente de revisión**, S/ 250.00 por facturar y bitácora del bloqueo. |

Los importes del ensayo omiten impuestos. La conformidad se captura como referencia, fecha, confirmante y cantidades a partir de la evidencia que revisa el operador. El identificador del operador se declara en el formulario del entorno local.

Desde un expediente facturado, **Descargar factura PDF** genera una copia de prueba. **Abrir chat en WhatsApp** prepara el mensaje para el número indicado. En la demo, sustituye el número ficticio por tu número de prueba y adjunta el PDF descargado en el chat.

## Ensayo integrado con el Orquestador

La [demo integrada de PC4](../PC4/Demo/README.md) inicia Comercial, Logística, Finanzas y el Orquestador con Docker Compose. Usa una sola acción de arranque y bases dedicadas.

Para conectar una instancia local existente, configura `SIE_PC4_ORQUESTADOR_URL` y el mismo `SIE_ORQUESTADOR_TOKEN` que usa el [Orquestador](../Orquestador%20SIE/README.md). Luego ejecuta `python app.py`. **Sincronizar despachos** conserva el evento una sola vez antes de pedir al Orquestador que confirme su recepción a Logística. Si un acuse falla, se reintenta al volver a sincronizar.

## Verificación

Desde esta carpeta, ejecutar `python -B -m unittest -v`. Las pruebas envían los formularios de la interfaz y cubren el caso normal, el bloqueo sin conformidad, las discrepancias, la fuente inaccesible, el reenvío de eventos y la validación del importe y del vencimiento.
