"""Textos y formatos compartidos entre la web y el chat."""


def soles(v):
    if v is None:
        return "Precio por confirmar"
    return f"S/ {float(v):,.2f}"


def diferencia(d):
    """Descripción legible de una diferencia entre la OC y la cotización."""
    c = d.get("codigo")
    if c == "CANTIDAD_DIFERENTE":
        return f"{d['sku']}: cantidad distinta (cotizado {d['cotizado']}, en la OC {d['en_oc']})"
    if c == "PRECIO_DIFERENTE":
        return f"{d['sku']}: precio distinto (cotizado {d['cotizado']}, en la OC {d['en_oc']})"
    if c == "FALTA_EN_OC":
        return f"{d['sku']}: cotizado ({d['cotizado']} u.) pero no figura en la OC"
    if c == "NO_COTIZADO":
        return f"{d['sku']}: figura en la OC ({d['en_oc']} u.) pero no fue cotizado"
    return c or "diferencia"
