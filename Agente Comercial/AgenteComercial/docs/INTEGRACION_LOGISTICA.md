# Conexión directa Comercial–Logística

Esta integración usa HTTP directamente contra las rutas ya existentes del agente de Logística. No depende del Orquestador.

## Configuración Comercial

En `.env`:

```dotenv
SIE_LOGISTICA_URL=http://127.0.0.1:8000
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

- Tras una respuesta de Comercial, la bandeja de salida intenta enviar pedidos aceptados como `pedido_modificado` por `POST /eventos`. Logística procesa ese evento **solo si el `id_orden` ya existe** en su base; por eso este envío no crea una OC nueva.
- `GET /eventos/salida?destino=ventas&solo_pendientes=true` permite leer `pedido_despachado` y `entrega_en_riesgo`. Comercial asocia el evento al pedido y confirma su recepción con `POST /eventos/salida/{id_evento}/confirmar`.
- El estado se consulta bajo demanda. No hay señales actuales para una línea de tiempo completa ni señal de reposición desde Comercial.
- Los precios permanecen en Comercial y no se usan como stock de Logística.

## Preparar la prueba local

1. Inicia Logística según su `LEEME.md`, en el puerto `8000`, y carga sus datos de prueba.
2. En Comercial usa `MODO_DATOS=logistica_demo`, `DB_PATH=data/agente_logistica_demo.db` y `SIE_LOGISTICA_URL=http://127.0.0.1:8000`.
3. Conserva el mapa incluido o actualízalo si cambian los catálogos.
4. Inicia Comercial y entra como asesor a `/copiloto/catalogo`; la primera carga consulta el catálogo y las siguientes reutilizan caché. Usa “Actualizar disponibilidad” para forzar una consulta.
5. Para revisar pedidos, carga una OC en Logística con un ID que Comercial pueda relacionar. La API actual no permite demostrar la creación automática de una OC nueva desde Comercial.

La prueba automatizada usa respuestas HTTP simuladas. La conexión real, la respuesta de la API key y el comportamiento con ambas aplicaciones ejecutándose aún deben validarse en vivo.
