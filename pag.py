"""Fichas del buscador de empleo público del Punto de Acceso General (administracion.gob.es).

Cada convocatoria tiene una referencia numérica correlativa y una ficha HTML que monta el servidor. CloudFront
guarda cada ruta 10 minutos sin mirar los parámetros: la URL lleva también la referencia en la ruta (`;r=<ref>`),
porque sin eso devuelve la ficha que otro pidió antes. Por si acaso, se comprueba que la ficha recibida es la pedida.

Cada noche se leen las referencias nuevas (desde la última vista hasta varios huecos seguidos) y, con lo que sobre
de presupuesto, las pendientes de `datos/pendientes.json`. Se guarda el texto literal: esto sirve para descubrir
fuentes y contrastar cobertura, no para publicar.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

BASE = "https://administracion.gob.es/empleopublico/resultados-empleo/detalle-empleo"
USER_AGENT = "Mozilla/5.0 (compatible; pag-empleo/1.0)"
DATOS = Path(__file__).parent / "datos"
PLAZO = re.compile(r"(?:Desde el (\d{2})/(\d{2})/(\d{4}))?\s*(?:Hasta el (\d{2})/(\d{2})/(\d{4}))?")
FECHA = re.compile(r"(\d{2})/(\d{2})/(\d{4})")
JSESSIONID = re.compile(r";jsessionid=[^?#]*", re.IGNORECASE)
# Errores seguidos (maquetación o red) que detienen la lectura: algo ha cambiado o el servidor no responde.
MAX_ERRORES = 3
# Días que se vuelve a pedir una referencia saltada sin ficha: el PAG puede publicarla más tarde (223593, 05/12).
DIAS_HUECO = 7


class LayoutError(Exception):
    """La página no tiene la forma esperada (o trae otra ficha)."""


def ficha_url(ref: int) -> str:
    return f"{BASE};r={ref}?selectorServicio=bolsa_empleo&selectorget={ref}"


def _clean(text: str) -> str:
    return " ".join(text.split())


def _iso(d: str, m: str, y: str) -> str:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError as error:
        raise LayoutError(f"Fecha imposible: {d}/{m}/{y}") from error


def _plazo(texto: str) -> tuple[str | None, str | None]:
    match = PLAZO.match(texto)
    if not match:
        return None, None
    g = match.groups()
    return (_iso(*g[0:3]) if g[0] else None), (_iso(*g[3:6]) if g[3] else None)


def _enlaces(tag) -> list[str]:
    """Los enlaces de `tag`, sin los `file:` (rutas del equipo de quien publicó) ni el `;jsessionid=` de la sesión."""
    hrefs = (JSESSIONID.sub("", a["href"].strip()) for a in tag.select("a[href]"))
    return [h for h in hrefs if not h.lower().startswith("file:")]


def _disposiciones(bloque) -> list[dict]:
    """Cada disposición: diario, fecha, título y enlaces, tal como vienen."""
    found = []
    for item in bloque.find_all("div", recursive=False)[1:]:
        diario = next((_clean(t) for t in item.find_all(string=True, recursive=False) if _clean(t)), None)
        spans = item.find_all("span", recursive=False)
        fecha = FECHA.search(spans[0].get_text()) if spans else None
        found.append({
            "diario": diario,
            "fecha": _iso(*fecha.groups()) if fecha else None,
            "titulo": _clean(spans[1].get_text(" ")) if len(spans) > 1 else None,
            "enlaces": _enlaces(item),
        })
    return found


def parse(html: str, ref: int) -> dict | None:
    """La ficha `ref`, o None si esa referencia no existe (todavía)."""
    soup = BeautifulSoup(html, "html.parser")
    detail = soup.select_one(".pag-elastic-response-detail .pag-detail")
    block = detail.select_one(".bloque-detail") if detail else None
    if block is None:
        raise LayoutError(f"{ref}: página sin bloque de detalle")
    title = detail.select_one(".dnt-txt-title-100")
    ref_label = block.find("span", string=re.compile(r"^\s*Ref:"))
    if title is None and ref_label is None:
        return None
    if title is None or ref_label is None or ref_label.find_next_sibling("span") is None:
        raise LayoutError(f"{ref}: ficha sin título o sin referencia")
    shown = _clean(ref_label.find_next_sibling("span").get_text())
    if shown != str(ref):
        raise LayoutError(f"{ref}: la página trae la ficha {shown} (caché)")

    campos = {}
    for column in block.select(".pag-detail__column"):
        key, value = column.select_one(".pag-detail__subtitle"), column.select_one(".pag-detail__text")
        if key and value:
            campos[_clean(key.get_text())] = _clean(value.get_text(" "))
    plazas, secciones, disposiciones = [], {}, []
    for child in block.find_all("div", recursive=False):
        label = child.find(class_="dnt-txt-body-l", recursive=False)
        if label is None:
            continue
        name = _clean(label.get_text())
        if name.startswith("Ref"):
            continue
        if name == "Plazas":
            plazas = [_clean(s.get_text()) for s in child.select(":scope > div span")]
        elif name == "Disposiciones":
            disposiciones = _disposiciones(child)
        else:
            value = label.find_next_sibling()
            secciones[name.rstrip("*").strip()] = {
                "texto": _clean(value.get_text(" ")) if value else "",
                "enlaces": _enlaces(value) if value else [],
            }
    inicio, fin = _plazo(secciones.get("Plazo de presentación", {}).get("texto", ""))
    subscribe = block.select_one("a[href*='nueva-suscripcion']")
    query = parse_qs(urlsplit(subscribe["href"]).query) if subscribe else {}
    return {
        "ref": ref,
        "url": ficha_url(ref),
        "titulo": _clean(title.get_text(" ")),
        "plazas": plazas,
        "campos": campos,
        "secciones": secciones,
        "disposiciones": disposiciones,
        "plazo_inicio": inicio,
        "plazo_fin": fin,
        # Códigos del propio PAG (personal, administración convocante, ámbito…), del enlace «Suscribirse».
        "codigos": {k: v[0] for k, v in query.items() if k.startswith("ids") and v and v[0]},
    }


def fetch(ref: int) -> str:
    request = urllib.request.Request(ficha_url(ref), headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


def _load(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporal = path.with_suffix(".tmp")
    temporal.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(temporal, path)


def revisable(ficha: dict, hoy: date) -> bool:
    """Abiertas y vencidas hace hasta 14 días; sin plazo, una comprobación semanal."""
    fin = ficha.get("plazo_fin")
    if fin and fin < (hoy - timedelta(days=14)).isoformat():
        return False
    intervalo = 1 if fin else 7
    ultima = (ficha.get("comprobada") or ficha.get("leida") or "")[:10]
    return not ultima or ultima <= (hoy - timedelta(days=intervalo)).isoformat()


def run(datos: Path, max_peticiones: int, pausa: float, huecos: int, reader=fetch, sleep=time.sleep,
        now: datetime | None = None) -> dict:
    """Nuevas, pendientes y relecturas con presupuesto compartido; un error nunca descarta una referencia."""
    if max_peticiones < 0 or pausa < 0 or huecos < 1:
        raise ValueError("El presupuesto y la pausa no pueden ser negativos; huecos debe ser positivo")
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    fichas = datos / "fichas"
    fichas.mkdir(parents=True, exist_ok=True)
    estado = _load(datos / "estado.json", {})
    pendientes = _load(datos / "pendientes.json", [])
    # Referencias que el cursor dejó atrás sin ficha, con la fecha en que se saltaron.
    huecos_vistos = {ref: desde for ref, desde in _load(datos / "huecos.json", {}).items()
                     if desde >= (now.date() - timedelta(days=DIAS_HUECO)).isoformat()}
    resumen = {"peticiones": 0, "nuevas": 0, "rellenadas": 0, "recuperadas": 0, "revisadas": 0, "modificadas": 0,
               "errores": []}
    errores_seguidos = 0
    intentadas, fallidas = set(), set()
    guardadas = [_load(p, {}) for p in sorted(fichas.glob("*.json"))]
    revisar = sorted((f for f in guardadas if revisable(f, now.date())),
                     key=lambda f: (f.get("comprobada") or f.get("leida") or "", f["ref"]))

    def pendiente(ref: int) -> None:
        if ref not in pendientes:
            pendientes.append(ref)
        _save(datos / "pendientes.json", pendientes)

    def leer(ref: int) -> dict | None:
        nonlocal errores_seguidos
        if resumen["peticiones"]:
            sleep(pausa)
        resumen["peticiones"] += 1
        intentadas.add(ref)
        try:
            record = parse(reader(ref), ref)
        except (LayoutError, urllib.error.URLError, TimeoutError, UnicodeDecodeError) as error:
            errores_seguidos += 1
            fallidas.add(ref)
            resumen["errores"].append(f"{ref}: {error}")
            pendiente(ref)  # antes de avanzar el cursor o de abortar
            if errores_seguidos >= MAX_ERRORES:
                raise RuntimeError(f"{MAX_ERRORES} errores seguidos; el último: {error}") from error
            return None
        errores_seguidos = 0
        if record:
            anterior = _load(fichas / f"{ref}.json", {})
            cambios = [k for k, value in record.items() if anterior and anterior.get(k) != value]
            record.update(leida=anterior.get("leida", stamp), comprobada=stamp)
            if anterior.get("cambios"):
                record["cambios"] = anterior["cambios"]
            if cambios:
                resumen["modificadas"] += 1
                record.setdefault("cambios", []).append({"fecha": stamp, "campos": cambios,
                                                        "plazo_fin_anterior": anterior.get("plazo_fin")})
            _save(fichas / f"{ref}.json", record)
            if ref in pendientes:
                pendientes.remove(ref)
                _save(datos / "pendientes.json", pendientes)
        else:
            anterior = _load(fichas / f"{ref}.json", {})
            if anterior:  # no borrar lo guardado si el PAG retira la ficha
                anterior.update(comprobada=stamp, no_encontrada=stamp)
                _save(fichas / f"{ref}.json", anterior)
        return record

    # Reservar parte del presupuesto evita que las nuevas desplacen siempre a las pendientes y relecturas.
    reserva_revision = min(len(revisar), max_peticiones // 4)
    reserva_pendientes = min(len(pendientes) + len(huecos_vistos), max_peticiones // 4)
    limite_nuevas = max_peticiones - reserva_revision - reserva_pendientes
    ref, fallos, saltadas = estado["ultima"] + 1, 0, []
    while fallos < huecos and resumen["peticiones"] < limite_nuevas:
        if leer(ref):
            resumen["nuevas"] += 1
            if saltadas:  # quedan detrás del cursor: se apuntan antes de moverlo para no perderlas
                huecos_vistos.update((str(r), now.date().isoformat()) for r in saltadas)
                _save(datos / "huecos.json", huecos_vistos)
                saltadas = []
            estado["ultima"], fallos = ref, 0
            _save(datos / "estado.json", estado)
        else:
            fallos += 1
            if ref not in fallidas:  # un error ya queda en pendientes
                saltadas.append(ref)
        ref += 1
    for ref in list(pendientes):
        if resumen["peticiones"] >= max_peticiones - reserva_revision:
            break
        if ref in intentadas:
            continue
        if leer(ref):
            resumen["rellenadas"] += 1
        elif ref in pendientes:
            pendientes.remove(ref)
            pendientes.append(ref)  # un fallo no debe monopolizar el principio de la cola
            _save(datos / "pendientes.json", pendientes)
    for clave in sorted(huecos_vistos, key=int):
        if (fichas / f"{clave}.json").exists():  # ya leída, p. ej. como pendiente tras un error
            del huecos_vistos[clave]
        elif resumen["peticiones"] >= max_peticiones - reserva_revision:
            break
        elif int(clave) not in intentadas and leer(int(clave)):
            resumen["recuperadas"] += 1
            del huecos_vistos[clave]
    _save(datos / "huecos.json", dict(sorted(huecos_vistos.items(), key=lambda kv: int(kv[0]))))
    for ficha in revisar:
        if resumen["peticiones"] >= max_peticiones:
            break
        if ficha["ref"] not in intentadas:
            leer(ficha["ref"])
            resumen["revisadas"] += 1
    return resumen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max", type=int, default=200, help="peticiones como máximo")
    parser.add_argument("--pausa", type=float, default=10, help="segundos entre peticiones")
    parser.add_argument("--huecos", type=int, default=25, help="referencias seguidas sin ficha para parar")
    args = parser.parse_args()
    resumen = run(DATOS, args.max, args.pausa, args.huecos)
    print(json.dumps(resumen, ensure_ascii=False))
    for error in resumen["errores"]:
        print(f"AVISO {error}", file=sys.stderr)
    return 1 if resumen["errores"] else 0


if __name__ == "__main__":
    sys.exit(main())
