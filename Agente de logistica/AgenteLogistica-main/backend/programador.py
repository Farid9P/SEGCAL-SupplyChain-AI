"""Programador: revisa las alertas cada día a una hora fija (el botón «Revisar ahora» lo hace a demanda)."""
import logging

from apscheduler.schedulers.background import BackgroundScheduler

from . import alertas, config
from .basedatos import conexion

log = logging.getLogger("programador")
_sched = None


def _tarea():
    try:
        with conexion() as conn:
            r = alertas.revisar(conn, config.hoy())
        log.info("Revisión diaria: %d alertas nuevas", len(r["nuevas"]))
    except Exception:  # noqa: BLE001
        log.exception("Falló la revisión diaria de alertas")


def iniciar():
    global _sched
    hh, mm = (config.ALERTAS_HORA.split(":") + ["0"])[:2]
    _sched = BackgroundScheduler(timezone=config.TZ)
    _sched.add_job(_tarea, "cron", hour=int(hh), minute=int(mm), id="alertas_diarias")
    _sched.start()


def detener():
    if _sched:
        _sched.shutdown(wait=False)
