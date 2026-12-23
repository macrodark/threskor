"""Strings of the visual monitor, kept apart from the code so they can be translated.

Add a language by adding a catalog with the same keys. The language is chosen with the
option "--lang" of "threskor monitor", or with the environment variable THRESKOR_LANG.
Unknown languages fall back to English.
"""

import os

CATALOGS = {
    "en": {
        "title": "Threskor monitor",
        "subtitle": "Local view of every application, updated in real time",
        "privacy": "Local only. No personal data, no telemetry, no external network.",
        "overview": "Applications",
        "applications": "Applications",
        "bundle_id": "Bundle id",
        "builds": "Builds",
        "deliveries": "Deliveries",
        "releases": "Releases",
        "rollbacks": "Rollbacks",
        "failures": "Failures",
        "successes": "In fleet",
        "active": "In progress",
        "canary_assigned": "Sent to canary",
        "canary_passed": "Canary passed",
        "canary_failed": "Canary failed",
        "last_activity": "Last activity",
        "current": "Current build",
        "state": "State",
        "states": "Builds per state",
        "no_apps": "No application is recorded yet.",
        "back": "Back to all applications",
        "detail": "Application detail",
        "history": "Full history of each build",
        "timeline": "Timeline of state changes",
        "activity_time": "Activity over the last 14 days",
        "transitions": "State changes by type",
        "versions": "Versions and builds",
        "version": "Version",
        "build": "Build",
        "checksum": "SHA256 of the ipa",
        "mode": "Mode",
        "mock": "mock",
        "real": "real",
        "bots": "Bot adapters",
        "inbox": "Inbox activity",
        "package": "Package",
        "result": "Result",
        "time": "Time",
        "note": "Note",
        "source": "Source",
        "settings": "Application settings",
        "app_id": "App id",
        "canary_group": "Canary group",
        "fleet_group": "Fleet group",
        "platform": "Platform",
        "none": "none recorded",
        "updated": "Updated",
        "live": "Live",
        "offline": "Not updating",
        "events": "events",
        "click_hint": "Click an application to expand its detail.",
        "never": "never",
        "configured": "configured",
        "not_found": "This application is not recorded.",
        "workers": "Inbox workers",
    },
    "es": {
        "title": "Monitor de Threskor",
        "subtitle": "Vista local de cada aplicación, actualizada en tiempo real",
        "privacy": "Solo local. Sin datos personales, sin telemetría, sin red externa.",
        "overview": "Aplicaciones",
        "applications": "Aplicaciones",
        "bundle_id": "Identificador del bundle",
        "builds": "Compilaciones",
        "deliveries": "Entregas",
        "releases": "Publicaciones a la flota",
        "rollbacks": "Reversiones",
        "failures": "Fallos",
        "successes": "En la flota",
        "active": "En curso",
        "canary_assigned": "Enviadas a canary",
        "canary_passed": "Canary aprobado",
        "canary_failed": "Canary fallido",
        "last_activity": "Última actividad",
        "current": "Compilación actual",
        "state": "Estado",
        "states": "Compilaciones por estado",
        "no_apps": "Todavía no hay aplicaciones registradas.",
        "back": "Volver a todas las aplicaciones",
        "detail": "Detalle de la aplicación",
        "history": "Historial completo de cada compilación",
        "timeline": "Línea de tiempo de cambios de estado",
        "activity_time": "Actividad de los últimos 14 días",
        "transitions": "Cambios de estado por tipo",
        "versions": "Versiones y compilaciones",
        "version": "Versión",
        "build": "Compilación",
        "checksum": "SHA256 del ipa",
        "mode": "Modo",
        "mock": "simulado",
        "real": "real",
        "bots": "Adaptadores de bots",
        "inbox": "Actividad del buzón",
        "package": "Paquete",
        "result": "Resultado",
        "time": "Hora",
        "note": "Nota",
        "source": "Origen",
        "settings": "Ajustes de la aplicación",
        "app_id": "Identificador de la app",
        "canary_group": "Grupo canary",
        "fleet_group": "Grupo de flota",
        "platform": "Plataforma",
        "none": "nada registrado",
        "updated": "Actualizado",
        "live": "En vivo",
        "offline": "Sin actualizar",
        "events": "eventos",
        "click_hint": "Haz clic en una aplicación para ampliar su detalle.",
        "never": "nunca",
        "configured": "configurada",
        "not_found": "Esta aplicación no está registrada.",
        "workers": "Trabajadores del buzón",
    },
}

STATE_LABELS = {
    "en": {},
    "es": {
        "verified": "verificada", "uploaded": "subida", "processing": "procesando", "processed": "procesada",
        "canary": "canary", "canary_passed": "canary aprobado", "canary_failed": "canary fallido",
        "fleet": "flota", "rolled_back": "revertida", "expired": "expirada", "failed": "fallida",
    },
}


def choose_language(requested=None) -> str:
    value = (requested or os.environ.get("THRESKOR_LANG") or "en").strip().lower().replace("_", "-")
    short = value.split("-")[0]
    return short if short in CATALOGS else "en"


def catalog(lang: str) -> dict:
    base = dict(CATALOGS["en"])
    base.update(CATALOGS.get(lang, {}))
    return base


def state_label(lang: str, state: str) -> str:
    return STATE_LABELS.get(lang, {}).get(state) or str(state).replace("_", " ")
