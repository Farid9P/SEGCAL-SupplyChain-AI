"""Registro explícito de agentes para ampliar el sistema sin entregar decisiones al modelo de lenguaje."""


def crear_registro(agentes=None):
    """Crea una lista blanca nombre -> procesador para una instancia de la aplicación."""
    registro = {}
    for nombre, procesador in (agentes or {}).items():
        if not isinstance(nombre, str) or not nombre.isidentifier() or not callable(procesador):
            raise ValueError("Cada agente debe tener un identificador válido y un procesador callable.")
        registro[nombre] = procesador
    return registro


def ejecutar(registro, nombre, *args, **kwargs):
    """Despacha solo por un nombre que el código haya registrado explícitamente."""
    procesador = registro.get(nombre) if isinstance(registro, dict) else None
    if procesador is None:
        return {"ok": False, "motivo": "AGENTE_NO_DISPONIBLE"}
    return procesador(*args, **kwargs)
