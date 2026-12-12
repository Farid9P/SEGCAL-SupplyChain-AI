"""Edición conversacional y confirmada de cotizaciones vigentes."""
import re
import unicodedata

from . import config, motor_reglas as mr


def _norm(texto):
    texto = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def preparar(conn, cliente_id, cotizacion_id):
    """Crea un borrador temporal solo si la cotización pertenece al cliente y sigue editable."""
    try:
        cotizacion_id = int(cotizacion_id)
    except (TypeError, ValueError):
        return None, "No encontré esa cotización."
    mr.refrescar_vencimientos(conn)
    cot = mr.obtener_cotizacion(conn, cotizacion_id, cliente_id)
    if not cot:
        return None, "No encontré esa cotización."
    if mr.pedido_de_cotizacion(conn, cotizacion_id, cliente_id):
        return None, f"La cotización {cot['codigo']} ya está vinculada a un pedido y no se puede modificar."
    if cot["estado"] != "VIGENTE":
        return None, f"La cotización {cot['codigo']} ya no está vigente."
    return {"cot_id": cotizacion_id, "codigo": cot["codigo"],
            "items": [{"sku": l["sku"], "cantidad": l["cantidad"]} for l in cot["lineas"]],
            "pendiente": None}, None


def _producto(conn, sku):
    fila = conn.execute("SELECT sku,descripcion,talla FROM productos WHERE sku=? AND activo=1", (sku,)).fetchone()
    return dict(fila) if fila else None


def _nombre(producto):
    return producto["descripcion"] + ("" if not producto["talla"] or producto["talla"] == "Única"
                                       else f" · {producto['talla']}")


def resumen(conn, editor):
    lineas = []
    for item in editor.get("items", [])[:8]:
        p = _producto(conn, item.get("sku", ""))
        if p:
            lineas.append(f"• {item['cantidad']} × {_nombre(p)} ({p['sku']})")
    return "\n".join(lineas) if lineas else "(sin productos)"


def _texto_producto(candidatos):
    return "\n".join(f"• {_nombre(p)} · {p['sku']}" for p in candidatos[:8])


def _resolver_productos(conn, termino):
    termino = (termino or "").strip(" ,.;:!?-")[:80]
    if not termino:
        return []
    filas = mr.listar_catalogo(conn, termino)
    buscado = _norm(termino)
    exacto = [p for p in filas if _norm(p.get("sku", "")) == buscado]
    if exacto:
        return exacto[:1]
    exacto_nombre = [p for p in filas if _norm(p.get("descripcion", "")) == buscado
                     or _norm(p.get("descripcion", "") + " " + p.get("talla", "")) == buscado]
    return (exacto_nombre or filas)[:8]


def _linea_objetivo(conn, items, texto, cantidad_anterior=None):
    n = _norm(texto)
    ordinal = re.search(r"\b(primer[oa]|segund[oa]|tercer[oa]|ultim[oa]|linea\s*([1-8]))\b", n)
    if ordinal:
        indice = {"primero": 0, "primera": 0, "segundo": 1, "segunda": 1,
                  "tercero": 2, "tercera": 2, "ultimo": len(items) - 1, "ultima": len(items) - 1}.get(ordinal.group(1))
        if indice is None:
            indice = int(ordinal.group(2)) - 1
        return ([items[indice]] if 0 <= indice < len(items) else []), bool(items)

    puntuadas = []
    ignorar = {"de", "del", "la", "el", "los", "las", "un", "una", "producto", "unidades", "unidad",
               "cantidad", "cotizacion", "cotizacion", "cambia", "cambiar", "quiero", "por", "en", "a", "eliminar",
               "quitar", "borra", "quita", "elimina", "modifica", "modificar", "reemplaza", "sustituye", "cambia", "me", "mi"}
    texto_tokens = set(re.findall(r"[a-z0-9]+", n)) - ignorar
    for item in items:
        p = _producto(conn, item.get("sku", ""))
        if not p:
            continue
        sku = _norm(p["sku"])
        nombre = _norm(p["descripcion"] + " " + p["talla"])
        if sku and sku in n:
            puntuadas.append((100, item))
            continue
        if len(nombre) > 3 and nombre in n:
            puntuadas.append((80, item))
            continue
        tokens = set(re.findall(r"[a-z0-9]+", _norm(p["descripcion"] + " " + p["talla"]))) - ignorar
        coincidencias = len(texto_tokens & tokens)
        if coincidencias:
            puntuadas.append((coincidencias, item))
    if puntuadas:
        mayor = max(p[0] for p in puntuadas)
        ganadoras = [i for s, i in puntuadas if s == mayor]
        return ganadoras, False
    if cantidad_anterior is not None:
        por_cantidad = [i for i in items if i["cantidad"] == cantidad_anterior]
        if por_cantidad:
            return por_cantidad, False
    return (items[:1], False) if len(items) == 1 else ([], len(items) > 1)


def _resumen_cambio(conn, editor, mensaje):
    return (f"{mensaje}\nAsí quedaría {editor['codigo']}:\n{resumen(conn, editor)}\n\n"
            "Puedes pedir otro cambio, guardar para crear una nueva versión o descartar. "
            "Al guardar, se usarán los precios vigentes del catálogo.")


def _aplicar_producto(conn, editor, sku):
    pendiente = editor.get("pendiente") or {}
    candidatos = pendiente.get("candidatos", [])
    if sku not in candidatos:
        return {"ok": False, "motivo": "PRODUCTO_NO_OFRECIDO", "mensaje": "Esa variante ya no está en las opciones. Vuelve a describir el producto."}
    if not _producto(conn, sku):
        return {"ok": False, "motivo": "PRODUCTO_NO_ENCONTRADO", "mensaje": "Ese producto ya no está disponible en el catálogo."}
    operacion = pendiente.get("operacion")
    cantidad = pendiente.get("cantidad")
    lineas = editor["items"]
    if operacion == "agregar":
        existente = next((i for i in lineas if i["sku"] == sku), None)
        if existente:
            if existente["cantidad"] + cantidad > config.LIMITE_CANTIDAD:
                return {"ok": False, "motivo": "CANTIDAD_INUSUAL",
                        "mensaje": f"La suma superaría {config.LIMITE_CANTIDAD} unidades y requiere revisión humana."}
            existente["cantidad"] += cantidad
        else:
            if len(lineas) >= 8:
                return {"ok": False, "motivo": "DEMASIADAS_LINEAS", "mensaje": "La cotización admite hasta 8 productos distintos."}
            lineas.append({"sku": sku, "cantidad": cantidad})
        mensaje = f"Agregué {cantidad} unidad(es) de {_nombre(_producto(conn, sku))}."
    elif operacion == "reemplazar":
        anterior = next((i for i in lineas if i["sku"] == pendiente.get("sku_anterior")), None)
        if not anterior:
            return {"ok": False, "motivo": "LINEA_NO_ENCONTRADA", "mensaje": "No encontré la línea que querías reemplazar."}
        if any(i["sku"] == sku and i is not anterior for i in lineas):
            return {"ok": False, "motivo": "PRODUCTO_REPETIDO", "mensaje": "Ese producto ya figura en la cotización. Indícame si quieres cambiar sus unidades o quitar la otra línea."}
        anterior["sku"] = sku
        if cantidad:
            anterior["cantidad"] = cantidad
        mensaje = f"Reemplacé la línea por {_nombre(_producto(conn, sku))}."
    else:
        return {"ok": False, "motivo": "CAMBIO_INVALIDO", "mensaje": "No pude aplicar ese cambio. Vuelve a indicarlo."}
    editor["pendiente"] = None
    return {"ok": True, "editor": editor, "mensaje": _resumen_cambio(conn, editor, mensaje)}


def _iniciar_seleccion(conn, editor, termino, operacion, cantidad=None, sku_anterior=None):
    candidatos = _resolver_productos(conn, termino)
    if not candidatos:
        return {"ok": False, "motivo": "PRODUCTO_NO_ENCONTRADO",
                "mensaje": f"No identifiqué «{termino}» en el catálogo. Prueba con el nombre, código y talla."}
    if len(candidatos) > 1:
        editor["pendiente"] = {"operacion": operacion, "cantidad": cantidad, "sku_anterior": sku_anterior,
                                "candidatos": [p["sku"] for p in candidatos]}
        return {"ok": True, "editor": editor, "estado": "EDITAR_ELEGIR_PRODUCTO",
                "botones": [(f"editor_sku:{p['sku']}", f"{_nombre(p)} · {p['sku']}") for p in candidatos],
                "mensaje": "Encontré varias variantes. Elige cuál quieres usar:\n" + _texto_producto(candidatos)}
    editor["pendiente"] = {"operacion": operacion, "cantidad": cantidad, "sku_anterior": sku_anterior,
                            "candidatos": [candidatos[0]["sku"]]}
    return _aplicar_producto(conn, editor, candidatos[0]["sku"])


def seleccionar_producto(conn, editor, sku):
    return _aplicar_producto(conn, editor, sku)


def aplicar(conn, editor, texto):
    """Interpreta un cambio acotado; nunca guarda la cotización directamente."""
    texto = " ".join((texto or "").split())[:300]
    n = _norm(texto)
    if not n:
        return {"ok": False, "motivo": "VACIO", "mensaje": "Escribe el cambio que quieres realizar."}

    pendiente = editor.get("pendiente") or {}
    if pendiente.get("espera_cantidad"):
        m = re.fullmatch(r"\s*(\d{1,6})\s*(?:u|und|unid|unidades?)?\s*", n)
        if not m or int(m.group(1)) < 1:
            return {"ok": False, "motivo": "CANTIDAD_INVALIDA", "mensaje": "Dime una cantidad entera mayor que cero."}
        cantidad = int(m.group(1))
        if cantidad > config.LIMITE_CANTIDAD:
            return {"ok": False, "motivo": "CANTIDAD_INUSUAL", "mensaje": f"Más de {config.LIMITE_CANTIDAD} unidades requiere revisión humana."}
        termino, operacion, sku_anterior = pendiente["termino"], pendiente["operacion"], pendiente.get("sku_anterior")
        editor["pendiente"] = None
        return _iniciar_seleccion(conn, editor, termino, operacion, cantidad, sku_anterior)

    reemplazo = re.search(r"\b(?:reemplaza|sustituye|cambia|cambiar|cambio)\s+(?:el\s+|la\s+|producto\s+)?(.+?)\s+(?:por|con)\s+(.+)$", n)
    if reemplazo and not re.search(r"\bde\s+\d+\s+(?:a|por)\s+\d+\b", n):
        viejo, nuevo = reemplazo.group(1), reemplazo.group(2)
        old, ambiguo = _linea_objetivo(conn, editor["items"], viejo)
        if ambiguo:
            return {"ok": False, "motivo": "LINEA_AMBIGUA", "mensaje": "¿Cuál producto de la cotización quieres reemplazar? Indica el nombre o código exacto."}
        if not old:
            return {"ok": False, "motivo": "LINEA_NO_ENCONTRADA", "mensaje": "No identifiqué qué producto quieres reemplazar. Indica su nombre o código."}
        qty = None
        mqty = re.match(r"^(\d{1,6})\s*(?:x\s*|unidades?\s+(?:de\s+)?|de\s+)?(.+)$", nuevo)
        mx = re.match(r"^(.+?)\s+x\s*(\d{1,6})$", nuevo)
        if mqty:
            qty, nuevo = int(mqty.group(1)), mqty.group(2)
        elif mx:
            nuevo, qty = mx.group(1), int(mx.group(2))
        if qty is not None and not 1 <= qty <= config.LIMITE_CANTIDAD:
            return {"ok": False, "motivo": "CANTIDAD_INVALIDA", "mensaje": f"La cantidad debe ser de 1 a {config.LIMITE_CANTIDAD}; las mayores requieren revisión."}
        return _iniciar_seleccion(conn, editor, nuevo, "reemplazar", qty or old[0]["cantidad"], old[0]["sku"])

    cantidad = re.search(r"\b(?:de\s*)?(\d{1,6})\s*(?:unidades?\s*)?(?:a|por)\s*(\d{1,6})\b", n)
    if cantidad and re.search(r"\b(cambia|cambiar|modifica|modificar|ajusta|ajustar|deja|dejar|pon|poner|en vez)\b", n):
        anterior, nueva = int(cantidad.group(1)), int(cantidad.group(2))
        if not 1 <= nueva <= config.LIMITE_CANTIDAD:
            return {"ok": False, "motivo": "CANTIDAD_INVALIDA", "mensaje": f"La cantidad debe ser de 1 a {config.LIMITE_CANTIDAD}; las mayores requieren revisión."}
        objetivos, ambiguo = _linea_objetivo(conn, editor["items"], n, anterior)
        if ambiguo:
            return {"ok": False, "motivo": "LINEA_AMBIGUA", "mensaje": f"¿De cuál producto cambio {anterior} a {nueva} unidades? Indica el nombre o código."}
        if not objetivos:
            return {"ok": False, "motivo": "LINEA_NO_ENCONTRADA", "mensaje": f"No encontré una línea de {anterior} unidades. Indica el producto que quieres cambiar."}
        objetivos[0]["cantidad"] = nueva
        p = _producto(conn, objetivos[0]["sku"])
        return {"ok": True, "editor": editor,
                "mensaje": _resumen_cambio(conn, editor, f"Cambié {anterior} a {nueva} unidad(es) de {_nombre(p)}.")}

    quitar = re.search(r"\b(?:quita(?:r)?|elimina(?:r)?|borra(?:r)?|retira(?:r)?|saca(?:r)?)(?:lo|la|los|las)?\b(?:\s+(?:el|la|los|las|producto|ese|esa))?\s*(.*)$", n)
    if quitar:
        objetivos, ambiguo = _linea_objetivo(conn, editor["items"], quitar.group(1))
        if ambiguo:
            return {"ok": False, "motivo": "LINEA_AMBIGUA", "mensaje": "¿Cuál producto quieres quitar? Escribe su nombre, talla o código."}
        if not objetivos:
            return {"ok": False, "motivo": "LINEA_NO_ENCONTRADA", "mensaje": "No identifiqué qué producto quieres quitar. Indica su nombre o código."}
        if len(editor["items"]) == 1:
            return {"ok": False, "motivo": "COTIZACION_VACIA", "mensaje": "La cotización no puede quedar vacía. Agrega o reemplaza un producto antes de quitar este último."}
        p = _producto(conn, objetivos[0]["sku"])
        editor["items"] = [i for i in editor["items"] if i["sku"] != objetivos[0]["sku"]]
        return {"ok": True, "editor": editor, "mensaje": _resumen_cambio(conn, editor, f"Quité {_nombre(p)}.")}

    agregar = re.search(r"\b(?:agrega|agregar|anade|anadir|incluye|incluir|incorpora|incorporar|suma|sumar)\b\s*(.*)$", n)
    if agregar:
        frase = agregar.group(1).strip(" ,.;:!?-")
        qty = None
        mqty = re.match(r"^(\d{1,6})\s*(?:x\s*|unidades?\s+(?:de\s+)?|de\s+)?(.+)$", frase)
        mx = re.match(r"^(.+?)\s+x\s*(\d{1,6})$", frase)
        if mqty:
            qty, frase = int(mqty.group(1)), mqty.group(2)
        elif mx:
            frase, qty = mx.group(1), int(mx.group(2))
        if qty is not None and not 1 <= qty <= config.LIMITE_CANTIDAD:
            return {"ok": False, "motivo": "CANTIDAD_INVALIDA", "mensaje": f"La cantidad debe ser de 1 a {config.LIMITE_CANTIDAD}; las mayores requieren revisión."}
        if qty is None:
            editor["pendiente"] = {"espera_cantidad": True, "operacion": "agregar", "termino": frase}
            return {"ok": True, "editor": editor, "mensaje": f"¿Cuántas unidades de «{frase}» agrego?"}
        return _iniciar_seleccion(conn, editor, frase, "agregar", qty)

    return {"ok": False, "motivo": "CAMBIO_NO_RECONOCIDO",
            "mensaje": "Puedo cambiar unidades, agregar un producto, reemplazar una línea o quitarla. "
                       "Ejemplos: «cambia de 5 a 4», «agrega 2 cascos blancos», «reemplaza las mangas por 3 chalecos» o «quita el casco»."}


def guardar(conn, cliente_id, editor, actor=None, ahora=None):
    if not editor or not editor.get("cot_id"):
        return {"ok": False, "motivo": "EDICION_NO_ENCONTRADA"}
    # El motor vuelve a comprobar estado, propietario, vigencia, líneas, topes y relación con pedido.
    return mr.editar_cotizacion(conn, cliente_id, editor["cot_id"], editor.get("items", []),
                                actor=actor, ahora=ahora)
