# Agente de Mantenimiento SEGCAL

Aplicación interna para gestionar vehículos de reparto y estanterías. Funciona en el equipo local con Flask y SQLite. El asistente usa las mismas operaciones que los formularios y puede interpretar texto y adaptar el tono en español con Gemini u OpenAI.

## Ejecutarlo en PowerShell

Desde la carpeta del agente, con Python 3.10 o posterior:

```powershell
python -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
python run.py
```

Abre [Mantenimiento SEGCAL](http://127.0.0.1:5002). El acceso es directo, sin inicio de sesión. Usa el **?** del encabezado para consultar la guía desde cualquier pantalla. Cada operación registra a la persona responsable que se indica en el chat o formulario. La aplicación escucha en `127.0.0.1`.

| Opción del `.env` | Uso |
|---|---|
| `MANTENIMIENTO_ESTANTERIAS_HABILITADAS=true` | Muestra estanterías, niveles y sus operaciones. Con `false` el portal se centra en vehículos. |
| `MANTENIMIENTO_DATOS_DEMO=true` | Carga en una base vacía un vehículo, una estantería y planes ficticios. Para comenzar sin ejemplos, usa `false` antes del primer arranque. |
| `MANTENIMIENTO_PUERTO=5002` | Puerto local del portal. |
| `MANTENIMIENTO_DB=data/mantenimiento.sqlite3` | Ubicación de la base, incluido el historial y los adjuntos. Para repetir la demo, configura una nueva ruta de base. |
| `MANTENIMIENTO_LOGISTICA_TOKEN` | Token compartido para habilitar las consultas internas de Logística. |
| `MODO_IA=reglas` | Selecciona `reglas`, `gemini` u `openai`. |
| `GEMINI_API_KEY` y `GEMINI_MODEL` | Clave y modelo de Gemini cuando se elige `gemini`. |
| `OPENAI_API_KEY` y `OPENAI_CHAT_MODEL` | Clave y modelo de OpenAI cuando se elige `openai`. |
| `IA_TIMEOUT=6` | Segundos máximos de espera por llamada, entre 2 y 10. |

Reinicia el proceso después de modificar el archivo. La opción de estanterías controla la visibilidad de sus registros y el acceso a sus operaciones. La base conserva su historial para cuando se habiliten de nuevo.

## Probar el chat con IA

1. En el `.env`, pon `MODO_IA=gemini` y tu clave en `GEMINI_API_KEY`, o pon `MODO_IA=openai` y completa `OPENAI_API_KEY`.
2. Reinicia con `python run.py` y abre [Asistente](http://127.0.0.1:5002/asistente). El nombre del proveedor aparece en el encabezado del chat.
3. Con los datos de demo, escribe «La TR-01 no prende». Completa el borrador y confirma. También puedes escribir «TR-01 vuelve el viernes» para elegir entre cambiar el retorno estimado y registrar el retorno real. Este segundo caso requiere una orden.

El proveedor recibe vocabulario operativo filtrado y el tipo de referencia, sin los códigos de los registros. Para redactar, recibe el tipo de resultado validado y la acción, con expresiones permitidas. El contenido de los documentos, los datos de los formularios y los campos del borrador se procesan localmente. El sistema conserva los datos de la respuesta y valida los cambios tras la confirmación del trabajador. Los botones y el modo reglas funcionan sin API. Si falta una clave o la consulta falla o agota el cupo, el chat vuelve a las reglas.

Los adaptadores usan salidas JSON estructuradas. [Gemini](https://ai.google.dev/gemini-api/docs/structured-output) · [OpenAI](https://developers.openai.com/api/docs/guides/structured-outputs)

## Probar el recorrido completo

### Vehículo de reparto

1. Abre `TR-01` en **Activos**. En **Asistente**, escribe «¿Está disponible TR-01?».
2. Escribe «Reporta una avería en TR-01». Describe la falla, indica que afecta la disponibilidad e ingresa el responsable. Revisa el borrador y confirma. La avería aparece en **Averías y órdenes** y el vehículo queda fuera de servicio.
3. Abre la avería y pulsa **Programar orden correctiva**. Indica un trabajo, fecha programada, retorno estimado y responsable. Si la fecha estimada aún está pendiente, deja ese campo vacío. Puedes ajustarla desde **Cambiar fechas**.
4. En la orden pulsa **Iniciar trabajo**. Después de la revisión ficticia, pulsa **Cerrar y confirmar liberación**. Registra el trabajo, el resultado y la fecha real. El activo vuelve a estar operativo si quedó libre de otras restricciones.
5. Descarga el PDF de la orden y revisa el **Historial**. También puedes iniciar y cerrar desde el chat, por ejemplo «Inicia OM-0001» y «Cierra OM-0001». Usa los folios que genere tu prueba.

### Estantería y capacidad

Con la opción de estanterías activa, reporta una avería en `EST-01` con alcance `N1` y que afecte la disponibilidad. La ficha ficticia pasa de **12 a 8 posiciones habilitadas**. Programa la intervención y confirma la liberación del nivel al cerrar la orden. El historial muestra ambas transiciones. Las posiciones representan capacidad del ejemplo.

### Alta, plan, documentos y baja

- Da de alta otro activo desde **Activos** o escribe en el chat «Da de alta un vehículo». El código identifica la ficha en todo el portal.
- Crea un plan indicando tarea, frecuencia, próxima revisión y responsable. Programa una orden preventiva. Al cerrarla, el calendario calcula la próxima fecha a partir del retorno real y la frecuencia del plan.
- Adjunta un PDF, JPG o PNG de hasta 5 MB en la ficha, plan, avería u orden correspondiente. Desde el chat, escribe por ejemplo «Adjunta un archivo a AV-0001». Los adjuntos se guardan como evidencia y se recuperan desde el mismo registro.
- Descarga en PDF la ficha, el plan, la avería y la orden con su cierre. El inventario, el calendario y el historial se exportan en CSV. También puedes pedirlos al chat, por ejemplo «Descargar orden OM-0001», «Descargar calendario» o «Descargar historial TR-01».
- Da de baja un activo desde su ficha o con «Da de baja el TR-01». Confirma el motivo y el responsable. Puedes consultar sus documentos desde **Activos → Incluir bajas**.

## Comprobación

```powershell
python -B -m unittest discover -s pruebas
```

## API para Logística

En la ficha de cada vehículo, completa **Placa para Logística**. La API usa esa placa y conserva el código interno del activo. Por ejemplo, `ABC-123` y `abc 123` identifican al mismo vehículo. Las fichas antiguas conservan su identificación previa. Confirma sus placas desde **Editar ficha** para incorporarlas a la consulta. En una base nueva de demostración, `TR-01` tiene la placa ficticia `PC4DEMO`.

Configura `MANTENIMIENTO_LOGISTICA_TOKEN` con un secreto compartido y reinicia el agente. Envía `Authorization: Bearer <token>` en cada consulta. El servidor local escucha en `127.0.0.1`. Para conectar otro servicio, usa un acceso interno que dirija estas rutas al servidor local.

| Solicitud | Respuesta JSON |
|---|---|
| `GET /api/logistica/vehiculos` | `vehiculos`, con las fichas que tienen placa, incluidas las dadas de baja. |
| `GET /api/logistica/vehiculos/PC4-DEMO` | `codigo`, `placa`, `nombre`, `modalidad`, `estado`, `disponible` y `retorno_estimado`. Un retorno estimado puede ser `null`. La disponibilidad se calcula al consultar. |
| `GET /api/logistica/avisos?despues_de=0&limite=100` | `avisos`, `siguiente_cursor` y `hay_mas`. `limite` admite valores de 1 a 200. |

La API responde con 401 para un token incorrecto, 404 para una placa sin ficha, 400 para parámetros inválidos y 503 cuando la integración está deshabilitada.

Cada aviso incluye `id`, `tipo`, `codigo`, `placa`, `placa_anterior`, `estado`, `disponible`, `referencia` y `fecha` con zona horaria. Los tipos son `vehiculo_no_disponible`, `vehiculo_operativo` y `vehiculo_placa_actualizada`. La disponibilidad se recupera cuando el activo vuelve a estar operativo tras el último bloqueo. El aviso de placa permite revisar una asignación que todavía use la placa anterior.

Logística lee los avisos por orden de ID, deduplica por `id` y guarda `siguiente_cursor` solo después de procesar el lote. Si pierde la respuesta, repite la consulta con el cursor anterior. Los avisos permanecen en SQLite al reiniciar Mantenimiento. Si se usa una base nueva, inicia la consulta con cursor cero y vuelve a cargar los vehículos. Consulta la disponibilidad por placa al confirmar una salida. La asignación, el reemplazo y una eventual reprogramación corresponden a Logística.

### Probar el enlace con Logística simulada

```powershell
python -B -m unittest discover -s pruebas -p test_logistica.py -v
```

La prueba usa un consumidor simulado y una base temporal. Comprueba la consulta por placa, el aviso de avería, la paginación, la persistencia al reiniciar, la deduplicación y la liberación tras cerrar la última orden que bloqueaba el vehículo. El despliegue junto con el servicio de Logística queda pendiente de una prueba conjunta.
