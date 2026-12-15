# Conexión directa Comercial–Logística

Esta integración usa HTTP directamente contra las rutas ya existentes del agente de Logística. No depende del Orquestador.

## Configuración Comercial

En `.env`:

```dotenv
SIE_LOGISTICA_URL=http://logistica:8000
SIE_LOGISTICA_TIMEOUT=2
SIE_LOGISTICA_MAPA_PATH=data/mapa_productos_logistica.csv
SIE_LOGISTICA_API_KEY=
SIE_LOGISTICA_CACHE_SEGUNDOS=120
```

La clave, si se configura, se envía como `Authorization: Bearer <clave>`. **La versión actual de Logística no valida este encabezado**; una clave puesta solo en Comercial no protege el servidor. La autenticación requiere que el receptor o un proxy valide el mismo secreto.

## Catálogo y disponibilidad

- Los 166 pares `código + descripción` del catálogo de empresa de Comercial coinciden con el catálogo de prueba de Logística. El modo `MODO_DATOS=logistica_demo` carga esas 166 variantes con precios sintéticos comerciales y stock local de respaldo también sintético.
- `data/mapa_productos_logistica.csv` relaciona SKU interno Comercial, ID de Logística y descripción exacta. La descripción distingue variantes cuando el ID se repite.
- Al abrir el catálogo interno del asesor o el panel de stock del supervisor, Comercial consulta disponibilidad para los productos mapeados, limita la concurrencia a ocho solicitudes y conserva la respuesta en memoria por el tiempo configurado. Hay botón de actualización manual. La caché no persiste entre reinicios.
- Primero consulta `GET /api/estado` para evitar lanzar las consultas del catálogo si Logística está desconectada. Luego usa `GET /consulta_disponibilidad?articulo=<id+y+descripción>&cantidad=1` y valida que el artículo devuelto coincida con el esperado.
- El resultado se presenta solo en vistas internas. El cliente no ve cantidades. Si el servicio falla, Comercial muestra “No disponible”; el stock local sintético no se presenta como dato de Logística.
- Durante cotización/confirmación, Logística es la fuente de disponibilidad cuando responde. Comercial resta las unidades separadas por pedidos aceptados que todavía no se sincronizaron; si Logística falla, el motor conserva el fallback SQLite.

## Pedidos y señales

- La bandeja de salida de Comercial envía los pedidos aceptados como `pedido_modificado` por `POST /eventos`. El adaptador incluye `alta_comercial` con los datos del cliente y la entrega, además de `trazabilidad` con la OC, el folio PED, el número y la versión de la cotización. Logística PC4 usa estos campos para dar de alta el pedido o vincular uno existente y rechaza los vínculos incompatibles.
- `GET /eventos/salida?destino=ventas&solo_pendientes=true` permite leer `pedido_despachado` y `entrega_en_riesgo`. Comercial asocia el evento al pedido y confirma su recepción con `POST /eventos/salida/{id_evento}/confirmar`.
- El estado se consulta bajo demanda. No hay señales actuales para una línea de tiempo completa ni señal de reposición desde Comercial.
- Los precios permanecen en Comercial y no se usan como stock de Logística.

### Una OC con entregas parciales

Comercial envía el pedido confirmado con todas sus líneas y la referencia de la OC del cliente. En Logística se confirma una guía por cada salida del pedido. Cada evento `pedido_despachado` incluye el número de guía, la fecha de traslado, el indicador `completo` y el saldo pendiente tras la salida. En Comercial, el detalle del pedido muestra **Guías de remisión**. La primera guía con saldo deja el estado **Despacho parcial**. La guía que agota el saldo deja el estado **Despachado** y se conserva el historial.

El Orquestador de la demo verifica expedientes de una sola guía. Aunque Comercial muestre las dos guías y el saldo final quede en cero, el expediente de varias guías aún no pasa la verificación para Finanzas.

### Integración de PC4

La instancia local inicia Logística con el flujo de preparación, guía y confirmación de salida. Recibe el alta de Comercial mediante `pedido_modificado`, identifica la OC vinculada y conserva `pedido_comercial` y la versión de cotización. Puedes consultar el despacho por folio `PED-####`. Comercial consulta stock por variante y reutiliza su caché hasta que se actualice o expire.

## Fechas y verificación del expediente

- El Orquestador PC4 lee el pedido aceptado desde `GET /api/finanzas/pedidos/{id_orden}` con Bearer y compara su trazabilidad y las líneas con la guía de Logística. Se configura por separado del adaptador provisional de inventario `SIE_ORQUESTADOR_URL`.
- El Supervisor autoriza el crédito en Comercial. Una vez aceptado el pedido, el expediente que consulta el Orquestador incluye el medio de pago, los días pactados, los importes y la trazabilidad. Para crédito también expone la referencia y fecha de aprobación comercial si puede rastrearlas. Finanzas PC4 ya usa el medio de pago y plazo para evaluar el vencimiento de la factura. Esta versión de Finanzas no recibe solicitudes de aprobación ni consulta una línea de crédito del cliente.
- Con la confirmación PC4 activa, cuando un Asesor o Supervisor valida una OC coincidente, el Cliente confirma quién recibe, la dirección, la fecha y la ventana antes de que se cree el pedido.
- Comercial conserva el plazo inicial, registra las reprogramaciones y acepta la fecha real cuando una fuente compatible la publique. El porcentaje solo incluye entregas con fecha real y plazo inicial. Logística PC4 publica despachos, riesgos y reprogramaciones manuales. La fecha de traslado de una guía no se utiliza como fecha real de entrega.

## Preparar la prueba local

1. Arranca los servicios desde `PC4/Demo` según el README. Compose configura la base y la dirección interna de Logística para Comercial.
2. Abre [Logística](http://127.0.0.1:18000) y [Comercial](http://127.0.0.1:15000). El mapa incluido vincula los SKU con el catálogo usado por la demo.
3. Desde el catálogo interno, consulta disponibilidad. La primera carga consultará los productos mapeados. Las siguientes reutilizan la caché hasta que se actualice o expire.
4. Valida la OC y confirma la entrega desde el perfil del cliente. Busca el folio PED en Logística. Puedes confirmar una primera guía parcial y otra por el saldo. Abre el mismo pedido en Comercial después de cada salida.

Las pruebas automatizadas de esta actualización usan respuestas HTTP simuladas. Verifica las guías y el crédito con las dos aplicaciones levantadas antes de la demo.
