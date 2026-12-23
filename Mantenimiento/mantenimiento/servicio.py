"""Reglas compartidas del inventario de activos y mantenimiento."""
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta

from .base import ahora, transaccion

ESTADOS = {
    "OPERATIVO": "Operativo", "RESTRINGIDO": "Disponibilidad parcial",
    "FUERA_SERVICIO": "Fuera de servicio", "EN_MANTENIMIENTO": "En mantenimiento",
    "BAJA": "Dado de baja", "PROGRAMADA": "Programada", "EN_CURSO": "En curso",
    "CERRADA": "Cerrada", "CANCELADA": "Cancelada",
}
TIPOS = {"VEHICULO": "Vehículo", "ESTANTERIA": "Estantería"}
MODALIDADES = {"PROPIO": "Propio", "TERCERO": "Tercerizado"}
SI_NO = {"SI": "Sí", "NO": "No"}
CODIGO = re.compile(r"[A-Z][A-Z0-9-]{1,23}")
FOLIO = re.compile(r"(PM|AV|OM)-(\d+)")
DIAS = ("lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo")


def normalizar(texto):
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower().strip()) if unicodedata.category(c) != "Mn")


class ErrorRegla(ValueError):
    """La operación no puede registrarse con los datos o el estado actual."""


def normalizar_placa(texto):
    texto = texto.strip()
    if re.fullmatch(r"[A-Za-z0-9 -]{3,40}", texto):
        placa = texto.replace("-", "").replace(" ", "").upper()
        if 3 <= len(placa) <= 16:
            return placa
    raise ErrorRegla("Indica una placa de 3 a 16 letras o números. Puedes usar espacios y guiones.")


@dataclass(frozen=True)
class Campo:
    clave: str
    etiqueta: str
    clase: str = "texto"
    opciones: dict | None = None
    opcional: bool = False


ACTIVO = Campo("activo", "Código del activo")
NIVEL = Campo("nivel", "Nivel afectado de la estantería", opcional=True)
PERSONA = Campo("responsable", "Responsable")
MOTIVO = Campo("motivo", "Motivo", "largo")
PLAN = Campo("plan", "Código del plan")
AVERIA = Campo("averia", "Código de la avería")
ORDEN = Campo("orden", "Código de la orden")
PROGRAMADA = Campo("programada", "Fecha programada", "fecha")
ESTIMADA = Campo("estimada", "Fecha estimada de regreso", "fecha", opcional=True)
TAREA = Campo("tarea", "Trabajo o revisión", "largo")
DATOS_ACTIVO = (Campo("nombre", "Nombre del activo"), Campo("identificacion", "Placa, serie o identificación"),
               Campo("ubicacion", "Ubicación"), Campo("modalidad", "Modalidad", "opciones", MODALIDADES), PERSONA,
               Campo("placa", "Placa para Logística (vehículos)", "placa", opcional=True))
DATOS_PLAN = (TAREA, Campo("frecuencia", "Frecuencia en días", "entero"),
              Campo("proxima", "Próxima revisión", "fecha"), PERSONA)
ACCIONES = {
    "alta": ("Dar de alta un activo", (Campo("codigo", "Código nuevo"), Campo("tipo", "Tipo de activo", "opciones", TIPOS), *DATOS_ACTIVO)),
    "editar_activo": ("Editar activo", (ACTIVO, *DATOS_ACTIVO)),
    "baja": ("Dar de baja", (ACTIVO, MOTIVO, PERSONA)),
    "nivel": ("Registrar o ajustar nivel", (ACTIVO, Campo("nivel", "Código del nivel"),
                                             Campo("posiciones", "Número de posiciones", "entero"), PERSONA)),
    "plan": ("Crear plan preventivo", (ACTIVO, NIVEL, *DATOS_PLAN)),
    "editar_plan": ("Editar plan preventivo", (PLAN, *DATOS_PLAN)),
    "estado_plan": ("Habilitar o pausar plan", (PLAN, Campo("habilitar", "¿Habilitar el plan?", "opciones", SI_NO), PERSONA)),
    "averia": ("Reportar avería", (ACTIVO, NIVEL, Campo("descripcion", "Descripción de la avería", "largo"),
                                    Campo("afecta", "¿Reduce la disponibilidad?", "opciones", SI_NO), PERSONA)),
    "correctivo": ("Programar orden correctiva", (AVERIA, TAREA, PROGRAMADA, ESTIMADA, PERSONA)),
    "preventivo": ("Programar orden preventiva", (PLAN, PROGRAMADA, ESTIMADA, PERSONA)),
    "reprogramar": ("Reprogramar orden", (ORDEN, PROGRAMADA, ESTIMADA, MOTIVO, PERSONA)),
    "iniciar": ("Iniciar trabajo", (ORDEN, PERSONA)),
    "cerrar": ("Cerrar orden y confirmar liberación", (ORDEN, Campo("trabajo", "Trabajo realizado", "largo"),
              Campo("resultado", "Resultado de la revisión", "largo"),
              Campo("retorno", "Fecha real de retorno", "fecha"), PERSONA)),
    "cancelar": ("Cancelar orden programada", (ORDEN, MOTIVO, PERSONA)),
}


def fecha_desde_texto(texto):
    hoy = ahora().date()
    limpio = normalizar(texto)
    if limpio in ("hoy", "manana"):
        return hoy + timedelta(days=limpio == "manana")
    limpio = limpio.removeprefix("el ")
    if limpio in DIAS:
        return hoy + timedelta(days=(DIAS.index(limpio) - hoy.weekday()) % 7)
    try:
        if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", limpio):
            dia, mes, anio = map(int, limpio.split("/"))
            return date(anio, mes, dia)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", limpio):
            return date.fromisoformat(limpio)
    except ValueError:
        pass
    raise ErrorRegla("Indica una fecha válida, por ejemplo AAAA-MM-DD.")


def validar_campo(campo, entrada):
    entrada = str(entrada or "").strip()
    if not entrada and campo.opcional:
        return None
    if not entrada:
        raise ErrorRegla(f"Completa «{campo.etiqueta}».")
    if campo.clase == "opciones":
        dado = normalizar(entrada)
        for clave, etiqueta in campo.opciones.items():
            if dado in (normalizar(clave), normalizar(etiqueta)):
                return clave
        raise ErrorRegla("Elige una de estas opciones: " + ", ".join(campo.opciones.values()) + ".")
    if campo.clase == "fecha":
        return fecha_desde_texto(entrada).isoformat()
    if campo.clase == "placa":
        return normalizar_placa(entrada)
    if campo.clase == "entero":
        if not re.fullmatch(r"[0-9]{1,4}", entrada) or not 1 <= int(entrada) <= 3650:
            raise ErrorRegla(f"«{campo.etiqueta}» debe ser un entero entre 1 y 3650.")
        return int(entrada)
    if len(entrada) > (900 if campo.clase == "largo" else 120):
        raise ErrorRegla(f"El texto de «{campo.etiqueta}» es demasiado largo.")
    return entrada


class Servicio:
    def __init__(self, conexion, estanterias):
        self.db = conexion
        self.estanterias = estanterias

    def aplicar(self, accion, datos):
        if accion not in ACCIONES:
            raise ErrorRegla("La acción no existe.")
        limpios = {campo.clave: validar_campo(campo, datos.get(campo.clave)) for campo in ACCIONES[accion][1]}
        # En el modo transporte el nivel queda fuera de los formularios de trabajo.
        if not self.estanterias and limpios.get("nivel"):
            raise ErrorRegla("La gestión de estanterías está desactivada.")
        operaciones = {
            "alta": self._alta, "editar_activo": self._editar_activo, "baja": self._baja, "nivel": self._nivel,
            "plan": self._plan, "editar_plan": self._editar_plan, "estado_plan": self._estado_plan,
            "averia": self._averia, "correctivo": self._orden, "preventivo": self._orden,
            "reprogramar": self._reprogramar, "iniciar": self._iniciar,
            "cerrar": self._cerrar, "cancelar": self._cancelar,
        }
        try:
            with transaccion(self.db):
                return operaciones[accion](limpios)
        except sqlite3.IntegrityError as error:
            raise ErrorRegla("La operación entra en conflicto con un registro existente.") from error

    def _visible(self, activo):
        if not self.estanterias and activo["tipo"] == "ESTANTERIA":
            raise ErrorRegla("La gestión de estanterías está desactivada.")
        return activo

    def activo(self, codigo, en_uso=False):
        fila = self.db.execute("SELECT * FROM activos WHERE codigo=?", (codigo.strip(),)).fetchone()
        if not fila:
            raise ErrorRegla("No encontré ese activo. Indica su código.")
        activo = self._visible(dict(fila))
        if en_uso and activo["fecha_baja"]:
            raise ErrorRegla("El activo ya está dado de baja.")
        return activo

    def _por_id(self, activo_id):
        return self._visible(dict(self.db.execute("SELECT * FROM activos WHERE id=?", (activo_id,)).fetchone()))

    def _nivel_validado(self, activo, nivel):
        if not nivel:
            return None
        fila = self.db.execute("SELECT codigo FROM niveles WHERE activo_id=? AND codigo=?",
                               (activo["id"], nivel)).fetchone()
        if not fila:
            raise ErrorRegla("Ese nivel no pertenece al activo. Revisa su ficha o deja el campo vacío para todo el activo.")
        return fila["codigo"]

    def _referencia(self, codigo, prefijo):
        patron = FOLIO.fullmatch(codigo.strip().upper())
        if not patron or patron[1] != prefijo or len(patron[2]) > 9:
            raise ErrorRegla(f"Indica un código válido de tipo {prefijo}, por ejemplo {prefijo}-0001.")
        tablas = {"PM": "planes", "AV": "averias", "OM": "ordenes"}
        fila = self.db.execute(f"SELECT * FROM {tablas[prefijo]} WHERE id=?", (int(patron[2]),)).fetchone()
        if not fila:
            raise ErrorRegla("No encontré ese registro.")
        activo = self._por_id(fila["activo_id"])
        doc = dict(fila) | {"codigo": f"{prefijo}-{fila['id']:04d}", "activo": activo}
        return doc

    def documento(self, codigo):
        codigo = codigo.strip().upper()
        match = FOLIO.fullmatch(codigo)
        if match:
            return match[1], self._referencia(codigo, match[1])
        return "ACTIVO", self.activo(codigo)

    def niveles(self, activo_id):
        return [dict(f) for f in self.db.execute("SELECT * FROM niveles WHERE activo_id=? ORDER BY codigo",
                                                 (activo_id,))]

    def disponibilidad(self, activo):
        niveles = self.niveles(activo["id"]) if activo["tipo"] == "ESTANTERIA" else []
        defectos = [f["nivel"] for f in self.db.execute(
            "SELECT nivel FROM averias WHERE activo_id=? AND afecta=1 AND resuelta_en IS NULL", (activo["id"],))]
        trabajos = [f["nivel"] for f in self.db.execute(
            "SELECT nivel FROM ordenes WHERE activo_id=? AND estado='EN_CURSO'", (activo["id"],))]
        restricciones = set(defectos + trabajos)
        completo = None in restricciones or bool(activo["fecha_baja"])
        for nivel in niveles:
            nivel["bloqueado"] = completo or nivel["codigo"] in restricciones
        capacidad = sum(n["posiciones"] for n in niveles)
        habilitadas = sum(n["posiciones"] for n in niveles if not n["bloqueado"])
        if activo["fecha_baja"]:
            estado = "BAJA"
        elif completo or (capacidad and not habilitadas and restricciones):
            estado = "EN_MANTENIMIENTO" if trabajos else "FUERA_SERVICIO"
        elif restricciones:
            estado = "RESTRINGIDO"
        else:
            estado = "OPERATIVO"
        return {"estado": estado, "niveles": niveles, "capacidad": capacidad if activo["tipo"] == "ESTANTERIA" else None,
                "habilitadas": habilitadas if activo["tipo"] == "ESTANTERIA" else None}

    def vehiculos_logistica(self):
        return [self._vehiculo_logistica(fila) for fila in self.db.execute(
            "SELECT * FROM activos WHERE tipo='VEHICULO' AND placa IS NOT NULL ORDER BY codigo")]

    def vehiculo_por_placa(self, placa):
        fila = self.db.execute("SELECT * FROM activos WHERE tipo='VEHICULO' AND placa=?",
                               (normalizar_placa(placa),)).fetchone()
        return self._vehiculo_logistica(fila) if fila else None

    def _vehiculo_logistica(self, fila):
        estado = self.disponibilidad(fila)["estado"]
        retorno = None
        if estado in ("FUERA_SERVICIO", "EN_MANTENIMIENTO"):
            fechas = [f["estimada"] for f in self.db.execute("""
                SELECT estimada FROM ordenes WHERE activo_id=? AND estado='EN_CURSO'
                UNION ALL
                SELECT o.estimada FROM averias a LEFT JOIN ordenes o
                    ON o.averia_id=a.id AND o.estado IN ('PROGRAMADA','EN_CURSO')
                WHERE a.activo_id=? AND a.afecta=1 AND a.resuelta_en IS NULL
            """, (fila["id"], fila["id"]))]
            if fechas and all(fechas):
                retorno = max(fechas)
        return {"codigo": fila["codigo"], "placa": fila["placa"], "nombre": fila["nombre"],
                "modalidad": fila["modalidad"], "estado": estado, "disponible": estado == "OPERATIVO",
                "retorno_estimado": retorno}

    def avisos_vehiculos(self, despues_de, limite):
        filas = self.db.execute("SELECT * FROM avisos_vehiculos WHERE id>? ORDER BY id LIMIT ?",
                                (despues_de, limite + 1)).fetchall()
        avisos = [dict(fila) | {"disponible": fila["estado"] == "OPERATIVO"} for fila in filas[:limite]]
        return {"avisos": avisos, "siguiente_cursor": avisos[-1]["id"] if avisos else despues_de,
                "hay_mas": len(filas) > limite}

    def activos(self, incluir_bajas=False):
        filas = self.db.execute("SELECT * FROM activos WHERE (? OR tipo='VEHICULO') AND (? OR fecha_baja IS NULL)"
                                " ORDER BY tipo DESC,codigo", (self.estanterias, incluir_bajas)).fetchall()
        return [dict(fila) | self.disponibilidad(fila) for fila in filas]

    def registros(self, prefijo, activo_id=None, abiertos=False):
        tablas = {"PM": "planes", "AV": "averias", "OM": "ordenes"}
        filtro = {"PM": "r.habilitado=1", "AV": "r.resuelta_en IS NULL",
                  "OM": "r.estado IN ('PROGRAMADA','EN_CURSO')"}[prefijo]
        sql = f"""SELECT r.*,a.codigo AS activo_codigo,a.nombre AS activo_nombre,a.fecha_baja
                  FROM {tablas[prefijo]} r JOIN activos a ON a.id=r.activo_id
                  WHERE (? OR a.tipo='VEHICULO') AND (? IS NULL OR a.id=?)"""
        if abiertos:
            sql += f" AND a.fecha_baja IS NULL AND {filtro}"
        orden = {"PM": "r.proxima,r.id", "AV": "r.fecha DESC,r.id DESC", "OM": "r.programada,r.id"}[prefijo]
        return [dict(fila) | {"codigo": f"{prefijo}-{fila['id']:04d}"}
                for fila in self.db.execute(sql + " ORDER BY " + orden, (self.estanterias, activo_id, activo_id))]

    def historial(self, activo_id=None):
        return [dict(fila) for fila in self.db.execute("""
            SELECT h.*,a.codigo AS activo_codigo,a.nombre AS activo_nombre FROM historial h
            JOIN activos a ON a.id=h.activo_id WHERE (? OR a.tipo='VEHICULO') AND (? IS NULL OR a.id=?)
            ORDER BY h.id DESC
        """, (self.estanterias, activo_id, activo_id))]

    def _anotar(self, activo, anterior, evento, referencia, responsable, motivo):
        ficha = self.activo(activo["codigo"])
        nuevo = self.disponibilidad(ficha)
        fecha = ahora().isoformat(timespec="seconds")
        self.db.execute("""INSERT INTO historial(activo_id,fecha,evento,referencia,anterior,nuevo,anteriores,
                        habilitadas,responsable,motivo) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (activo["id"], fecha, evento, referencia, anterior["estado"],
                         nuevo["estado"], anterior["habilitadas"], nuevo["habilitadas"], responsable, motivo))
        if ficha["tipo"] != "VEHICULO" or not ficha["placa"]:
            return
        era_operativo = anterior["estado"] == "OPERATIVO"
        es_operativo = nuevo["estado"] == "OPERATIVO"
        if activo["placa"] != ficha["placa"]:
            tipo = "vehiculo_placa_actualizada"
            placa_anterior = activo["placa"]
        elif anterior["estado"] and era_operativo != es_operativo:
            tipo = "vehiculo_operativo" if es_operativo else "vehiculo_no_disponible"
            placa_anterior = None
        else:
            return
        self.db.execute("""INSERT INTO avisos_vehiculos(tipo,codigo,placa,placa_anterior,estado,referencia,fecha)
                           VALUES (?,?,?,?,?,?,?)""",
                        (tipo, ficha["codigo"], ficha["placa"], placa_anterior, nuevo["estado"], referencia, fecha))

    def _placa_activo(self, placa, tipo, activo_id=0):
        if placa and tipo != "VEHICULO":
            raise ErrorRegla("La placa para Logística corresponde a un vehículo.")
        if placa and self.db.execute("SELECT 1 FROM activos WHERE placa=? AND id<>?", (placa, activo_id)).fetchone():
            raise ErrorRegla("Esa placa ya identifica a otro vehículo.")
        return placa

    def _alta(self, d):
        codigo = d["codigo"].upper()
        if not CODIGO.fullmatch(codigo) or FOLIO.fullmatch(codigo):
            raise ErrorRegla("Usa un código de activo como TR-02 o EST-02.")
        self._visible(d)
        if self.db.execute("SELECT 1 FROM activos WHERE codigo=?", (codigo,)).fetchone():
            raise ErrorRegla("Ese código ya identifica a un activo.")
        placa = self._placa_activo(d["placa"], d["tipo"])
        self.db.execute("""INSERT INTO activos(codigo,nombre,tipo,identificacion,ubicacion,modalidad,responsable,fecha_alta,placa)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                        (codigo, d["nombre"], d["tipo"], d["identificacion"], d["ubicacion"],
                         d["modalidad"], d["responsable"], ahora().date().isoformat(), placa))
        self._anotar(self.activo(codigo), {"estado": "", "habilitadas": None}, "Alta", codigo, d["responsable"], d["nombre"])
        return codigo, "Activo registrado."

    def _editar_activo(self, d):
        activo = self.activo(d["activo"], en_uso=True)
        anterior = self.disponibilidad(activo)
        placa = self._placa_activo(d["placa"] or activo["placa"], activo["tipo"], activo["id"])
        self.db.execute("""UPDATE activos SET nombre=?,identificacion=?,ubicacion=?,modalidad=?,responsable=?,placa=?
                       WHERE id=?""", (d["nombre"], d["identificacion"], d["ubicacion"], d["modalidad"],
                                        d["responsable"], placa, activo["id"]))
        self._anotar(activo, anterior, "Ficha actualizada", activo["codigo"], d["responsable"], d["nombre"])
        return activo["codigo"], "Ficha actualizada."

    def _baja(self, d):
        activo = self.activo(d["activo"], en_uso=True)
        anterior = self.disponibilidad(activo)
        self.db.execute("UPDATE activos SET fecha_baja=?,motivo_baja=?,responsable_baja=? WHERE id=?",
                        (ahora().date().isoformat(), d["motivo"], d["responsable"], activo["id"]))
        self._anotar(activo, anterior, "Baja", activo["codigo"], d["responsable"], d["motivo"])
        return activo["codigo"], "El activo quedó dado de baja. Su historial sigue disponible."

    def _nivel(self, d):
        activo = self.activo(d["activo"], en_uso=True)
        if activo["tipo"] != "ESTANTERIA":
            raise ErrorRegla("Los niveles pertenecen a estanterías.")
        codigo = d["nivel"].strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,15}", codigo):
            raise ErrorRegla("Usa un código de nivel como N1.")
        anterior = self.disponibilidad(activo)
        self.db.execute("""INSERT INTO niveles VALUES (?,?,?) ON CONFLICT(activo_id,codigo)
                        DO UPDATE SET posiciones=excluded.posiciones""", (activo["id"], codigo, d["posiciones"]))
        self._anotar(activo, anterior, "Nivel de estantería", activo["codigo"], d["responsable"],
                     f"{codigo} · {d['posiciones']} posiciones.")
        return activo["codigo"], f"Nivel {codigo} guardado."

    def _plan(self, d):
        activo = self.activo(d["activo"], en_uso=True)
        nivel = self._nivel_validado(activo, d["nivel"])
        fila = self.db.execute("""INSERT INTO planes(activo_id,nivel,tarea,frecuencia,proxima,responsable)
                                  VALUES (?,?,?,?,?,?)""", (activo["id"], nivel, d["tarea"], d["frecuencia"],
                                                            d["proxima"], d["responsable"]))
        folio = f"PM-{fila.lastrowid:04d}"
        self._anotar(activo, self.disponibilidad(activo), "Plan preventivo creado", folio, d["responsable"], d["tarea"])
        return folio, "Plan preventivo registrado."

    def _editar_plan(self, d):
        plan = self._referencia(d["plan"], "PM")
        activo = self.activo(plan["activo"]["codigo"], en_uso=True)
        self.db.execute("UPDATE planes SET tarea=?,frecuencia=?,proxima=?,responsable=? WHERE id=?",
                        (d["tarea"], d["frecuencia"], d["proxima"], d["responsable"], plan["id"]))
        self._anotar(activo, self.disponibilidad(activo), "Plan actualizado", plan["codigo"], d["responsable"], d["tarea"])
        return plan["codigo"], "Plan actualizado."

    def _estado_plan(self, d):
        plan = self._referencia(d["plan"], "PM")
        activo = self.activo(plan["activo"]["codigo"], en_uso=True)
        habilitado = d["habilitar"] == "SI"
        self.db.execute("UPDATE planes SET habilitado=? WHERE id=?", (habilitado, plan["id"]))
        evento = "Plan habilitado" if habilitado else "Plan en pausa"
        self._anotar(activo, self.disponibilidad(activo), evento, plan["codigo"], d["responsable"], plan["tarea"])
        return plan["codigo"], evento + "."

    def _averia(self, d):
        activo = self.activo(d["activo"], en_uso=True)
        nivel = self._nivel_validado(activo, d["nivel"])
        anterior = self.disponibilidad(activo)
        resultado = self.db.execute("""INSERT INTO averias(activo_id,nivel,descripcion,fecha,responsable,afecta)
                                       VALUES (?,?,?,?,?,?)""", (activo["id"], nivel, d["descripcion"],
                                                                 ahora().isoformat(timespec="seconds"),
                                                                 d["responsable"], d["afecta"] == "SI"))
        folio = f"AV-{resultado.lastrowid:04d}"
        self._anotar(activo, anterior, "Avería reportada", folio, d["responsable"], d["descripcion"])
        return folio, "Avería registrada."

    def _fechas_orden(self, d, en_curso=False):
        if not en_curso and d["programada"] < ahora().date().isoformat():
            raise ErrorRegla("La fecha programada debe ser hoy o posterior.")
        if d["estimada"] and d["estimada"] < max(d["programada"], ahora().date().isoformat()):
            raise ErrorRegla("El regreso estimado debe ser posterior o igual a la fecha programada y a hoy.")

    def _orden(self, d):
        preventiva = "plan" in d
        original = self._referencia(d["plan"] if preventiva else d["averia"], "PM" if preventiva else "AV")
        activo = self.activo(original["activo"]["codigo"], en_uso=True)
        if preventiva and not original["habilitado"]:
            raise ErrorRegla("Habilita el plan antes de programar una orden.")
        if not preventiva and original["resuelta_en"]:
            raise ErrorRegla("La avería ya está resuelta.")
        self._fechas_orden(d)
        campo = "plan_id" if preventiva else "averia_id"
        if self.db.execute(f"SELECT 1 FROM ordenes WHERE {campo}=? AND estado IN ('PROGRAMADA','EN_CURSO')",
                           (original["id"],)).fetchone():
            raise ErrorRegla("Ya hay una orden abierta para este registro.")
        tarea = original["tarea"] if preventiva else d["tarea"]
        resultado = self.db.execute(f"""INSERT INTO ordenes(activo_id,nivel,{campo},tarea,responsable,programada,estimada)
                                        VALUES (?,?,?,?,?,?,?)""", (activo["id"], original["nivel"], original["id"],
                                                                  tarea, d["responsable"], d["programada"], d["estimada"]))
        folio = f"OM-{resultado.lastrowid:04d}"
        self._anotar(activo, self.disponibilidad(activo), "Orden programada", folio, d["responsable"], tarea)
        return folio, "Orden programada."

    def _orden_editable(self, d, estados):
        orden = self._referencia(d["orden"], "OM")
        activo = self.activo(orden["activo"]["codigo"], en_uso=True)
        if orden["estado"] not in estados:
            raise ErrorRegla(f"La orden está {ESTADOS[orden['estado']].lower()}. Revisa las acciones de su ficha.")
        return orden, activo, self.disponibilidad(activo)

    def _reprogramar(self, d):
        orden, activo, anterior = self._orden_editable(d, ("PROGRAMADA", "EN_CURSO"))
        if orden["estado"] == "EN_CURSO" and d["programada"] != orden["programada"]:
            raise ErrorRegla("Conserva la fecha programada de un trabajo iniciado y ajusta la fecha estimada de regreso.")
        self._fechas_orden(d, en_curso=orden["estado"] == "EN_CURSO")
        self.db.execute("UPDATE ordenes SET programada=?,estimada=? WHERE id=?",
                        (d["programada"], d["estimada"], orden["id"]))
        self._anotar(activo, anterior, "Orden reprogramada", orden["codigo"], d["responsable"],
                     f"{d['motivo']} · Programa: {d['programada']} · Retorno: {d['estimada'] or 'por definir'}.")
        return orden["codigo"], "Fechas actualizadas."

    def _iniciar(self, d):
        orden, activo, anterior = self._orden_editable(d, ("PROGRAMADA",))
        self.db.execute("UPDATE ordenes SET estado='EN_CURSO',inicio=? WHERE id=?",
                        (ahora().isoformat(timespec="seconds"), orden["id"]))
        self._anotar(activo, anterior, "Trabajo iniciado", orden["codigo"], d["responsable"], orden["tarea"])
        return orden["codigo"], "Orden en curso. Se actualizó la disponibilidad."

    def _cerrar(self, d):
        orden, activo, anterior = self._orden_editable(d, ("EN_CURSO",))
        if not orden["inicio"][:10] <= d["retorno"] <= ahora().date().isoformat():
            raise ErrorRegla("La fecha real de retorno debe estar entre el inicio del trabajo y hoy.")
        self.db.execute("""UPDATE ordenes SET estado='CERRADA',retorno=?,trabajo=?,resultado=?,liberado_por=? WHERE id=?""",
                        (d["retorno"], d["trabajo"], d["resultado"], d["responsable"], orden["id"]))
        if orden["averia_id"]:
            self.db.execute("UPDATE averias SET resuelta_en=? WHERE id=?", (d["retorno"], orden["averia_id"]))
        else:
            frecuencia = self.db.execute("SELECT frecuencia FROM planes WHERE id=?", (orden["plan_id"],)).fetchone()[0]
            proxima = date.fromisoformat(d["retorno"]) + timedelta(days=frecuencia)
            self.db.execute("UPDATE planes SET proxima=? WHERE id=?", (proxima.isoformat(), orden["plan_id"]))
        self._anotar(activo, anterior, "Liberación confirmada", orden["codigo"], d["responsable"], d["resultado"])
        return orden["codigo"], "Orden cerrada y liberación del alcance registrada."

    def _cancelar(self, d):
        orden, activo, anterior = self._orden_editable(d, ("PROGRAMADA",))
        self.db.execute("UPDATE ordenes SET estado='CANCELADA',motivo_cancelacion=? WHERE id=?",
                        (d["motivo"], orden["id"]))
        self._anotar(activo, anterior, "Orden cancelada", orden["codigo"], d["responsable"], d["motivo"])
        return orden["codigo"], "Orden programada cancelada."
