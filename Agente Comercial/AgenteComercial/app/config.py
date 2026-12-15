"""Parámetros del agente. Todo supuesto de negocio vive aquí, a la vista."""
import os
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def _cargar_env():
    """Lector mínimo de .env (evita depender de python-dotenv)."""
    archivo = RAIZ / ".env"
    if not archivo.exists():
        return
    for linea in archivo.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        os.environ.setdefault(clave.strip(), valor.strip().strip('"').strip("'"))


_cargar_env()

DB_PATH = Path(os.environ.get("DB_PATH", str(RAIZ / "data" / "agente.db")))
if not DB_PATH.is_absolute():
    DB_PATH = RAIZ / DB_PATH
DB_PATH = str(DB_PATH)
MODO_DATOS = os.environ.get("MODO_DATOS", "demo").strip().lower()  # "demo" | "empresa"
CATALOGO_EMPRESA_PATH = Path(os.environ.get(
    "CATALOGO_EMPRESA_PATH", str(RAIZ / "data" / "catalogo_empresa.csv")))
if not CATALOGO_EMPRESA_PATH.is_absolute():
    CATALOGO_EMPRESA_PATH = RAIZ / CATALOGO_EMPRESA_PATH
SIE_ORQUESTADOR_URL = os.environ.get("SIE_ORQUESTADOR_URL", "").strip().rstrip("/")
SIE_ORQUESTADOR_TIMEOUT = float(os.environ.get("SIE_ORQUESTADOR_TIMEOUT", "2"))
SIE_ORQUESTADOR_API_KEY = os.environ.get("SIE_ORQUESTADOR_API_KEY", "")
SIE_LOGISTICA_URL = os.environ.get("SIE_LOGISTICA_URL", "").strip().rstrip("/")
SIE_LOGISTICA_TIMEOUT = float(os.environ.get("SIE_LOGISTICA_TIMEOUT", "2"))
SIE_LOGISTICA_MAPA_PATH = os.environ.get("SIE_LOGISTICA_MAPA_PATH", "data/mapa_productos_logistica.csv")
SIE_LOGISTICA_API_KEY = os.environ.get("SIE_LOGISTICA_API_KEY", "").strip()
SIE_LOGISTICA_CACHE_SEGUNDOS = int(os.environ.get("SIE_LOGISTICA_CACHE_SEGUNDOS", "120"))
SIE_FALLBACK_SINTETICO = os.environ.get("SIE_FALLBACK_SINTETICO", "false").strip().lower() in ("1", "true", "si", "sí", "on")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
MODO_IA = os.environ.get("MODO_IA", "auto").strip().lower()  # auto/openai usan la clave disponible; reglas conserva el modo guiado.
OPENAI_CHAT_MODEL = os.environ.get("OPENAI_CHAT_MODEL", "").strip() or "gpt-4.1-mini"
OPENAI_TIMEOUT = float(os.environ.get("OPENAI_TIMEOUT", "15"))
SEED_PASSWORD = os.environ.get("SEED_PASSWORD", "Demo-2026")
SECRET_KEY = os.environ.get("SECRET_KEY", "")   # si está vacío, se genera al iniciar (las sesiones no sobreviven a un reinicio)

# --- Flujos habilitados ---
FLUJOS_VALIDOS = ("asesor_supervisor", "cliente_supervisor", "ambos")
FLUJOS_ACTIVOS = os.environ.get("FLUJOS_ACTIVOS", "asesor_supervisor").strip().lower() or "asesor_supervisor"

# --- Reglas de negocio ---
MARGEN = 0.15                    # DATO SEGCAL: costo de compra + 15 %
IGV_INCLUIDO = False             # precios sin IGV, como en las facturas de SEGCAL
VIGENCIA_DIAS = 7                # SUPUESTO del grupo (SEGCAL no confirmó vigencia)
LIMITE_CANTIDAD = 500            # SUPUESTO: por encima de esto decide una persona
DESCUENTO_MAX_PCT = 10.0         # SUPUESTO: tope que el trabajador puede aprobar
CREDITO_DIAS_PERMITIDOS = (15, 30)   # SUPUESTO: días de crédito que se pueden aprobar
CANCELACION_OC_HABILITADA = os.environ.get("CANCELACION_OC_HABILITADA", "false").strip().lower() in ("1", "true", "si", "sí", "on")
CANCELACION_OC_PLAZO_HORAS = int(os.environ.get("CANCELACION_OC_PLAZO_HORAS", "24"))
CONFIRMAR_ENTREGA_OC = os.environ.get("PC4_CONFIRMAR_ENTREGA", "") == "1"
COMERCIAL_REPOSICION_HABILITADA = os.environ.get("COMERCIAL_REPOSICION_HABILITADA", "false").strip().lower() in ("1", "true", "si", "sí", "on")
