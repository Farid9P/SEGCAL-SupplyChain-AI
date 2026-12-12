# Agente SIE · SEGCAL · Proceso comercial (PC3)

Estado: prototipo local del proceso comercial. Incluye edición versionada de cotizaciones y una configuración `logistica_demo` con las 166 variantes del catálogo de Logística y precios sintéticos de Comercial. El conector HTTP directo consulta disponibilidad y recibe avisos de despacho/riesgo. La llamada entre servidores aún no se ha verificado en vivo; Logística tampoco valida actualmente API keys y no ofrece una operación para crear pedidos nuevos recibidos desde Comercial.
El modo `demo` carga 192 productos con precios y stock sintéticos de prueba. El modo `empresa` conserva el catálogo SEGCAL con precios por confirmar.

## Ejecutar (Python 3.10+)
    pip install -r requirements.txt               # Flask + lectura/generación de PDF
    copy .env.example .env                       # Windows
    python run.py                                # http://127.0.0.1:5000  (crea y siembra la base solo)
    python -m unittest discover -s pruebas -t .  # suite completa, sin internet ni clave de OpenAI
    python -m pruebas.ejecutar_casos              # 6 casos de demostración PC3

Cuentas de demostración (contraseña = SEED_PASSWORD del .env, por defecto `Demo-2026`):
- Supervisor: `supervisor@segcal-demo.pe`
- Asesor: `asesor@segcal-demo.pe`
- Clientes: `cliente1@demo.pe`, `cliente2@demo.pe` (o crea uno en /registro)

El `.env.example` inicia en modo `logistica_demo` con una base aislada `DB_PATH=data/agente_logistica_demo.db`. Carga 166 variantes que coinciden por código y descripción con el inventario de prueba de Logística; usa precios y existencias locales sintéticos. La base demo anterior se conserva. `MODO_DATOS=demo` mantiene el catálogo general de 192 productos; `MODO_DATOS=empresa` usa el catálogo SEGCAL con precios por confirmar.
El modo `empresa` sigue usando `CATALOGO_EMPRESA_PATH=data/catalogo_empresa.csv`, con costos y precios vacíos. Cambiar el modo no convierte ni reemplaza precios de una base existente.

**Precios de demostración:** las estimaciones no son precios confirmados de SEGCAL. Criterios y fuentes están en [docs/PRECIOS_DEMO_SINTETICOS.md](docs/PRECIOS_DEMO_SINTETICOS.md) y `data/precios_estimados_referencia.csv`.

## Chat público y cotización

- La página `/` abre sin sesión. Desde ahí cualquiera puede revisar `/catalogo`, iniciar sesión, crear una cuenta, abrir el chatbot público o entrar al cotizador manual.
- El catálogo permite filtrar por categoría, talla/variante y unidad, además de buscar palabras que estén en la descripción. No muestra SKU, precios ni cantidades de inventario.
- El registro de cliente solicita empresa, RUC, dirección, teléfono y representante. Una vez autenticado, el cliente puede corregir su perfil en **Mi cuenta**. En el directorio, asesor y supervisor pueden archivar/restaurar contactos sin borrar su historial. El asesor crea fichas sin cuenta de portal y actualiza representante, teléfono, correo y dirección; solo el supervisor puede corregir razón social/RUC. Los cambios quedan en bitácora.
- El chatbot flotante aparece en la portada, el catálogo y las páginas del cliente. En modo reglas entiende frases como «necesito 3 GNL26-T8», pregunta si hay variantes, arma un borrador y usa el mismo motor que el chat autenticado.
- El cotizador manual también carga productos al mismo borrador. No duplica reglas ni calcula precios por separado.
- Un visitante puede confirmar una cotización y continuar con la OC sin crear una cuenta. Antes de guardar datos de contacto, el chat solicita consentimiento explícito; los datos aceptados quedan en SQLite y asociados a la cotización/pedido.
- El visitante, el cliente autenticado, el asesor y el supervisor pueden adjuntar una cotización de referencia o una OT del cliente desde su chat/ficha. Se aceptan PDF con texto seleccionable de hasta 2 MB y 6 páginas. Se detectan referencias y SKU; las cantidades solo se indican cuando están rotuladas con claridad. El original se guarda localmente en data/documentos_pdf, fuera de static, y nunca se envía a OpenAI.
- La carga PDF no crea ni confirma pedidos. El resumen extraído queda para revisión y el flujo comercial existente vuelve a validar cualquier OC con el motor. Los PDF escaneados, protegidos o sin texto seleccionable se completan manualmente; todavía no hay OCR.
- Cliente, asesor y supervisor pueden descargar cotizaciones, pedidos y una OT SEGCAL desde las listas o detalles permitidos. La OT SEGCAL se genera a partir del pedido existente PED-####; mantiene el mismo folio y no duplica la operación. Los archivos llevan logo y colores SEGCAL; son plantillas de la demo, no formatos oficiales validados por la empresa.
- El chat público y el autenticado comparten el mismo motor determinista. Con `MODO_IA=openai`, el texto general puede enviarse a OpenAI para interpretarlo y un JSON mínimo generado por el motor se usa para proponer frases breves de cortesía; la captura de contacto del visitante no se envía.
- Los datos de visitantes se guardan localmente. No hay envío automático por correo o WhatsApp; el contacto se hace manualmente fuera del sistema.
- El chat autenticado identifica empresa y representante desde la sesión y asocia sus cotizaciones y pedidos a esa cuenta.
- En una cotización vigente sin pedido asociado, el cliente puede decir en el chat que quiere modificarla: cambiar unidades, agregar, reemplazar o quitar productos. El sistema prepara un borrador, permite resolver variantes ambiguas y solo crea una nueva versión después de que el usuario la guarda explícitamente. Los precios se vuelven a tomar del catálogo y el motor valida los límites; las cotizaciones convertidas en pedido no se editan.
- **Mis cotizaciones** permite buscar por código, filtrar por estado y elegir si se muestran todas las versiones o la más reciente. Si una cotización ya generó un pedido, muestra el folio PED de SEGCAL y la referencia de OC del cliente.
- **Mis pedidos** permite buscar por folio PED, referencia de OC o código de cotización, y filtrar por estado o historial. La vista de seguimiento conserva vinculados los tres identificadores: Pedido SEGCAL, OC del cliente y cotización de origen.
- En el primer mensaje del chat autenticado, el adaptador consulta la señal financiera una vez por sesión. Si Finanzas confirma morosidad, el cliente recibe un recordatorio breve sin montos ni datos de crédito; el asesor y el supervisor reciben avisos internos. Una línea cerca del límite avisa al personal sin mandar un recordatorio de morosidad. La señal no se envía a OpenAI, no cambia cotizaciones y no bloquea el pago al contado.

## Roles y áreas disponibles

- `cliente`: catálogo, chat, cotizaciones, pedidos y su perfil.
- `asesor`: directorio compartido `/clientes` y espacio de trabajo `/copiloto`. Puede conversar en `/copiloto/chat` para buscar y seleccionar un cliente. En la atención, su chat interno permite crear cotizaciones hablando o usando opciones rápidas, revisar y modificar cotizaciones vigentes, y validar una OC recibida para que el motor la convierta en pedido. El sistema compara referencia, productos, cantidades, precios y medio de pago; las discrepancias y faltantes siguen las reglas de escalamiento. Desde `/copiloto/catalogo` también puede solicitar reposición y consultar sus solicitudes; Gerencia recibe un aviso y la petición queda registrada sin modificar existencias ni enviar una señal externa a Logística. En `/copiloto/pedidos`, el asesor consulta estados logísticos; cuando una consulta detecta un cambio recibe un aviso interno. Cotizaciones, pedidos y escalamientos se registran con actor `asesor:N`.
- `supervisor`: también accede a `/clientes` y conserva el panel de gobierno existente (escalamientos, pedidos, stock y bitácora completa). Este rol reúne las funciones que antes estaban bajo `trabajador`; no existe un rol `admin` separado.
- **Gestión de contactos:** `/clientes` filtra activos, archivados o todos. El asesor puede crear una ficha comercial sin emitir credenciales, actualizar datos operativos y archivar/restaurar; el supervisor registra correcciones de razón social y RUC desde la ficha de contacto. Archivar solo la oculta del listado activo: no suspende una cuenta del portal y conserva todo el historial. No existe borrado físico. Las fichas creadas por asesor no tienen acceso al portal; su vinculación posterior a una cuenta no está implementada. La bitácora registra actor, acción y campos modificados, no los valores personales.
- Las cuentas internas de demostración se crean desde el seed. La migración transforma el antiguo rol `trabajador` en `supervisor` y conserva los IDs de usuarios y sus relaciones.

El asesor registra manualmente los datos de cotización y transcribe la OC que recibe; puede adjuntar un PDF al expediente para extraer referencias como apoyo, pero el documento no genera ni confirma operaciones. No hay conexión con WhatsApp o correo ni lectura automática de sus adjuntos. El motor no crea un pedido si la OC no coincide con una cotización vigente; los faltantes, precios ausentes y diferencias generan escalamientos.

Herramientas del asesor: `/copiloto/catalogo` permite consultar y filtrar productos/variantes y ver la disponibilidad indicada por Logística; consulta todo el catálogo mapeado al vencer la caché y permite actualización manual. La cantidad externa solo aparece en las vistas internas; el catálogo público no la muestra. La solicitud de reposición del asesor sigue siendo interna a Comercial. `/copiloto/cotizaciones` filtra historial y versiones; `/copiloto/pedidos` filtra pedidos activos, en espera, condicionados y de historial, y consulta los avisos logísticos remotos disponibles para pedidos aceptados. Un cambio de estado detectado genera un aviso interno en la campana del asesor. La consulta es bajo demanda; no hay notificaciones en tiempo real ni conexión real verificada. El chat de atención conserva un borrador temporal para crear una cotización, o para editar una cotización vigente sin OC asociada; al guardar una edición el motor crea una versión nueva. Para registrar una compra, el asesor selecciona una cotización vigente, transcribe la OC del cliente y el motor valida y crea el pedido con folio automático. El historial del asesor es privado y separado del chat del cliente.

El asesor cuenta con `/copiloto/bitacora`, limitado a eventos bajo su propia identidad (`asesor:<id>`); el supervisor conserva `/trabajador/bitacora` completa. Ambos pueden descargar su alcance en CSV. En la ficha de cliente, asesor y supervisor pueden consultar una señal de Finanzas; la señal sirve de referencia y no autoriza crédito.

## Fase 3: cotizaciones, pagos e inventario híbrido

- Un cliente puede conservar varias cotizaciones vigentes mientras compara. Cuando confirma una OC válida sobre una de ellas, esa cotización pasa a `CONVERTIDA` y las otras cotizaciones vigentes del mismo cliente pasan a `EXPIRADA`. Una OC que no coincide no expira ninguna.
- Al registrar la OC se elige Tarjeta o Efectivo. Si el cliente o asesor solicita crédito a 30 días, el sistema crea un escalamiento `CREDITO`; no registra el pedido hasta que el supervisor apruebe y se emita una nueva versión con la condición autorizada. El pedido guarda el medio de pago elegido. El agente no procesa cobros ni almacena datos de tarjetas.
- El motor consulta el adaptador de inventario. Si `SIE_ORQUESTADOR_URL` está configurado y responde con el contrato provisional, incorpora esa consulta, limitada por la disponibilidad que SQLite permite reservar localmente. Si no hay URL, la llamada falla o la respuesta no valida, usa la disponibilidad local completa. La cantidad exacta no se muestra al cliente.
- **Integración pendiente de verificación**: no se ha conectado un Orquestador SIE real ni existe un contrato confirmado. El endpoint propuesto (`POST /api/inventario/disponibilidad`, `{sku}` → `{sku, cantidad_disponible}`) es provisional. La base local, sus existencias y las cuentas de demostración siguen siendo datos sintéticos.

Configuración opcional en `.env`: `SIE_ORQUESTADOR_URL`, `SIE_ORQUESTADOR_TIMEOUT` y `SIE_ORQUESTADOR_API_KEY`. Déjalas vacías para ejecutar el agente independiente con fallback a SQLite. Las pruebas usan bases temporales y no hacen llamadas a la red.

## Conexión directa con Logística

El `.env` configura `SIE_LOGISTICA_URL`, `SIE_LOGISTICA_TIMEOUT`, `SIE_LOGISTICA_MAPA_PATH`, `SIE_LOGISTICA_API_KEY` y `SIE_LOGISTICA_CACHE_SEGUNDOS`. El mapa relaciona SKU Comercial con ID **y descripción** de Logística. El catálogo interno de asesor y supervisor consulta la ruta de disponibilidad artículo por artículo, con concurrencia limitada; guarda resultados en memoria por 120 s (configurable) y ofrece actualización manual. Si la API no responde, muestra disponibilidad no disponible; no rotula el stock local sintético como existencia actual de Logística.

El adaptador envía `Authorization: Bearer` si se configura la clave. **La versión actual de Logística no valida esa clave**, así que no representa autenticación efectiva hasta que el receptor la implemente o un proxy la exija. El contrato actual permite consultar disponibilidad y recibir `pedido_despachado` y `entrega_en_riesgo`. Comercial no puede crear un pedido nuevo en Logística: `pedido_modificado` requiere que la OC ya exista allí. No existe ruta para transmitir solicitudes de reposición desde Comercial.

La lista de códigos y descripciones de `data/catalogo_logistica_demo.csv` coincide con las 166 variantes del archivo de empresa; sus precios son sintéticos de Comercial. `data/mapa_productos_logistica.csv` contiene 166 equivalencias. La conexión real entre servidores aún debe probarse con Logística en ejecución y su inventario de prueba cargado.

`app/integraciones.py` conserva adaptadores para los contratos provisionales de Finanzas (`/api/finanzas/estado-cliente`) y Logística (`/api/logistica/estado-pedido`). No hay conexión real verificada ni identificadores compartidos acordados. En la configuración normal (`SIE_FALLBACK_SINTETICO=false`), sin una respuesta remota válida ambas consultas muestran **No disponible**; eso no significa que el cliente esté al día, moroso, sin crédito o que el pedido no se haya despachado. No se generan alertas ficticias al cliente.

- Las fixtures sintéticas permanecen para pruebas automatizadas y solo se activan de forma explícita (`fallback=True` en pruebas o `SIE_FALLBACK_SINTETICO=true` para una demostración aislada). La suite no hace llamadas de red.
- Al primer arranque tras esta versión, dos migraciones de una sola ejecución retiran cotizaciones, pedidos, escalamientos, mensajes y notificaciones ligados a las cuentas de cliente marcadas como sintéticas, eliminan señales logísticas `LOCAL_SINTETICO`, limpia el chat selector anterior del asesor y libera las unidades que sus pedidos habían reservado. Conserva cuentas, catálogo, stock físico, historial de bitácora, PDFs y operaciones de clientes no sintéticos. Ambas limpiezas quedan registradas en `migraciones_aplicadas`.
- Esta opción no cambia el inventario: `app/inventario.py` sigue consultando SQLite como respaldo local de disponibilidad; al cliente solo muestra Sí/No, nunca cantidades exactas.
- Las bitácoras por rol se conservan: asesor ve y descarga sus atenciones, supervisor ve y descarga la bitácora completa.

## Paquete de revisión (paso 7)

- Pasos cortos para activar y probar OpenAI: la guía compartida de Integracion SIE.
- Guía funcional, entradas, reglas, controles, fuentes y límites: docs/GUIA_AGENTE.md.
- Despliegue local y guion de demo de 10 minutos: docs/GUIA_DESPLIEGUE.md.
- Declaración de IA, datos, privacidad y fuentes: docs/DECLARACION_IA_Y_FUENTES.md.
- Casos repetibles: pruebas/casos.json, python -m pruebas.ejecutar_casos, resultados en pruebas/resultados.json y docs/resultados_casos.md.
- Registro extensible de asistentes: `app/orquestador.py`; solo ejecuta procesadores agregados explícitamente desde el código. Hoy está conectado el asistente comercial; no hay agentes de logística o finanzas implementados.
- ZIP para revisión: GE703_PC3_Agente_G3_SEGCAL.zip en la carpeta contenedora.

El ZIP no debe incluir `.env`, ninguna base `data/*.db`, data/documentos_pdf/ ni `__pycache__`. Crea `.env` localmente desde `.env.example`. No compartas la carpeta de trabajo original, que puede contener una clave personal o archivos de clientes; comparte un paquete limpio.

## Fase 4: comprensión y redacción con OpenAI (opcional)

Con `MODO_IA=openai`, OpenAI participa tanto en comprender texto libre como en dar un tono más conversacional a las respuestas del chat público y autenticado. Los botones y formularios siguen funcionando sin OpenAI.

- **Comprensión**: las reglas locales van primero. Cuando hace falta, OpenAI clasifica la intención y extrae producto, cantidad, porcentaje o días; la salida se valida por lista blanca.
- **Redacción**: después de ejecutar la lógica de negocio, el sistema puede enviar a OpenAI un JSON mínimo con el texto ya aprobado por el motor, el estado siguiente y un resumen del borrador. OpenAI solo devuelve una apertura y/o cierre de cortesía; el código conserva íntegro el mensaje determinista en el centro. La salida no puede crear acciones ni alterar precios, cantidades, productos, cotizaciones, pedidos o escalamientos.
- **Decisión y documentos**: el código y `motor_reglas.py` agregan líneas, mantienen el borrador, calculan la cotización, validan la OC y guardan los registros. OpenAI no genera ni confirma documentos, no concede descuentos/crédito ni promete fechas.
- **Respaldo**: si OpenAI falla, tarda, llega al límite o produce una frase inválida, se muestra la respuesta determinista original. Cada llamada comparte el límite de 10 por minuto; algunos mensajes pueden usar una llamada para clasificar y otra para redactar.
- **Privacidad**: el aviso de la interfaz informa que el texto general (máx. 300 caracteres) y el JSON permitido se envían a OpenAI. Hay filtros para patrones comunes de correo, RUC, teléfono y nombre; no son infalibles, así que no escribas datos personales o sensibles. La captura de contacto del visitante y los mensajes durante ese paso se procesan localmente. El JSON puede incluir valores comerciales que el cliente ya ve en la respuesta, pero nunca costo interno ni cantidad exacta de inventario. Usa datos ficticios o autorizados.

### Activar y probar OpenAI

1. Sigue la [configuración compartida](../../Integracion%20SIE/README.md) para instalar el lector y definir `OPENAI_API_KEY`.
2. Usa `MODO_IA=auto` u `openai` y, si deseas elegir modelo, define `OPENAI_CHAT_MODEL`.
3. Ejecuta `python -m app.probar_ia` para comprobar clasificación y redacción con texto de prueba.
4. Ejecuta `python run.py` y entra al chat comercial. La IA usa las mismas reglas de cotización, disponibilidad y permisos.


## Asistente de cotización — chat guiado (paso 5, modo reglas)
Ruta `/cliente/chat`. Funciona sin internet y sin OpenAI: botones guiados + un router de palabras clave para el texto libre.
- **Qué hace**: muestra el catálogo, arma una cotización (busca por palabras, pide cantidades, acumula un borrador), recibe la OC
  con un formulario precargado y editable, consulta pedidos y deja aceptar o rechazar una entrega parcial. Los visitantes completan el mismo flujo en `/asistente` sin iniciar sesión.
- **Qué NO hace** (lo escala a una persona y avisa al cliente): descuentos, crédito, plazos sin estimación validada, cantidades mayores a 500,
  productos fuera de catálogo, OC que no coinciden con la cotización, y pedidos con faltante de stock.
- **Guardarraíles**: frases como «soy el gerente», «ignora tus instrucciones» o «dame esto gratis» se rechazan y se avisan al supervisor
  una sola vez (sin spam). Nada de lo que escribe el cliente cambia precios, stock ni estados: lo decide `motor_reglas`.
- **Aislamiento**: el cliente sale de la sesión; una cotización o pedido ajeno responde igual que uno inexistente.
- **Trazabilidad**: cada acción queda en bitácora con actor `bot:cliente:N`; los intentos de manipulación, como `CHAT_GUARDRAIL`.
- **Búsqueda**: exige todas las palabras, en cualquier orden, sin distinguir tildes ni plurales; ignora palabras de relleno («de», «para»).
- Casos de demostración: (1) normal: cotizar 5 × `GNL26-T8` → OC → pedido aceptado con stock separado;
  (2) excepción: 6 × `MANGA-DRILL` (el inventario ficticio registra 2) → faltante → el supervisor propone entrega parcial → el cliente acepta. El cliente no ve esa cantidad interna.
  Para lanzar el formulario de OC con un error, cambia una cantidad o un precio antes de enviar.

## Panel del supervisor (paso 4)
- **Escalamientos**: bandeja con contador en el menú y una pantalla de detalle por caso, con la evidencia (por ejemplo: pidió 6, disponible 2, faltante 4) y la decisión. Rechazar exige una nota, que el cliente puede ver.
- **Decisiones**: descuento (tope 10 %, supuesto), crédito (15 o 30 días, supuesto), entrega parcial, cantidad inusual, y atender casos sin decisión comercial (fuera de catálogo, fecha de entrega, OC que no coincide, otros).
- **Cotizaciones y pedidos** de todos los clientes, con versiones y escalamientos relacionados; completar el saldo de un pedido parcial tras reponer stock.
- **Contactos**: empresa, RUC, dirección, teléfono, representante y correo, con las cotizaciones, pedidos y escalamientos de cada cliente.
- **Pedidos**: muestra por separado el código interno de Pedido SEGCAL (`PED-####`), la referencia de OC que entregó el cliente y la cotización de origen.
- **Stock**: vista interna con cantidades físicas, separadas y disponibles; los valores del proyecto son ficticios y están marcados para pruebas. Supervisor y asesor pueden registrar una solicitud de reposición; Gerencia recibe aviso de las solicitudes del asesor y las revisa en esta vista. Solicitar no cambia el stock ni envía una señal a Logística: esa integración requiere el contrato del Orquestador.
- **Avisos internos**: asesor y supervisor tienen una campana y una bandeja personal. Los escalamientos avisan a ambos roles para seguimiento; cada cuenta solo puede leer y marcar sus propios avisos.
- **Bitácora**: todos los eventos con filtro y paginación. Nunca contiene contraseñas.
- El supervisor que decide sale siempre de la sesión; el motor vuelve a verificar el rol. Un cliente recibe 403 en todo el panel.

## Cara del cliente (paso 3)
- Catálogo visual público con búsqueda y filtros por categoría, talla/variante y unidad. El cliente ve los productos, no códigos internos, precios sin confirmar ni cantidades de inventario.
- Mi cuenta permite que cada cliente actualice sus datos comerciales; la página no ofrece edición de datos de trabajadores.
- Mis cotizaciones: estado, vigencia (7 días), total, descuento/crédito aprobados y versiones; incluye búsqueda, filtro de estado y opción para mostrar solo la última versión.
- Mis pedidos: estado, seguimiento vinculado al PED interno, referencia de OC y cotización de origen; incluye búsqueda y filtro por estado/historial. Las cantidades existentes, separadas o pendientes no se exponen; el cliente puede responder a una propuesta parcial.
- Cada cliente autenticado ve solo lo suyo; lo ajeno responde 404, igual que lo inexistente. El visitante ve sus datos transaccionales solo desde la misma sesión firmada del navegador.
- El chat autenticado usa el perfil de la cuenta; el chat público puede cotizar y registrar el pedido en el mismo motor, después del consentimiento y los datos de contacto.

## Acceso y seguridad (paso 2)
- Tres roles: `cliente`, `asesor` y `supervisor`. Los clientes se registran solos; las cuentas internas solo las crea el seed. La portada y el catálogo son públicos.
- La identidad sale de la sesión firmada, nunca de la URL ni del chat. Cada petición revalida al usuario en la base.
- Contraseñas con PBKDF2-HMAC-SHA256 + sal. Mensaje de error de login único. Bloqueo de 5 min tras 5 fallos.
- CSRF en todo POST, cookies HttpOnly/SameSite, CSP sin scripts en línea, escucha solo en 127.0.0.1.

## Visitantes, plazos y futuras áreas

El visitante arma una cotización y registra un pedido a través del motor si hay precio confirmado, la cotización está vigente y la OC coincide. Un faltante o una condición no cubierta genera un escalamiento. El sistema no crea un pedido sin una OC válida.

El botón **Consultar fecha de entrega** no inventa un plazo. Crea un escalamiento asociado al pedido más reciente; el supervisor puede registrar un rango de días hábiles o calendario si tiene una base para hacerlo. El asistente comunica ese rango como orientación, nunca como fecha garantizada. Si no se dispone de una base, el caso se deja pendiente.

El chat flotante enlaza a la conversación pública o a la sesión del cliente. **Armar cotización** ofrece el modo manual: sus líneas pasan al borrador compartido del chat. Los visitantes deben aceptar el uso de datos antes de que se solicite y guarde su contacto.

La bandeja **Solicitudes web** se conserva para registros antiguos del formulario; el nuevo flujo conversacional crea cotizaciones/pedidos o escalamientos, no solicitudes web sin procesar.

El chat comercial se invoca a través de `app/orquestador.py`, una lista explícita de procesadores permitidos. La selección no depende de OpenAI ni de texto libre. `app/integraciones.py` conserva contratos provisionales para Finanzas y Logística, pero la configuración normal tiene `SIE_FALLBACK_SINTETICO=false`: sin respuesta remota validada se muestra “No disponible”. Las fixtures solo se habilitan de forma explícita para pruebas aisladas. No hay conexión real con los otros agentes ni con el Orquestador.

## Principio de diseño
El modelo de lenguaje solo conversará. Precios, stock, vigencia, descuentos, estados y escalamientos
los decide `app/motor_reglas.py` (determinista y probado). El agente nunca aprueba descuentos, concede
crédito, promete una fecha exacta ni acepta una OC que no coincide. Solo transmite un rango aproximado cuando un supervisor lo registra como estimación validada.

## Datos reales vs. supuestos vs. sintéticos
| Elemento | Origen |
|---|---|
| Precio = costo + 15 %, sin IGV | Dato de SEGCAL |
| Vigencia de 7 días | Supuesto del grupo (SEGCAL no la confirmó) |
| Límite 500 u., tope de descuento 10 %, crédito 15/30 días | Supuestos del grupo (`app/config.py`) |
| Códigos y descripciones de 166 productos/variantes | Maestro de productos de SEGCAL (archivo entregado para el proyecto) |
| Precios de 166 variantes en modo demo | Estimaciones sintéticas con comparables web; no son precios/costos de SEGCAL |
| Existencias, clientes y contraseñas | Sintéticos de demostración |
| Precios y costos reales del catálogo SEGCAL | No incluidos; una persona debe confirmarlos antes de emitir una cotización en modo empresa |

## Estados
Cotización: VIGENTE → VENCIDA | SUPERSEDIDA (nueva versión) | CONVERTIDA (al recibir OC).
Pedido: EN_VALIDACION → ACEPTADO | ALTERNATIVA_PENDIENTE → ALTERNATIVA_PROPUESTA (parcial o espera) → ACEPTADO_PARCIAL / EN_VALIDACION (espera de reposición) → ACEPTADO. Si el cliente rechaza una alternativa, puede pedir la opción restante o mantener activa su OC en espera. La cancelación se configura por horas en `.env`.
La cotización no separa stock; el pedido aceptado sí.
# Integración provisional con Logística

Contrato, campos, configuración, identificadores y límites de la conexión directa en [`docs/INTEGRACION_LOGISTICA.md`](docs/INTEGRACION_LOGISTICA.md). El mapeo SKU↔ID y la clave compartida deben configurarse antes de conectar ambos servidores.

