"""Reglas de negocio en código puro (sin IA y sin base de datos).

Todo lo que está aquí es predecible y explicable: estados, alertas, fecha límite,
saldo OC vs guía y revisión de datos de la guía.
"""
import re
from decimal import Decimal
import unicodedata
from datetime import date, timedelta

ESTADO_PENDIENTE = "Pendiente de despacho"
ESTADO_PARCIAL = "Despacho parcial"
ESTADO_COMPLETO = "Despachado completo"
ESTADO_VENCIDO = "Vencido sin despacho"
ESTADO_ENTREGADO = "Entregado"   # despacho completo + entrega efectiva confirmada por Logística
# Pedidos sin nada más que gestionar en despacho: no entran a la agenda, alertas, stock comprometido ni contingencia.
ESTADOS_CERRADOS = (ESTADO_COMPLETO, ESTADO_ENTREGADO)


# ---------------------------------------------------------------- utilidades
def normalizar(texto) -> str:
    t = unicodedata.normalize("NFKD", str(texto or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t).strip().upper()


def f(d) -> str:
    """Fecha en formato dd/mm/aaaa."""
    if d is None or d == "":
        return "—"
    if isinstance(d, str):
        try:
            d = date.fromisoformat(d[:10])
        except ValueError:
            return d
    return d.strftime("%d/%m/%Y")


def a_fecha(valor):
    if valor is None or valor == "":
        return None
    if isinstance(valor, date):
        return valor
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None


# ------------------------------------------------------------- ID de orden
_RE_OC = re.compile(r"(?<![A-Za-z])O\.?\s?C\.?\s*(?:N[°º.]*\s*)?[-:#]?\s*(\d{1,6})", re.IGNORECASE)


def numeros_oc(texto: str) -> list:
    """Todos los «OC ####» distintos de las observaciones de una guía (en orden)."""
    vistos = []
    for m in _RE_OC.finditer(texto or ""):
        if m.group(1) not in vistos:
            vistos.append(m.group(1))
    return vistos


def numero_oc(texto: str):
    """Primer número de «OC ####» de las observaciones (o None)."""
    lista = numeros_oc(texto)
    return lista[0] if lista else None


def construir_id_orden(numero, anio) -> str:
    """«OC 2393» + año 2026 -> 2026-002393 (llave común OC / guía / factura)."""
    return f"{int(anio)}-{int(str(numero).strip()):06d}"


# ---------------------------------------------------------- OC vs guía
def emparejar(id_producto, descripcion, candidatos):
    """Busca el artículo en una lista. Clave real: ID + descripción (los ID se repiten).

    Devuelve (candidato, exacto). Si la descripción difiere pero el ID es único
    entre los candidatos, lo empareja con exacto=False (la revisión lo marcará).
    """
    d = normalizar(descripcion)
    mismos = [c for c in candidatos if str(c["id_producto"]).strip() == str(id_producto).strip()]
    for c in mismos:
        if normalizar(c["descripcion"]) == d:
            return c, True
    if len(mismos) == 1:
        return mismos[0], False
    for c in candidatos:
        if normalizar(c["descripcion"]) == d:
            return c, True
    return None, False


def _lineas_iguales(filas, fila):
    d = normalizar(fila["descripcion"])
    return [x for x in filas if str(x["id_producto"]).strip() == str(fila["id_producto"]).strip()
            and normalizar(x["descripcion"]) == d]


def calcular_saldo(items_oc, items_guias):
    """Saldo pendiente por artículo = pedido - despachado.

    Devuelve (filas, sin_emparejar) donde sin_emparejar son artículos de guía que
    no están en la OC.
    """
    filas = [
        {
            "id_producto": i["id_producto"],
            "descripcion": i["descripcion"],
            "unidad": i.get("unidad"),
            "pedido": float(i["cantidad"]),
            "despachado": 0.0,
        }
        for i in items_oc
    ]
    sin_emparejar = []
    for g in items_guias:
        fila, _ = emparejar(g["id_producto"], g["descripcion"], filas)
        if fila is None:
            sin_emparejar.append(g)
            continue
        # Si la OC repite la misma línea (mismo ID y descripción), la guía se reparte en orden.
        iguales = _lineas_iguales(filas, fila)
        resto = float(g["cantidad"])
        for x in iguales:
            tomar = min(resto, max(x["pedido"] - x["despachado"], 0.0))
            x["despachado"] += tomar
            resto -= tomar
        if resto > 0:  # exceso: queda registrado en la última línea (la revisión de la guía lo marca)
            iguales[-1]["despachado"] += resto
    for fila in filas:
        fila["saldo"] = max(fila["pedido"] - fila["despachado"], 0.0)
    return filas, sin_emparejar


# ------------------------------------------------------ estado y alertas
def estado_pedido(hoy: date, fecha_vigente: date, n_guias: int, saldo_total: float) -> str:
    if n_guias > 0 and saldo_total <= 0:
        return ESTADO_COMPLETO
    if n_guias > 0:
        return ESTADO_PARCIAL
    if fecha_vigente is not None and hoy > fecha_vigente:
        return ESTADO_VENCIDO
    return ESTADO_PENDIENTE


def nivel_alerta(hoy: date, fecha_vigente: date, estado: str, dias_aviso: int = 2):
    """Aviso / Urgente / Vencido / Seguimiento (o None). Se calcula contra la fecha VIGENTE."""
    if estado in ESTADOS_CERRADOS or fecha_vigente is None:
        return None
    if estado == ESTADO_PARCIAL:
        return "Seguimiento"
    if estado == ESTADO_VENCIDO:
        return "Vencido"
    dias = (fecha_vigente - hoy).days
    if dias == 0:
        return "Urgente"
    if 0 < dias <= dias_aviso:
        return "Aviso"
    return None


# ------------------------------------------------------------- inventario
def estado_stock(actual, minimo) -> str:
    actual = float(actual or 0)
    if minimo is None:
        return "SIN MÍNIMO"
    if actual <= 0:
        return "SIN STOCK"
    if actual < float(minimo):
        return "REPONER"
    return "OK"


ORDEN_ESTADO_VISTA = {"SIN STOCK": 0, "BAJO STOCK": 1, "STOCK": 2}


def estado_vista_stock(actual, minimo, comprometido) -> str:
    """Estado para la vista «Stock», considerando la demanda (stock comprometido en pedidos abiertos).

    SIN STOCK  : no hay unidades, o lo disponible (stock - comprometido) es 0 o negativo.
    BAJO STOCK : el stock o lo disponible quedó por debajo del mínimo.
    STOCK      : en caso contrario."""
    actual = float(actual or 0)
    disponible = actual - float(comprometido or 0)
    if actual <= 0 or disponible <= 0:
        return "SIN STOCK"
    if minimo is not None and (actual < float(minimo) or disponible < float(minimo)):
        return "BAJO STOCK"
    return "STOCK"


# ------------------------------------------------------ fecha límite compra
def evaluar_compra(hoy: date, fecha_entrega: date, plazo_dias: int, disponible: float, cantidad: float):
    """fecha límite = fecha de entrega vigente - plazo del proveedor."""
    limite = fecha_entrega - timedelta(days=int(plazo_dias))
    llegada = hoy + timedelta(days=int(plazo_dias))
    if disponible >= cantidad:
        return {"resultado": "Hay stock", "fecha_limite": limite, "llegada_mas_temprana": None}
    if limite == hoy:
        res = "Pedir hoy"
    elif limite > hoy:
        res = f"Pedir antes del {f(limite)}"
    else:
        res = "Ya no llega a tiempo"
    return {"resultado": res, "fecha_limite": limite, "llegada_mas_temprana": llegada}


# ------------------------------------------------- revisión de la guía (F4)
def revisar_guia(guia: dict, oc: dict | None, ids_guias_existentes, guias_previas=None):
    """Compara una guía con su OC ANTES de guardarla. No corrige nada.

    guia: id_guia, id_orden, fecha_traslado, cliente_ruc, cliente_nombre, placa, conductor, items
    oc:   pedido con items, fecha_orden, fecha_vigente, cliente_ruc, cliente_nombre, guias (previas)
    Devuelve lista de {nivel: Error|Revisar|Informativo, control, detalle}.
    """
    obs = []

    def add(nivel, control, detalle):
        obs.append({"nivel": nivel, "control": control, "detalle": detalle})

    if str(guia.get("id_guia", "")) in set(ids_guias_existentes):
        add("Error", "Guía duplicada", f"La guía {guia.get('id_guia')} ya fue cargada.")
    if oc is None:
        add("Error", "Orden no encontrada",
            f"No se halló la OC «{guia.get('id_orden') or 'sin número en observaciones'}» en la base.")
        return obs

    # Saldo previo (sin contar esta guía)
    previas = [i for g in (oc.get("guias", []) if guias_previas is None else guias_previas) for i in g["items"]]
    saldo_prev, _ = calcular_saldo(oc["items"], previas)

    acumulado = {}
    items = guia.get("items")
    for it in items if isinstance(items, list) else []:
        try:
            cantidad = float(it["cantidad"])
            if not it["id_producto"] or not it["descripcion"] or not 0 < cantidad < 10**10:
                raise ValueError
        except (KeyError, ValueError, TypeError, OverflowError):
            add("Error", "Artículo incompleto", "Revisa el código, la descripción y la cantidad de la línea.")
            continue
        fila, exacto = emparejar(it["id_producto"], it["descripcion"], saldo_prev)
        etiqueta = f"{it['id_producto']} {it['descripcion']}"
        if fila is None:
            add("Error", "Artículo que no está en la OC", f"{etiqueta}: el cliente no lo pidió.")
            continue
        saldo_item = sum(x["saldo"] for x in _lineas_iguales(saldo_prev, fila))
        clave = (str(fila["id_producto"]).strip(), normalizar(fila["descripcion"]))
        acumulado[clave] = acumulado.get(clave, 0) + cantidad
        if acumulado[clave] > saldo_item + 1e-9:
            add("Error", "Cantidad mayor a la pedida",
                f"{etiqueta}: la guía acumula {acumulado[clave]:g} y el saldo de la OC es {saldo_item:g}.")
        if not exacto:
            add("Revisar", "Descripción distinta",
                f"{it['id_producto']}: guía «{it['descripcion']}» vs OC «{fila['descripcion']}».")

    ft = a_fecha(guia.get("fecha_traslado"))
    if ft:
        if oc.get("fecha_orden") and ft < oc["fecha_orden"]:
            add("Revisar", "Fecha de traslado",
                f"Traslado {f(ft)} es anterior a la fecha de la orden ({f(oc['fecha_orden'])}).")
        if oc.get("fecha_vigente") and ft > oc["fecha_vigente"]:
            add("Revisar", "Fecha de traslado",
                f"Traslado {f(ft)} es posterior a la fecha pactada ({f(oc['fecha_vigente'])}).")

    g_ruc, o_ruc = str(guia.get("cliente_ruc") or "").strip(), str(oc.get("cliente_ruc") or "").strip()
    if (g_ruc and o_ruc and g_ruc != o_ruc) or (
        not (g_ruc and o_ruc)
        and guia.get("cliente_nombre")
        and normalizar(guia["cliente_nombre"]) != normalizar(oc.get("cliente_nombre"))
    ):
        add("Revisar", "Cliente distinto",
            f"Guía: {guia.get('cliente_nombre') or g_ruc}; OC: {oc.get('cliente_nombre') or o_ruc}.")

    placa, cond = normalizar(guia.get("placa")), normalizar(guia.get("conductor"))
    existentes = guias_previas if guias_previas is not None else oc.get("guias", [])
    if placa and existentes and all(
        normalizar(g.get("placa")) == placa and normalizar(g.get("conductor")) == cond for g in existentes
    ):
        add("Informativo", "Placa y conductor repetidos",
            "Misma placa y conductor que las guías anteriores (puede ser normal con un solo transportista).")
    return obs


def situacion_despacho(por_despachar: bool, con_guia_pendiente: bool, estado: str) -> str:
    """Paso manual de Logística: Despachar (sin / con guía) -> Despachado."""
    if con_guia_pendiente:
        return "Despachar · guía de remisión generada"
    if por_despachar:
        return "Despachar · sin guía de remisión"
    return "Despachado" if estado in ESTADOS_CERRADOS else "—"


def validar_traslado(d: dict) -> list:
    """Datos mínimos para la guía. Devuelve la lista de problemas (vacía = correcto)."""
    def v(k):
        return str(d.get(k) or "").strip()

    errores = []
    modalidad = v("modalidad")
    if modalidad not in ("Privado", "Público"):
        errores.append("Elige la modalidad de transporte.")
    obligatorios = [("fecha_traslado", "Fecha de traslado"), ("motivo", "Motivo de traslado"),
                    ("cliente_nombre", "Cliente"), ("cliente_ruc", "RUC del cliente"), ("peso_bruto", "Peso bruto (kg)"),
                    ("punto_partida", "Punto de partida"), ("ubigeo_partida", "Ubigeo de partida"),
                    ("punto_llegada", "Punto de llegada"), ("ubigeo_llegada", "Ubigeo de llegada")]
    if modalidad == "Privado":
        obligatorios += [("placa", "Placa"), ("conductor", "Conductor"), ("conductor_dni", "DNI del conductor"),
                         ("licencia", "Licencia de conducir")]
    if modalidad == "Público":
        obligatorios += [("transportista_ruc", "RUC del transportista"), ("transportista_nombre", "Transportista")]
    faltan = [nombre for k, nombre in obligatorios if not v(k)]
    if faltan:
        errores.append("Faltan: " + ", ".join(faltan) + ".")
    for k, largo, nombre in (("cliente_ruc", 11, "El RUC del cliente"), ("transportista_ruc", 11, "El RUC del transportista"),
                             ("conductor_dni", 8, "El DNI"), ("ubigeo_partida", 6, "El ubigeo de partida"),
                             ("ubigeo_llegada", 6, "El ubigeo de llegada")):
        if v(k) and not re.fullmatch(rf"\d{{{largo}}}", v(k)):
            errores.append(f"{nombre} debe tener {largo} dígitos.")
    if v("peso_bruto"):
        try:
            ok = 0 < float(v("peso_bruto")) < float("inf")
        except ValueError:
            ok = False
        if not ok:
            errores.append("El peso bruto debe ser un número mayor que 0.")
    if v("fecha_traslado") and not a_fecha(v("fecha_traslado")):
        errores.append("La fecha de traslado no es válida.")
    return errores

def cantidad_despachable(saldo, disponible):
    return max(min(float(saldo or 0), float(disponible or 0)), 0)


def validar_despacho(items, saldos, disponibles):
    """Valida estrictamente cantidades contra saldo y stock disponible por clave."""
    acumuladas = {}
    for item in items:
        clave = (str(item.get("id_producto", "")).strip(), normalizar(item.get("descripcion")))
        cantidad = float(item.get("cantidad", 0) or 0)
        if cantidad <= 0:
            raise ValueError("La cantidad despachada debe ser mayor que cero.")
        acumuladas[clave] = acumuladas.get(clave, 0) + cantidad
        total = acumuladas[clave]
        if total > float(saldos.get(clave, 0) or 0):
            raise ValueError(f"La cantidad supera el saldo de {clave[0]} {item.get('descripcion')}.")
        if total > float(disponibles.get(clave, 0) or 0):
            raise ValueError(f"La cantidad supera el disponible de {clave[0]} {item.get('descripcion')}.")
    return True


# ---------------------------------------------------------------- utilidades
def cantidad_a_comprar(saldo, disponible, en_transito):
    """Cantidad pendiente de comprar, después de descontar disponible y tránsito."""
    return max(float(saldo or 0) - max(float(disponible or 0), 0) - float(en_transito or 0), 0)


def fecha_llegada_propuesta(hoy, plazo_dias, fecha_prometida_en_transito=None):
    """Fecha estimada: promesa del tránsito que cubre el faltante o plazo del proveedor."""
    if fecha_prometida_en_transito:
        return a_fecha(fecha_prometida_en_transito)
    return a_fecha(hoy) + timedelta(days=int(plazo_dias or 0))


def producto_exacto(id_producto, descripcion, candidatos):
    """Encuentra inventario por la clave completa (ID y descripción normalizada)."""
    id_buscado = str(id_producto or "").strip()
    descripcion_buscada = normalizar(descripcion)
    return next((c for c in candidatos
                 if str(c.get("id_producto", "")).strip() == id_buscado
                 and normalizar(c.get("descripcion")) == descripcion_buscada), None)


def abastecimiento_en_riesgo(riesgos, fecha_vigente, fecha_propuesta, llegadas_articulos=None):
    """Indica si la propuesta excede la entrega o hay saldo sin proveedor/inventario identificado."""
    vigente, propuesta = a_fecha(fecha_vigente), a_fecha(fecha_propuesta)
    if propuesta and vigente and propuesta > vigente:
        return True
    llegadas_articulos = llegadas_articulos or {}
    for r in riesgos:
        if r.get("resultado") not in ("Sin proveedor registrado", "Sin datos de inventario"):
            continue
        clave = (str(r.get("id_producto", "")).strip(), normalizar(r.get("descripcion")))
        llegada = a_fecha(llegadas_articulos.get(clave))
        if llegada is None or (vigente and llegada > vigente):
            return True
    return False


def texto_articulos_faltantes(articulos):
    """Formatea los faltantes del evento sin decimales innecesarios."""
    def cantidad(valor):
        return format(Decimal(str(valor or 0)).normalize(), "f")

    return ", ".join(
        f"{i['id_producto']} {i['descripcion']} ({cantidad(i['faltante'])}"
        + (f", llega {f(i['fecha_llegada'])}" if i.get("fecha_llegada") else "") + ")"
        for i in articulos
    ) or "ninguno"


def fecha_completa_abastecimiento(llegadas, articulos_sin_datos=0, articulos_sin_llegada=0):
    """Máxima llegada conocida; sin datos de inventario se omiten de la estimación."""
    if articulos_sin_llegada:
        return None
    fechas = [fecha for valor in llegadas if (fecha := a_fecha(valor)) is not None]
    return max(fechas) if fechas else None


def fecha_posterior_a_entrega(fecha_propuesta, fecha_entrega_vigente):
    """Indica si la fecha estimada completa supera la entrega vigente."""
    propuesta = a_fecha(fecha_propuesta)
    vigente = a_fecha(fecha_entrega_vigente)
    return bool(propuesta and vigente and propuesta > vigente)


# ------------------------------------------------- revisión de la guía (F4)
