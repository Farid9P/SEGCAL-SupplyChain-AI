"""Backend FastAPI: sirve el chat HTML y la API. Se corre con un solo comando."""
import json
import logging
import hmac
import re
import os
from fastapi import Header
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from starlette.concurrency import run_in_threadpool
from . import abastecimiento, flota, chat_openai, alertas, config, datos, documentos, eventos, excel, gemini, herramientas, programador, reglas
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
        "hoy": config.hoy(), "fecha_simulada": bool(config.FECHA_SIMULADA), "whatsapp": config.WHATSAPP_MODO,
        "openai": bool(config.OPENAI_API_KEY), "gemini": bool(config.GEMINI_API_KEY), "inventario_cargado": inv["f"], "productos": inv["n"], "pedidos": n_ped,
    })


# -------------------------------------------------------------------- chat
def chat_demo(cuerpo: dict = Body(...)):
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
@app.post("/api/chat")
def chat(cuerpo: dict = Body(...)):
    if not config.GEMINI_API_KEY:
        return chat_demo(cuerpo)
    mensaje = (cuerpo.get("mensaje") or "").strip()
    if not mensaje:
        raise HTTPException(400, "Mensaje vacío.")
    try:
        return {"respuesta": gemini.chat(mensaje, cuerpo.get("historial", []))}
    except RuntimeError as e:
        raise HTTPException(503, f"{e}. Los botones rápidos siguen funcionando sin Gemini.")
    except Exception as e:  # noqa: BLE001
        logging.exception("Error en el chat")
        raise HTTPException(502, "Gemini no respondió. Usa los botones rápidos mientras tanto.")


# -------------------------------------------------------------------- tags
@app.get("/api/tag/{nombre}")
def tag(nombre: str, oc: str = "", producto: str = ""):
    fn = herramientas.TAGS.get(nombre)
    if not fn:
        raise HTTPException(404, "Tag desconocido.")
    if nombre in ("pedido", "plan_abastecimiento"):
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
async def leer_demo(tipo: str = Form(...), archivo: UploadFile = File(...)):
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


@app.post("/api/pdf/leer")
async def pdf_leer(tipo: str = Form(...), archivo: UploadFile = File(...)):
    if tipo not in ("oc", "guia"):
        raise HTTPException(400, "El tipo debe ser 'oc' o 'guia'.")
    if not config.GEMINI_API_KEY:
        return await leer_demo(tipo, archivo)
    pdf = await archivo.read(4194305)
    if len(pdf) > 4194304:
        raise HTTPException(400, "El máximo es 4 MB.")
    if not pdf.startswith(b"%PDF"):
        raise HTTPException(400, "El archivo no parece un PDF.")
    try:
        raw = await run_in_threadpool(gemini.leer_pdf, tipo, pdf)
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    except Exception as e:  # noqa: BLE001
        logging.exception("Error leyendo PDF")
        raise HTTPException(502, "Gemini no pudo leer el PDF.")
    d = documentos.normalizar_oc(raw) if tipo == "oc" else documentos.normalizar_guia(raw)
    obs = []
    if tipo == "guia":
        with conexion() as conn:
            obs = documentos.revisar_guia(conn, d)
    return {"datos": d, "observaciones": obs}


@app.post("/api/pdf/revisar")
def pdf_revisar(d: dict = Body(...)):
    """Vuelve a revisar una guía después de que la persona corrigió la tabla."""
    with conexion() as conn:
        return {"observaciones": documentos.revisar_guia(conn, d)}


@app.post("/api/pdf/confirmar")
def pdf_confirmar(cuerpo: dict = Body(...)):
    d, forzar = cuerpo.get("datos", {}), bool(cuerpo.get("forzar"))
    try:
        with conexion() as conn:
            if d.get("tipo") == "oc":
                return documentos.guardar_oc(conn, d)
            if d.get("tipo") == "guia":
                return documentos.guardar_guia(conn, {**d, "origen":"pdf"}, forzar=forzar)
    except PermissionError as e:
        return JSONResponse(status_code=409, content={"requiere_confirmacion": True, "observaciones": json.loads(str(e))})
    except ValueError as e:
        raise HTTPException(400, str(e))
    raise HTTPException(400, "Tipo de documento desconocido.")


@app.get("/api/flota")
def estado_flota():
    return flota.resumen()


def _datos_despacho(conn, id_orden):
    pedidos = datos.cargar_pedidos(conn, config.hoy())
    p = next((x for x in pedidos if x["id_orden"] == id_orden), None)
    if p is None:
        raise ValueError("La OC no existe.")
    datos.exigir_pedido_para_despacho(p)
    inv = datos.cargar_inventario(conn)
    disponibilidad = datos.disponibilidad_pedido(p, pedidos, inv)
    saldos = {(str(s["id_producto"]).strip(), reglas.normalizar(s["descripcion"])): s["saldo"] for s in p["saldo"]}
    return p, inv, saldos, disponibilidad


@app.post("/api/despachos/preparar")
def preparar_despacho(c: dict = Body(...)):
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, c.get("oc", ""))
        if not id_orden:
            raise HTTPException(404, "La OC no existe.")
        try:
            p, inv, _saldos, disponibilidad = _datos_despacho(conn, id_orden)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    filas = []
    for s in p["saldo"]:
        clave = (str(s["id_producto"]).strip(), reglas.normalizar(s["descripcion"]))
        disp = disponibilidad.get(clave)
        cantidad = reglas.cantidad_despachable(s["saldo"], disp)
        filas.append({"id_producto": s["id_producto"], "descripcion": s["descripcion"], "saldo": s["saldo"],
                      "disponible": disp, "cantidad_propuesta": cantidad,
                      "nota": "Sin stock: coordinar abastecimiento" if not disp else None,
                      "requiere_abastecimiento": cantidad < s["saldo"]})
    return {"oc": id_orden, "items": filas, "pedido": datos.folio_pedido(p),
            "guias": [g["id_guia"] for g in p["guias"]], "fecha_orden": p["fecha_orden"],
            "fecha_vigente": p["fecha_vigente"]}


@app.post("/api/despachos/confirmar")
def confirmar_despacho(c: dict = Body(...)):
    try:
        with conexion() as conn:
            id_orden = datos.resolver_orden(conn, c.get("oc", ""))
            if not id_orden:
                raise ValueError("La OC no existe.")
            # Serializa despachos concurrentes de la misma OC antes de recalcular saldo y stock.
            conn.execute("SELECT id_orden FROM pedidos WHERE id_orden=%s FOR UPDATE", (id_orden,))
            p, inv, saldos, disponibilidad = _datos_despacho(conn, id_orden)
            items = c.get("items") or []
            if not items:
                raise ValueError("El despacho debe incluir al menos un artículo.")
            reglas.validar_despacho(items, saldos, disponibilidad)
            numero = id_orden.rsplit("-", 1)[-1].lstrip("0") or "0"
            prefijo = f"MAN-{numero}-"
            existentes = conn.execute("SELECT id_guia FROM guias WHERE id_guia LIKE %s", (prefijo + "%",)).fetchall()
            usados = {int(x["id_guia"][len(prefijo):]) for x in existentes if x["id_guia"][len(prefijo):].isdigit()}
            id_guia = c.get("id_guia") or f"{prefijo}{next(n for n in range(1, len(usados) + 2) if n not in usados)}"
            if c.get("id_guia") and conn.execute("SELECT 1 FROM guias WHERE id_guia=%s", (id_guia,)).fetchone():
                raise ValueError("La guía indicada ya existe.")
            fecha = reglas.a_fecha(c["fecha_traslado"]) if c.get("fecha_traslado") else config.ahora().date()
            if not fecha or fecha > config.ahora().date() or (p["fecha_orden"] and fecha < p["fecha_orden"]):
                raise ValueError("Revisa la fecha de salida. Debe estar entre la orden y hoy.")
            unidades = {(str(x["id_producto"]).strip(), reglas.normalizar(x["descripcion"])): x.get("unidad")
                        for x in p["saldo"]}
            guia = {"tipo": "guia", "id_guia": id_guia, "id_orden": id_orden, "fecha_traslado": fecha,
                    "placa": c.get("placa"), "conductor": c.get("conductor"), "cliente_ruc": p.get("cliente_ruc"),
                    "cliente_nombre": p.get("cliente_nombre"), "origen": "manual",
                    "items": [{**i, "unidad": unidades[(str(i["id_producto"]).strip(), reglas.normalizar(i["descripcion"]))]} for i in items]}
            try:
                guia["placa"] = flota.confirmar_placa(c.get("placa"))
            except (flota.SinConexion, ValueError) as exc:
                # Conservar la negativa aunque se revierta la transacción del despacho.
                placa = re.sub(r"[- ]", "", str(c.get("placa") or "")).upper()
                if re.fullmatch("[A-Z0-9]{3,16}", placa):
                    causa = "sin_conexion" if isinstance(exc, flota.SinConexion) else "rechazada"
                    with conexion() as auditoria:
                        anotar(auditoria, "bloqueo_flota", f"{id_orden}|{placa}|{causa}")
                if isinstance(exc, flota.SinConexion):
                    raise HTTPException(503, "Mantenimiento no responde. Despacho bloqueado hasta verificar la placa.")
                raise
            documentos.guardar_guia(conn, guia, forzar=bool(c.get("forzar")))
            usuario = c.get("usuario") or "logistica"
            for i in items:
                fila_inv = reglas.producto_exacto(i["id_producto"], i["descripcion"], inv)
                if fila_inv is None:
                    raise ValueError(f"No hay datos de inventario para {i['id_producto']} {i['descripcion']}.")
                cur = conn.execute("UPDATE inventario SET stock_actual=stock_actual-%s WHERE id_producto=%s AND descripcion=%s AND stock_actual >= %s",
                                   (i["cantidad"], fila_inv["id_producto"], fila_inv["descripcion"], i["cantidad"]))
                if cur.rowcount != 1:
                    raise ValueError("El inventario cambió o no hay stock suficiente; vuelve a preparar el despacho.")
                conn.execute("INSERT INTO movimientos_inventario (id_producto,descripcion,cantidad,tipo,id_orden,id_guia,usuario) VALUES (%s,%s,%s,'salida_despacho_manual',%s,%s,%s)",
                             (fila_inv["id_producto"], fila_inv["descripcion"], i["cantidad"], id_orden, id_guia, usuario))
            anotar(conn, "despacho_manual", f"{id_guia} -> {id_orden} · {len(items)} artículos", usuario)
            actualizado = next(x for x in datos.cargar_pedidos(conn, config.hoy()) if x["id_orden"] == id_orden)
            if actualizado["saldo_total"] <= 0:
                alertas.cancelar_alertas_pedido(conn, id_orden)
            return {"id_guia": id_guia, "estado": actualizado["estado"], "saldo": actualizado["saldo"],
                    "saldo_pendiente": actualizado["saldo_total"] > 0}
    except PermissionError as e:
        return JSONResponse(status_code=409, content={"requiere_confirmacion": True, "observaciones": json.loads(str(e))})
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/pdf/excel")
def pdf_excel(d: dict = Body(...)):
    if d.get("tipo") == "oc":
        datos_xlsx, nombre = excel.excel_oc(d), f"Orden_Compra_{d.get('id_orden') or 'sin_id'}.xlsx"
    elif d.get("tipo") == "guia":
        datos_xlsx, nombre = excel.excel_guia(d), f"Guia_Remision_{d.get('id_guia') or 'sin_id'}.xlsx"
    else:
        raise HTTPException(400, "Tipo de documento desconocido.")
    return Response(datos_xlsx, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@app.get("/api/despachos/{id_guia}/pdf")
def despacho_pdf(id_guia: str):
    from . import despacho, guia_pdf
    guia = _operacion(despacho.datos_guia, id_guia)
    return Response(guia_pdf.renderizar(guia), media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="Guia_SEGCAL.pdf"'})


@app.get("/api/despachos/{id_guia}/excel")
def despacho_excel(id_guia: str):
    with conexion() as conn:
        guia = conn.execute("SELECT * FROM guias WHERE id_guia=%s", (id_guia,)).fetchone()
        if not guia:
            raise HTTPException(404, "La guía no existe.")
        guia["items"] = conn.execute("SELECT id_producto, descripcion, cantidad, unidad FROM guia_items WHERE id_guia=%s ORDER BY id", (id_guia,)).fetchall()
    datos_xlsx = excel.excel_guia(guia)
    return Response(datos_xlsx, media_type=XLSX, headers={"Content-Disposition": 'attachment; filename="Guia_Remision.xlsx"'})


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
            conn.execute("SELECT 1 FROM pedidos WHERE id_orden=%s FOR UPDATE", (id_orden,))
            if conn.execute("SELECT 1 FROM eventos WHERE id_evento=%s", ("entregado-"+id_orden,)).fetchone():
                raise ValueError("La entrega ya se confirmó.")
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
    return _operacion(abastecimiento.registrar_compra, {**c, "producto": c.get("id_producto") or c.get("producto")})


@app.post("/api/abastecimiento/avisar_ventas")
def avisar_ventas(c: dict = Body(...)):
    import hashlib
    oc = c.get("oc", "")
    plan = herramientas.plan_abastecimiento(oc)
    if plan["titulo"] == "Pedido no encontrado":
        raise HTTPException(404, plan.get("nota", "OC no encontrada."))
    with conexion() as conn:
        id_orden = datos.resolver_orden(conn, oc)
        pedidos = datos.cargar_pedidos(conn, config.hoy())
        p = next(x for x in pedidos if x["id_orden"] == id_orden)
        propuesta_txt = plan.get("resumen", {}).get("Fecha más temprana de pedido completo")
        propuesta = reglas.a_fecha(propuesta_txt)
        if propuesta is None and propuesta_txt:
            try:
                propuesta = datetime.strptime(str(propuesta_txt), "%d/%m/%Y").date()
            except ValueError:
                pass
        if not reglas.fecha_posterior_a_entrega(propuesta, p["fecha_vigente"]):
            return {"estado": "sin_riesgo", "mensaje": "Ningún artículo está en riesgo para la fecha vigente; no se generó aviso."}
        tabla_plan = (plan.get("tablas") or [{}])[0]
        filas_plan = {}
        for fila in tabla_plan.get("filas", []):
            try:
                faltante = float(fila[5])
            except (TypeError, ValueError):
                continue
            if faltante > 0:
                clave = (str(fila[0]).strip(), reglas.normalizar(fila[1]))
                filas_plan[clave] = faltante
        items = [{"id_producto": fila[0], "descripcion": fila[1], "faltante": faltante}
                 for clave, faltante in filas_plan.items()
                 for fila in tabla_plan.get("filas", [])
                 if (str(fila[0]).strip(), reglas.normalizar(fila[1])) == clave]
        fecha_propuesta = propuesta or config.hoy()
        fecha_txt = fecha_propuesta.isoformat()
        digest = hashlib.sha256(f"{id_orden}|{fecha_txt}".encode()).hexdigest()[:16]
        id_evento = f"abast-{digest}"
        contenido = {"id_orden": id_orden, "fecha_mas_temprana_posible": fecha_txt, "articulos_faltantes": items}
        contenido["trazabilidad"] = p.get("trazabilidad_comercial")
        cur = conn.execute("""INSERT INTO eventos (id_evento,tipo,origen,destino,contenido)
                        VALUES (%s,'entrega_en_riesgo','logistica','ventas',%s::jsonb) ON CONFLICT DO NOTHING""",
                     (id_evento, json.dumps(contenido)))
        ya_existia = cur.rowcount == 0
        if ya_existia:
            evento_guardado = conn.execute("SELECT contenido FROM eventos WHERE id_evento=%s", (id_evento,)).fetchone()
            contenido = evento_guardado["contenido"]
            if isinstance(contenido, str):
                contenido = json.loads(contenido)
            items = contenido.get("articulos_faltantes", [])
            id_orden = contenido.get("id_orden", id_orden)
            fecha_propuesta = reglas.a_fecha(contenido.get("fecha_mas_temprana_posible")) or fecha_propuesta
        anotar(conn, "avisar_ventas_abastecimiento", f"{id_orden} propuesta {fecha_txt}; evento {id_evento}" + (" (ya existía)" if ya_existia else ""))
    articulos_tardios = []
    for articulo in items:
        fila = next((f for f in tabla_plan.get("filas", [])
                     if str(f[0]).strip() == str(articulo["id_producto"]).strip()
                     and reglas.normalizar(f[1]) == reglas.normalizar(articulo["descripcion"])), None)
        if not fila or not fila[8] or fila[8] == "—":
            continue
        llegada = reglas.a_fecha(fila[8])
        if llegada is None:
            try:
                llegada = datetime.strptime(str(fila[8]), "%d/%m/%Y").date()
            except ValueError:
                continue
        if p["fecha_vigente"] and llegada > p["fecha_vigente"]:
            articulos_tardios.append({**articulo, "fecha_llegada": llegada})
    texto = (f"La OC {id_orden} tiene artículos pendientes. La fecha más temprana estimada para completar la entrega es {reglas.f(fecha_propuesta)}. "
             f"Artículos que llegarían después de la entrega: {reglas.texto_articulos_faltantes(articulos_tardios)}.")
    return {"estado": "existente" if ya_existia else "registrado", "mensaje": "El evento ya existía." if ya_existia else "Evento registrado para Ventas.", "texto": texto, "id_evento": id_evento}


@app.post("/api/compras/recepcion")
def recibir_compra(c: dict = Body(...)):
    fecha = reglas.a_fecha(c["fecha"]) if c.get("fecha") else config.ahora().date()
    return _operacion(abastecimiento.recibir_compra, c.get("id_compra"), fecha)


@app.get("/api/contingencia/descargar")
def contingencia():
    with conexion() as conn:
        pedidos = [p for p in datos.cargar_pedidos(conn, config.hoy()) if p["estado"] not in reglas.ESTADOS_CERRADOS]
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


@app.post("/api/despachos/entrega")
def confirmar_entrega(c: dict = Body(...)):
    """La fecha real requiere una confirmación humana después de la última salida."""
    fecha = reglas.a_fecha(c.get("fecha"))
    operador = str(c.get("operador") or "").strip()[:80]
    if not fecha or fecha > config.ahora().date() or not operador or c.get("confirmar") is not True:
        raise HTTPException(400, "Indica fecha real, responsable y confirmación de la recepción.")
    with conexion() as conn:
        orden = datos.resolver_orden(conn, str(c.get("oc") or ""))
        if not orden:
            raise HTTPException(404, "No se encontró el pedido.")
        conn.execute("SELECT 1 FROM pedidos WHERE id_orden=%s FOR UPDATE", (orden,))
        pedido = next(x for x in datos.cargar_pedidos(conn, config.hoy()) if x["id_orden"] == orden)
        if not pedido["guias"] or pedido["saldo_total"] or not pedido["trazabilidad_comercial"]:
            raise HTTPException(409, "Completa el despacho del pedido comercial antes de registrar la entrega.")
        if fecha < max(g["fecha_traslado"] for g in pedido["guias"]):
            raise HTTPException(400, "La entrega no puede ser anterior a la última salida.")
        evento = "entregado-" + orden
        contenido = dict(id_orden=orden, fecha_entrega_real=fecha.isoformat(),
                         trazabilidad=pedido["trazabilidad_comercial"])
        cur = conn.execute("""INSERT INTO eventos (id_evento,tipo,origen,destino,contenido)
                              VALUES (%s,'pedido_entregado','logistica','ventas',%s::jsonb)
                              ON CONFLICT DO NOTHING""", (evento, json.dumps(contenido)))
        if cur.rowcount:
            anotar(conn, "entrega_confirmada", f"{orden} · {fecha}", operador)
        else:
            anterior = conn.execute("SELECT contenido FROM eventos WHERE id_evento=%s", (evento,)).fetchone()
            if anterior["contenido"] != contenido:
                raise HTTPException(409, "Esta orden ya tiene una fecha de entrega real.")
    return {"mensaje": f"Entrega de {orden} registrada el {reglas.f(fecha)}."}


@app.get("/api/interna/seguimiento/{orden}")
def historial_operacion(orden: str, authorization: str = Header("")):
    """Solo hechos de esta OC, sin documentos, datos de contacto ni nombres."""
    token = os.getenv("SIE_ORQUESTADOR_TOKEN")
    if not token or not hmac.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
        raise HTTPException(401)
    if not re.fullmatch("[0-9]{4}-[0-9]{6}", orden):
        raise HTTPException(400)
    with conexion() as conn:
        eventos = conn.execute("""
            SELECT fecha_hora AS fecha,tipo,contenido->>'id_guia' AS guia,
                   contenido->>'fecha_nueva' AS nueva, contenido->>'fecha_entrega_real' AS real,
                   contenido->>'completo' AS completo
            FROM eventos WHERE contenido->>'id_orden'=%s AND
              (tipo='pedido_modificado' OR destino='ventas')
            ORDER BY fecha_hora, id_evento""", (orden,)).fetchall()
        guias = conn.execute("""SELECT id_guia,placa,EXISTS (
            SELECT 1 FROM bitacora b WHERE b.accion='despacho_manual'
            AND starts_with(b.detalle, g.id_guia || ' -> ' || g.id_orden || ' ·')) AS validada
            FROM guias g WHERE id_orden=%s""", (orden,)).fetchall()
        bloqueos = conn.execute("""
            SELECT fecha_hora AS fecha,split_part(detalle,'|',2) AS placa,
                   split_part(detalle,'|',3) AS causa FROM bitacora
            WHERE accion='bloqueo_flota' AND split_part(detalle,'|',1)=%s ORDER BY id""",
            (orden,)).fetchall()
        compras = conn.execute("""SELECT id_compra,fecha_compra,fecha_recepcion,cantidad,
            (SELECT min(fecha_hora) FROM bitacora WHERE accion='registrar_compra'
             AND starts_with(detalle, 'Compra ' || id_compra || ' ·')) AS alta,
            (SELECT min(fecha_hora) FROM bitacora WHERE accion='recepcion_compra'
             AND starts_with(detalle, 'Compra ' || id_compra || ' ·')) AS ingreso
                               FROM compras_proveedor WHERE id_orden=%s""", (orden,)).fetchall()
    return dict(eventos=eventos, guias=guias, bloqueos=bloqueos, compras=compras)
