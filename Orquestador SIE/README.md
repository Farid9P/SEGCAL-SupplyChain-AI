# Orquestador SIE · PC4

Coordina la verificación previa a facturación. Consulta la orden aceptada a Comercial, consulta la guía y los despachos a Logística y cruza OC, pedido, versión de la cotización, variantes, unidades y cantidades. Entrega a Finanzas un expediente `VERIFICADO` o un `PENDIENTE_DE_REVISION` con el motivo y el responsable. Administración registra la conformidad y la factura de prueba en Finanzas.

La [demo integrada](../PC4/Demo/README.md) inicia el servicio automáticamente. Para ejecutarlo aparte, instala Integracion SIE y Flask en el entorno Python, configura `SIE_ORQUESTADOR_TOKEN` para la conexión desde Finanzas y `SIE_FINANZAS_TOKEN` para la consulta a Comercial. Ejecuta `python app.py` desde esta carpeta. La URL local es `http://127.0.0.1:5011`. Configura `SIE_COMERCIAL_URL` y `SIE_LOGISTICA_URL` si los agentes se ejecutan en otros puertos.

Los tres endpoints de PC4 requieren el token del Orquestador como Bearer:

| Operación | Ruta |
|---|---|
| Consultar despachos pendientes de Administración | `GET /api/pc4/despachos` |
| Confirmar recepción de un despacho | `POST /api/pc4/despachos/{id_evento}/confirmar` |
| Verificar el expediente en las fuentes | `GET /api/pc4/expedientes/{id_orden}` |

La verificación aplica reglas deterministas y se repite al preparar la factura. Finanzas conserva su resultado en la bitácora.
