"""Backend FastAPI: sirve el chat HTML y la API. Se corre con un solo comando."""
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import abastecimiento, alertas, chat_openai, config, datos, despacho, documentos, eventos, excel, herramientas, programador, reglas
from .basedatos import anotar, conexion, iniciar

logging.basicConfig(level=logging.INFO)
FRONT = Path(__file__).resolve().parent.parent / "frontend"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@asynccontextmanager
async def vida(app):
    iniciar()
    programador.iniciar()
    yield
    programador.detener()


app = FastAPI(title="Agente SIE – Logística (SEGCAL)", lifespan=vida)
app.mount("/static", StaticFiles(directory=FRONT), name="static")


@app.get("/")
def inicio():
    return FileResponse(FRONT / "index.html")


@app.get("/api/estado")
def estado():
    with conexion() as conn:
        inv = conn.execute("SELECT MIN(fecha_carga) AS f, COUNT(*) AS n FROM inventario").fetchone()
        n_ped = conn.execute("SELECT COUNT(*) AS n FROM pedidos").fetchone()["n"]
    return herramientas.limpiar({
        "hoy": config.hoy(), "fecha_real": config.ahora().date().isoformat(),
        "fecha_simulada": bool(config.FECHA_SIMULADA), "whatsapp": config.WHATSAPP_MODO,
        "openai": bool(config.OPENAI_API_KEY), "inventario_cargado": inv["f"], "productos": inv["n"], "pedidos": n_ped,
    })


# -------------------------------------------------------------------- chat
@app.post("/api/chat")
def chat(cuerpo: dict = Body(...)):
    mensaje, historial = cuerpo.get("mensaje"), cuerpo.get("historial", [])
    if not isinstance(mensaje, str) or not mensaje.strip() or len(mensaje) > 2000 or not isinstance(historial, list):
        raise HTTPException(400, "Escribe un mensaje de hasta 2000 caracteres.")
    try:
        respuesta = chat_openai.chat(mensaje.strip(), historial)
        return respuesta if isinstance(respuesta, dict) else {"respuesta": respuesta}
    except ImportError:
        raise HTTPException(503, "Instala el lector de Integracion SIE. Puedes usar los botones rápidos.")
    except ValueError as e:
        raise HTTPException(503, f"{e} Puedes usar los botones rápidos.")
    except Exception:  # noqa: BLE001
        logging.exception("Error en el chat")
        raise HTTPException(502, "OpenAI no respondió. Puedes usar los botones rápidos.")


# -------------------------------------------------------------------- tags
@app.get("/api/tag/{nombre}")
def tag(nombre: str, oc: str = "", producto: str = ""):
    fn = herramientas.TAGS.get(nombre)
    if not fn:
        raise HTTPException(404, "Tag desconocido.")
    if nombre in {"pedido", "riesgo"}:
        if not oc:
            raise HTTPException(400, "Falta el número de OC.")
        return fn(oc)
    if nombre == "producto":
        if not producto:
            raise HTTPException(400, "Falta el producto.")
        return fn(producto)
    return fn()


@app.get("/api/productos")
def productos(q: str = ""):
    with conexion() as conn:
        inv = datos.cargar_inventario(conn)
    return [f"{r['id_producto']} — {r['descripcion']}" for r in datos.buscar_inventario(inv, q, 15)]


# ------------------------------------------------------------ PDF -> tabla
@app.post("/api/pdf/leer")
async def pdf_leer(tipo: str = Form(...), archivo: UploadFile = File(...)):
    if tipo not in ("oc", "guia"):
        raise HTTPException(400, "El tipo debe ser 'oc' o 'guia'.")
    nombre = archivo.filename or ""
    contenido = await archivo.read(4 * 1024 * 1024 + 1)
    if not contenido or len(contenido) > 4 * 1024 * 1024:
        raise HTTPException(400, "Selecciona un archivo de hasta 4 MB.")
    try:
        from sie_documentos import leer_documento
        prompt = Path(__file__).with_name("prompts") / ("PROMPT_OC.txt" if tipo == "oc" else "PROMPT_GUIA.txt")
        raw, origen = await run_in_threadpool(leer_documento, tipo, nombre, contenido, prompt.read_text(encoding="utf-8"))
        d = documentos.normalizar_oc(raw) if tipo == "oc" else documentos.normalizar_guia(raw)
    except ImportError:
        raise HTTPException(503, "Instala o monta el lector compartido de Integracion SIE.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    except Exception:  # noqa: BLE001
        logging.exception("Error leyendo documento de logística")
        raise HTTPException(502, "No se pudo leer el documento. Verifica el archivo y el servicio de lectura.")
    obs = []
    if tipo == "guia":
        with conexion() as conn:
            obs = documentos.revisar_guia(conn, d)
    d["origen_lectura"] = origen
    d["confianza"] = ("Revisión necesaria" if not d["items"] or d["dudosos"]
                      or any(i["dudosos"] for i in d["items"]) else "Campos completos")
    return {"datos": d, "observaciones": obs}


@app.post("/api/oc/stock")
def revisar_stock_oc(d: dict = Body(...)):
    if d.get("tipo") != "oc":
        raise HTTPException(400, "La revisión de stock requiere una OC.")
    items = d.get("items", [])
    if not isinstance(items, list) or not items or len(items) > 100:
        raise HTTPException(400, "Revisa las líneas de la OC.")
    with conexion() as conn:
        inventario = datos.cargar_inventario(conn)
        pedidos = datos.cargar_pedidos(conn, config.hoy())
    reservado = datos.comprometido(pedidos, inventario)
    requeridas = {}
    try:
        for item in items:
            clave = (reglas.normalizar(item["id_producto"]), reglas.normalizar(item["descripcion"]))
            cant = float(item["cantidad"])
            if not all(clave) or not 0 < cant < 10**10:
                raise ValueError
            requeridas[clave] = requeridas.get(clave, 0) + cant
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "Completa código, descripción y cantidad positiva en cada línea.")
    catalogo = {}
    for fila in inventario:
        clave = (reglas.normalizar(fila["id_producto"]), reglas.normalizar(fila["descripcion"]))
        catalogo.setdefault(clave, []).append(fila)
    salida = []
    for clave, cantidad in requeridas.items():
        filas = catalogo.get(clave, [])
        fila = {"articulo": " · ".join(clave), "pedido": cantidad, "disponible": None,
                "estado": "Variante sin coincidencia única"}
        if len(filas) == 1:
            stock = filas[0]
            disp = float(stock["stock_actual"]) - reservado.get((stock["id_producto"], stock["descripcion"]), 0)
            fila.update(disponible=disp, estado="Alcanza" if disp >= cantidad else "Stock insuficiente")
        salida.append(fila)
    return {"lineas": salida}


@app.post("/api/pdf/revisar")
def pdf_revisar(d: dict = Body(...)):
    """Vuelve a revisar una guía después de que la persona corrigió la tabla."""
    try:
        with conexion() as conn:
            return {"observaciones": documentos.revisar_guia(conn, d)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/pdf/confirmar")
def pdf_confirmar(cuerpo: dict = Body(...)):
    d, forzar = cuerpo.get("datos"), cuerpo.get("forzar", False)
    if not isinstance(d, dict) or not isinstance(forzar, bool):
        raise HTTPException(400, "Envía un documento válido y una confirmación explícita.")
    try:
        with conexion() as conn:
            if d.get("tipo") == "oc":
                return documentos.guardar_oc(conn, d)
            if d.get("tipo") == "guia":
                return documentos.guardar_guia(conn, d, forzar=forzar)
    except PermissionError as e:
        return JSONResponse(status_code=409, content={"requiere_confirmacion": True, "observaciones": json.loads(str(e))})
    except ValueError as e:
        raise HTTPException(400, str(e))
    raise HTTPException(400, "Tipo de documento desconocido.")


@app.post("/api/pdf/excel")
def pdf_excel(d: dict = Body(...)):
    if d.get("tipo") == "oc":
        datos_xlsx, nombre = excel.excel_oc(d), f"Orden_Compra_{d.get('id_orden') or 'sin_id'}.xlsx"
    elif d.get("tipo") == "guia":
        datos_xlsx, nombre = excel.excel_guia(d), f"Guia_Remision_{d.get('id_guia') or 'sin_id'}.xlsx"
    else:
        raise HTTPException(400, "Tipo de documento desconocido.")
    return Response(datos_xlsx, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


# ------------------------------------------------------------------ alertas
@app.post("/api/alertas/revisar")
def revisar_alertas():
    with conexion() as conn:
        r = alertas.revisar(conn, config.hoy())
    return herramientas.limpiar(r)


# ---------------------------------------------- escrituras manuales (confirmadas)
@app.post("/api/entregas")
def confirmar_datos_entrega(c: dict = Body(...)):
    nuevos = {k: str(c.get(k) or "").strip()[:250] for k in ("receptor", "direccion", "fecha", "ventana")}
    fecha = reglas.a_fecha(nuevos["fecha"])
    acordado_por = str(c.get("acordado_por") or "").strip()[:120]
    if not nuevos["receptor"] or not nuevos["direccion"] or not fecha or not acordado_por:
        raise HTTPException(400, "Confirma persona o área, dirección, fecha y quién acordó la entrega.")
    nuevos["fecha"] = fecha.isoformat()
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, str(c.get("oc") or ""))
        if not id_orden:
            raise HTTPException(404, "La OC no existe.")
        pedido = conn.execute("SELECT fecha_entrega_original,datos_entrega FROM pedidos WHERE id_orden=%s FOR UPDATE",
                              (id_orden,)).fetchone()
        vigente = conn.execute("SELECT fecha_nueva FROM reprogramaciones WHERE id_orden=%s ORDER BY id DESC LIMIT 1",
                               (id_orden,)).fetchone()
        original = pedido["fecha_entrega_original"]
        if (vigente or original) and fecha != (vigente["fecha_nueva"] if vigente else original):
            eventos.registrar_reprogramacion(conn, id_orden, fecha, acordado_por,
                                             "Acuerdo de entrega confirmado", origen="manual")
        if nuevos != pedido["datos_entrega"] or not original:
            conn.execute("""UPDATE pedidos SET datos_entrega=%s::jsonb,
                         fecha_entrega_original=COALESCE(fecha_entrega_original,%s) WHERE id_orden=%s""",
                         (json.dumps(nuevos), fecha, id_orden))
            anotar(conn, "confirmar_entrega", id_orden, usuario=acordado_por)
    return {"mensaje": f"Datos de entrega guardados para {id_orden}."}


@app.post("/api/reprogramaciones")
def reprogramar(c: dict = Body(...)):
    try:
        with conexion() as conn:
            id_orden = datos.resolver_orden(conn, c.get("oc", ""))
            if not id_orden:
                raise ValueError("La OC no existe.")
            if not reglas.a_fecha(c.get("fecha_nueva")):
                raise ValueError("Fecha nueva inválida (AAAA-MM-DD).")
            eventos.registrar_reprogramacion(conn, id_orden, c["fecha_nueva"], c.get("acordado_por") or "Logística",
                                             c.get("motivo"), origen="manual")
        return {"mensaje": f"OC {id_orden} reprogramada al {reglas.f(reglas.a_fecha(c['fecha_nueva']))}."}
    except ValueError as e:
        raise HTTPException(400, str(e))


def _operacion(accion, *args):
    try:
        with conexion() as conn:
            return accion(conn, *args)
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/compras/faltantes")
def faltantes_compra(oc: str):
    return _operacion(abastecimiento.faltantes_pedido, oc)


@app.post("/api/compras")
def registrar_compra(c: dict = Body(...)):
    return _operacion(abastecimiento.registrar_compra, c)


@app.post("/api/compras/recepcion")
def recibir_compra(c: dict = Body(...)):
    fecha = reglas.a_fecha(c["fecha"]) if c.get("fecha") else config.ahora().date()
    return _operacion(abastecimiento.recibir_compra, c.get("id_compra"), fecha)


@app.get("/api/despacho/estado")
def estado_despacho(oc: str):
    return _operacion(despacho.estado, oc)


@app.post("/api/despacho/despachar")
def marcar_para_despacho(c: dict = Body(...)):
    return _operacion(despacho.marcar_despachar, c.get("oc"))


@app.post("/api/despacho/quitar")
def quitar_de_despacho(c: dict = Body(...)):
    return _operacion(despacho.quitar_despachar, c.get("oc"))


@app.get("/api/despacho/formulario")
def formulario_guia(oc: str):
    return _operacion(despacho.formulario, oc)


@app.post("/api/despacho/guia")
def generar_guia(c: dict = Body(...)):
    return _operacion(despacho.guardar_guia, c)


@app.post("/api/despacho/anular")
def anular_guia(c: dict = Body(...)):
    return _operacion(despacho.anular_guia, c.get("oc"), c.get("id_guia"))


@app.post("/api/despacho/despachado")
def confirmar_salida(c: dict = Body(...)):
    return _operacion(despacho.marcar_despachado, c.get("oc"), c.get("fecha"), c.get("id_guia"))


@app.get("/api/despacho/guia/{id_guia:path}/pdf")
def guia_pdf(id_guia: str):
    from .guia_pdf import renderizar

    guia = _operacion(despacho.datos_guia, id_guia)
    return Response(renderizar(guia), media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote('Guia-' + id_guia + '.pdf', safe='')}",
                             "Cache-Control": "private, no-store"})


@app.get("/api/despacho/guia/{id_guia:path}/excel")
def guia_excel(id_guia: str):
    guia = _operacion(despacho.datos_guia, id_guia)
    return Response(excel.excel_guia(guia), media_type=XLSX,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote('Guia-' + id_guia + '.xlsx', safe='')}",
                             "Cache-Control": "private, no-store"})


# -------------------------------------------------------------- contingencia
@app.get("/api/contingencia/descargar")
def contingencia():
    with conexion() as conn:
        pedidos = [p for p in datos.cargar_pedidos(conn, config.hoy()) if p["estado"] != reglas.ESTADO_COMPLETO]
        anotar(conn, "contingencia", f"{len(pedidos)} pedidos")
    nombre = f"Contingencia_{config.hoy().isoformat()}.xlsx"
    return Response(excel.excel_contingencia(pedidos, config.ahora()), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


# ------------------------------------------------------- orquestación (5.6)
@app.post("/eventos")
def recibir_evento(ev: dict = Body(...)):
    """Recibe un evento de otro agente (p. ej. Ventas -> pedido_reprogramado)."""
    with conexion() as conn:
        return eventos.procesar_evento(conn, ev)


@app.get("/eventos/salida")
def eventos_salida(destino: str = "ventas", solo_pendientes: bool = True,
                   id_orden: str = "", tipo: str = ""):
    """Filtra por destinatario y, cuando se solicita, por orden y tipo de evento."""
    consulta = "SELECT * FROM eventos WHERE origen='logistica' AND destino=%s"
    parametros = [destino]
    if solo_pendientes:
        consulta += " AND estado='pendiente'"
    if id_orden:
        consulta += " AND contenido->>'id_orden'=%s"
        parametros.append(id_orden)
    if tipo:
        consulta += " AND tipo=%s"
        parametros.append(tipo)
    with conexion() as conn:
        filas = conn.execute(consulta + " ORDER BY fecha_hora,id_evento", parametros).fetchall()
    return herramientas.limpiar(filas)


@app.post("/eventos/salida/{id_evento}/confirmar")
def confirmar_salida(id_evento: str, destino: str = "", tipo: str = ""):
    """El receptor confirma que recibió el evento."""
    with conexion() as conn:
        consulta = "UPDATE eventos SET estado='procesado' WHERE id_evento=%s AND origen='logistica'"
        parametros = [id_evento]
        if destino:
            consulta += " AND destino=%s"
            parametros.append(destino)
        if tipo:
            consulta += " AND tipo=%s"
            parametros.append(tipo)
        cur = conn.execute(consulta, parametros)
        if cur.rowcount == 0:
            raise HTTPException(404, "Evento no encontrado.")
    return {"estado": "procesado"}


@app.get("/consulta_disponibilidad")
def api_disponibilidad(articulo: str, cantidad: int, fecha_deseada: str = ""):
    return herramientas.consulta_disponibilidad(articulo, cantidad, fecha_deseada)


@app.get("/api/guias/{id_guia:path}")
def guia_para_finanzas(id_guia: str):
    with conexion() as conn:
        guia = conn.execute(
            "SELECT g.id_guia, g.id_orden, g.fecha_traslado, g.cliente_ruc, g.cliente_nombre, "
            "p.trazabilidad_comercial AS trazabilidad "
            "FROM guias g JOIN pedidos p ON p.id_orden=g.id_orden WHERE g.id_guia=%s AND g.despachada", (id_guia,)
        ).fetchone()
        if guia is None:
            raise HTTPException(404, "Guía no encontrada.")
        items = conn.execute(
            "SELECT id_producto, descripcion, cantidad, unidad FROM guia_items WHERE id_guia=%s ORDER BY id",
            (id_guia,),
        ).fetchall()
    return {**guia, "items": [{**item, "cantidad": str(item["cantidad"])} for item in items]}


@app.post("/api/simulador_ventas")
def simulador_ventas(c: dict = Body(...)):
    """Simulador de Ventas para la demo: envía un `pedido_reprogramado` a este mismo agente."""
    import uuid

    ev = {"id_evento": f"sim-{uuid.uuid4().hex[:10]}", "tipo": "pedido_reprogramado", "origen": "ventas",
          "contenido": {"id_orden": c.get("oc", ""), "fecha_nueva": c.get("fecha_nueva", ""),
                        "acordado_por": "Ventas (simulado)", "motivo": c.get("motivo") or "Falta de stock"}}
    with conexion() as conn:
        return eventos.procesar_evento(conn, ev)
