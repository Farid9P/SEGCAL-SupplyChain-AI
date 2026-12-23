"""Vista de lectura para la demo. Las decisiones pertenecen a los agentes."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import re
import sqlite3
from urllib.request import Request, urlopen

from sie_pc4 import verificar_expediente

LIMA = timezone(timedelta(hours=-5))


def abrir(nombre):
    db = sqlite3.connect(f"file:/ensayo/{nombre}.sqlite?mode=ro", uri=True, timeout=1)
    db.row_factory = sqlite3.Row
    return db


def referencia(texto, creado):
    if re.fullmatch("[0-9]{4}-[0-9]{6}", texto):
        return texto
    m = re.fullmatch(r"(?:O[.]? *C[.]? *(?:N[°º.]* *)?[-:#]? *)?([0-9]{1,6})", texto, re.I)
    return creado[:4] + "-" + m[1].zfill(6) if m else None


def operaciones(db):
    casos = []
    for p in db.execute("""SELECT p.id,p.codigo,p.oc_ref,p.creado,p.estado,c.numero,c.version,
                           p.cotizacion_id,p.cliente_id,p.fecha_entrega_real FROM pedidos p
                           JOIN cotizaciones c ON c.id=p.cotizacion_id ORDER BY p.id DESC"""):
        casos.append(dict(p) | dict(clave="p"+str(p["id"]), orden=referencia(p["oc_ref"], p["creado"])))
    for e in db.execute("""SELECT e.id,e.evidencia,e.creado,e.cotizacion_id,e.cliente_id,c.numero,c.version
                           FROM escalamientos e JOIN cotizaciones c ON c.id=e.cotizacion_id
                           WHERE e.tipo='OC_NO_COINCIDE' AND e.estado='ABIERTO' AND e.pedido_id IS NULL"""):
        ref = str(json.loads(e["evidencia"]).get("oc_ref") or "")
        casos.append(dict(clave="e"+str(e["id"]), codigo=f"ESC-{e['id']:04d}", oc_ref=ref,
                          estado="EN REVISIÓN", numero=e["numero"], version=e["version"],
                          cliente_id=e["cliente_id"], creado=e["creado"], id=None, orden=None))
    return sorted(casos, key=lambda x: x["creado"], reverse=True)


def comercial(db, p, registrar):
    args = (p["numero"], p["cliente_id"], p["version"])
    for c in db.execute("SELECT version,creado FROM cotizaciones WHERE numero=? AND cliente_id=? AND version<=?", args):
        registrar(c["creado"], "Comercial", f"Cotización {p['numero']} · v{c['version']}")
    automatico = p["id"] and db.execute(
        "SELECT 1 FROM bitacora WHERE objeto=? AND actor='demo:comercial' AND accion='REGISTRAR_OC'",
        ("pedido:"+str(p["id"]),)).fetchone()
    for e in db.execute("""SELECT e.* FROM escalamientos e JOIN cotizaciones c ON c.id=e.cotizacion_id
                           WHERE c.numero=? AND c.cliente_id=? AND c.version<=?""", args):
        if e["pedido_id"] and e["pedido_id"] != p["id"]:
            continue
        if e["tipo"] == "OC_NO_COINCIDE" and json.loads(e["evidencia"]).get("oc_ref") != p["oc_ref"]:
            continue
        folio = f"ESC-{e['id']:04d}"
        registrar(e["creado"], "Comercial", folio+" · "+{"OC_NO_COINCIDE":"OC no coincide", "CREDITO":"crédito"}.get(e["tipo"], e["tipo"].lower()), "alerta")
        if e["resuelto_en"]:
            registrar(e["resuelto_en"], "Supervisión de prueba" if automatico else "Supervisión", folio+" · "+{"OC_CORREGIDA":"OC corregida","APROBAR":"solicitud aprobada","PROPONER_PARCIAL":"entrega parcial propuesta"}.get(e["decision"], e["decision"].replace("_"," ").lower()), "decision")
    if p["id"]:
        acciones = {"REGISTRAR_OC":"Pedido registrado", "RESPONDER_ALTERNATIVA":"Respuesta del cliente",
                    "CERRAR_DESPACHO_PARCIAL":"Saldo completo verificado", "SENAL_LOGISTICA":"Aviso recibido",
                    "CONFIRMAR_DATOS_ENTREGA":"Datos de entrega confirmados"}
        for r in db.execute("SELECT fecha,accion,resultado FROM bitacora WHERE objeto=? ORDER BY id", ("pedido:"+str(p["id"]),)):
            if r["accion"] in acciones:
                texto = acciones[r["accion"]]
                if r["resultado"] != "OK":
                    texto += " · "+r["resultado"].lower().replace("_"," ")
                registrar(r["fecha"], "Comercial", texto,
                          "decision" if r["accion"] in ("CONFIRMAR_DATOS_ENTREGA","RESPONDER_ALTERNATIVA") else "normal")


def logistica(orden, token, registrar):
    base = os.environ["SIE_LOGISTICA_URL"].rstrip("/")
    req = Request(base+"/api/interna/seguimiento/"+orden, headers={"Authorization":"Bearer "+token})
    with urlopen(req, timeout=1.5) as r:
        datos = json.load(r)
    placas = {g["id_guia"]:g["placa"] for g in datos["guias"]}
    validadas = {g["id_guia"] for g in datos["guias"] if g.get("validada")}
    estados = {"pedido_modificado":"Pedido recibido", "pedido_entregado":"Entregado"}
    cambios = []
    for b in datos["bloqueos"]:
        cambios.append((datetime.fromisoformat(b["fecha"]), "Despacho bloqueado"))
        motivo = "sin conexión" if b["causa"] == "sin_conexion" else "placa no autorizada"
        registrar(b["fecha"], "Mantenimiento", f"Despacho bloqueado · {b['placa']} · {motivo}", "alerta")
    for e in datos["eventos"]:
        tipo = e["tipo"]
        if tipo in estados:
            cambios.append((datetime.fromisoformat(e["fecha"]), estados[tipo]))
        if tipo == "pedido_despachado":
            cambios.append((datetime.fromisoformat(e["fecha"]), "Despachado" if e["completo"]=="true" else "Despacho parcial"))
            guia = e["guia"]
            placa = placas.get(guia)
            if placa and guia in validadas:
                registrar(e["fecha"], "Mantenimiento", "Disponibilidad validada al despachar · "+placa)
            if placa:
                registrar(e["fecha"], "Logística", "Vehículo de salida · "+placa)
            texto = ("Despacho completo" if e["completo"]=="true" else "Despacho parcial")+" · "+guia
        elif tipo == "pedido_modificado":
            texto = "Pedido recibido o actualizado"
        elif tipo == "entrega_en_riesgo":
            texto = "Riesgo de retraso comunicado a Comercial"
        elif tipo in ("pedido_reprogramado","pedido_entregado"):
            dia = e["nueva"] or e["real"]
            texto = ("Nueva fecha" if e["nueva"] else "Recepción confirmada")+" · "+datetime.fromisoformat(dia).strftime("%d/%m/%Y")
        else:
            continue
        registrar(e["fecha"], "Logística", texto, "alerta" if tipo=="entrega_en_riesgo" else "normal")
    for compra in datos["compras"]:
        ref = f"Compra {compra['id_compra']} · {compra['cantidad']} unidades"
        registrar(compra.get("alta") or compra["fecha_compra"], "Abastecimiento", ref+" solicitadas")
        if compra["fecha_recepcion"]:
            registrar(compra.get("ingreso") or compra["fecha_recepcion"], "Abastecimiento", ref+" recibidas")
    actual = max(cambios,key=lambda cambio:cambio[0])[1] if cambios else "Sin evidencia logística"
    return bool(placas), actual


def finanzas(orden, registrar):
    with closing(abrir("finanzas")) as db:
        fac = db.execute("SELECT folio,centavos FROM facturas WHERE orden=?", (orden,)).fetchone()
        for r in db.execute("SELECT fecha,accion,estado FROM bitacora WHERE orden=? ORDER BY id", (orden,)):
            pendiente = r["estado"]=="PENDIENTE_DE_REVISION"
            registrar(r["fecha"], "Finanzas", r["accion"].capitalize()+" · "+r["estado"].replace("_"," ").lower().replace("revision","revisión"),
                      "alerta" if pendiente else "decision")
        return f"{fac['folio']} · S/ {fac['centavos']/100:.2f}" if fac else None


def seguimiento(clave, agentes, mapa, token):
    eventos, avisos = [], []

    def registrar(fecha, agente, texto, clase="normal"):
        instante = datetime.fromisoformat(fecha)
        hora = instante.replace(tzinfo=LIMA) if instante.tzinfo is None else instante.astimezone(LIMA)
        eventos.append(dict(fecha=hora.strftime("%d/%m/%Y" if len(fecha)==10 else "%d/%m/%Y %H:%M:%S"),
                            orden=hora.isoformat(timespec="microseconds"), agente=agente, texto=texto, clase=clase))

    with closing(abrir("comercial")) as db:
        casos = operaciones(db)
        opciones = [dict(clave=x["clave"], codigo=x["codigo"], oc=x["oc_ref"]) for x in casos]
        if not casos and not clave:
            return {"opciones":[]}
        p = next((x for x in casos if x["clave"]==clave),None) if clave else casos[0]
        if not p:
            return None
        comercial(db,p,registrar)
    orden = p["orden"]
    factura = None
    control = "Sin verificar"
    situacion = "Sin pedido" if not p["id"] else "Sin evidencia logística"
    siguiente = "Revisar el estado comercial y la referencia de la OC."
    if orden:
        try:
            guias, situacion = logistica(orden,token,registrar)
        except (OSError, ValueError, TypeError, KeyError):
            guias = None
            situacion = "Sin conexión"
            avisos.append("Historial de Logística no disponible.")
        try:
            factura = finanzas(orden,registrar)
        except sqlite3.Error:
            avisos.append("Finanzas no disponible.")
        if p["estado"]=="ACEPTADO_PARCIAL":
            siguiente = "Completar el saldo y verificar todas las guías."
        elif p["estado"]=="ACEPTADO" and guias is False:
            siguiente = ("Revisar disponibilidad con Mantenimiento y elegir una placa habilitada."
                         if situacion == "Despacho bloqueado" else "Verificar placa y registrar el despacho en Logística.")
        elif p["estado"]=="ACEPTADO" and guias:
            v = verificar_expediente(agentes,orden,mapa)["verificacion"]
            correcto = v["estado"]=="VERIFICADO"
            control = "Verificado" if correcto else "Revisión pendiente"
            siguiente = ("Factura registrada. Consultar cobros en Finanzas." if correcto and factura else v["siguiente"])
            registrar(v["verificado_en"], "Orquestador", "Verificación actual de pedido, cotización y guías · "+control,
                      "normal" if correcto else "alerta")
            avisos.extend(v["motivos"])
    elif not p["id"]:
        siguiente = "Supervisión debe revisar la discrepancia antes de crear el pedido."
    return dict(opciones=opciones, clave=p["clave"], codigo=p["codigo"], oc=p["oc_ref"],
                situacion=situacion, estado=p["estado"].replace("_"," ").capitalize(), factura=factura, control=control,
                siguiente=siguiente, avisos=avisos, eventos=sorted(eventos, key=lambda e:(e["orden"][:19], prioridad(e), e["orden"])))


def prioridad(evento):
    """Resolver empates de segundos sin atribuir horas inventadas."""
    if evento["texto"].startswith(("Aviso recibido","Saldo completo")):
        return 2
    if evento["agente"] == "Abastecimiento":
        return 1
    return {"Finanzas":3, "Orquestador":4, "Mantenimiento":1, "Logística":1}.get(evento["agente"],0)
