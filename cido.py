"""Procesos selectivos abiertos del CIDO (Diputació de Barcelona) para descubrir entes de Cataluña.

El RSS de procesos abiertos trae las 1.000 publicaciones más recientes (unas dos semanas) con título, referencia,
fecha y ente («Ens»). Se sirve como text/html aunque es XML. Se lee una vez por noche; después, con un presupuesto
y una pausa, las fichas `/oposicions/<id>/<slug>` de los entes de interés que aún no están guardadas. Cada ficha trae
plazo (orientativo), tipo de personal, grupo, titulación, web del ente y una tabla de publicaciones que enlaza al
edicto original.

Igual que el PAG, sirve para descubrir: el CIDO no es fuente del portal (normaliza los títulos y a veces da plazos
relativos). Los criterios de interés están en `datos/criterios.json`, clave `cido`.
"""
from __future__ import annotations

import argparse
import html as htmllib
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from pag import DATOS, JSESSIONID, LayoutError, USER_AGENT, _clean, _enlaces, _load, _save

RSS = "https://cido.diba.cat/rss/oposicions/obertes"
ID = re.compile(r"/oposicions/(\d+)(?:/|$)")
FECHA = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
# Sin <time>, solo vale como cierre una fecha al principio («10/12/2026 14:00 h»), no la de un texto relativo.
FECHA_CIERRE = re.compile(r"^(\d{2}/\d{2}/\d{4})\b")
PLAZO = "Finalització de presentació de sol·licituds"
ENLACES = ("Web de l'ens convocant", "Accés al tràmit")
# Boletines oficiales: el enlace no dice dónde publica el ente por su cuenta.
BOLETIN = re.compile(r"(?:^|\.)(?:(?:portal)?dogc\.gencat\.cat|boe\.es)$|^(?:bop|butlleti|butlletins)\.")
AOC = "tauler.seu-e.cat"
MAX_ERRORES = 3


def _iso(texto: str) -> str | None:
    match = FECHA.search(texto)
    if not match:
        return None
    d, m, y = match.groups()
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def _datetime(valor: str) -> str | None:
    """El atributo `datetime` de <time> (AAAA-MM-DD…), o None si no es una fecha."""
    try:
        return date.fromisoformat(valor.strip()[:10]).isoformat()
    except ValueError:
        return None


def https(url: str) -> str:
    return "https://" + url.removeprefix("http://") if url.startswith("http://") else url


def del_cido(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and parts.hostname == "cido.diba.cat"


class SoloCido(urllib.request.HTTPRedirectHandler):
    """Una redirección fuera del CIDO no se sigue: es un error de esa ficha."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not del_cido(newurl):
            raise urllib.error.HTTPError(newurl, code, f"redirección fuera del CIDO: {newurl}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def parse_rss(xml: str) -> list[dict]:
    """Elementos del RSS con los datos literales de la descripción («Número de referència», «Ens»…)."""
    try:
        root = ET.fromstring(xml.encode("utf-8"))
    except ET.ParseError as error:
        raise LayoutError(f"RSS ilegible: {error}") from error
    items = []
    for node in root.iter("item"):
        link = (node.findtext("link") or "").strip()
        match = ID.search(link)
        if not match:
            raise LayoutError(f"RSS: enlace sin identificador: {link!r}")
        if not del_cido(link):  # se pide desde el runner: solo fichas del propio CIDO
            raise LayoutError(f"RSS: enlace fuera del CIDO: {link!r}")
        datos = {}
        for p in BeautifulSoup(node.findtext("description") or "", "html.parser").find_all("p"):
            label = p.find("strong")
            if label:
                key = _clean(label.get_text()).rstrip(":").strip()
                label.extract()
                datos[key] = _clean(p.get_text(" "))
        if not datos.get("Ens"):
            raise LayoutError(f"RSS: {link} sin «Ens»")
        try:
            publicada = parsedate_to_datetime(node.findtext("pubDate") or "").date().isoformat()
        except (TypeError, ValueError):
            publicada = None
        items.append({
            "id": int(match.group(1)),
            "url": https(link),
            "titulo": _clean(htmllib.unescape(node.findtext("title") or "")),
            "ens": datos["Ens"],
            "referencia": datos.get("Número de referència"),
            "publicada": publicada,
        })
    return items


def motivo_exclusion(ens: str, titulo: str, criterios: dict) -> str | None:
    """Por qué queda fuera («ens» o el `motivo` de la regla de título), o None si interesa. `incluir_entes`
    (nombre exacto) prevalece sobre `excluir_entes`, pero no sobre `excluir_titulos`."""
    reglas = criterios.get("cido", {})
    incluido = ens.casefold() in {e.casefold() for e in reglas.get("incluir_entes", [])}
    if not incluido and any(re.search(p, ens, re.I) for p in reglas.get("excluir_entes", [])):
        return "ens"
    for regla in reglas.get("excluir_titulos", []):
        if re.search(regla["titulo"], titulo, re.I) and re.search(regla.get("ens", ""), ens, re.I):
            return regla.get("motivo", "titulo")
    return None


def parse_ficha(html: str, item: dict) -> dict:
    """La ficha literal. Comprueba que el identificador coincide con la referencia del RSS."""
    soup = BeautifulSoup(html, "html.parser")
    panel = soup.select_one(".panel-oposicions")
    titulo = panel.select_one("h2.panel-title") if panel else None
    dl = panel.select_one("dl.dades-oferta") if panel else None
    if titulo is None or dl is None:
        raise LayoutError(f"{item['id']}: ficha sin título o sin datos")
    campos, enlaces = {}, {}
    plazo_fin = None
    for dt in dl.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd is None:
            continue
        key = _clean(dt.get_text())
        campos[key] = JSESSIONID.sub("", _clean(dd.get_text(" ")))
        if links := _enlaces(dd):
            enlaces[key] = links
        if key == PLAZO:
            time_tag = dd.find("time", attrs={"datetime": True})
            # Con <time> la fecha es orientativa; sin él puede ser texto relativo («20 dies hàbils…»).
            cierre = FECHA_CIERRE.match(campos[key])
            plazo_fin = _datetime(time_tag["datetime"]) if time_tag else (_iso(cierre.group(1)) if cierre else None)
    shown = campos.get("Identificador")
    if not shown or shown != item.get("referencia"):
        raise LayoutError(f"{item['id']}: la página trae la ficha {shown!r}, no {item.get('referencia')!r}")
    heading = panel.select_one(".panel-heading")
    ens = _clean(heading.get_text(" ")) if heading else ""
    if ens.casefold() != item["ens"].casefold():
        raise LayoutError(f"{item['id']}: la ficha es de {ens!r} y el RSS dice {item['ens']!r}")
    publicaciones = []
    for row in panel.select("table.adjunts tr"):
        cells = [_clean(td.get_text(" ")) for td in row.find_all("td")]
        if not cells:  # cabecera
            continue
        time_tag = row.find("time", attrs={"datetime": True})
        publicaciones.append({
            "fecha": _datetime(time_tag["datetime"]) if time_tag else (_iso(cells[0]) if cells else None),
            "butlleti": cells[1] if len(cells) > 1 else None,
            "numero": cells[2] if len(cells) > 2 else None,
            "descripcion": cells[3] if len(cells) > 3 else None,
            "enlaces": _enlaces(row),
        })
    estat = panel.select_one(".estat")
    return {
        "id": item["id"],
        "url": item["url"],
        "ens": ens,
        "titulo": _clean(titulo.get_text(" ")),
        "campos": campos,
        "enlaces": enlaces,
        "plazo_fin": plazo_fin,
        "estat": _clean(estat.get_text()) if estat else None,
        "publicaciones": publicaciones,
    }


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.build_opener(SoloCido).open(request, timeout=60) as response:
        return response.read().decode("utf-8")


def run(datos: Path, max_peticiones: int, pausa: float, criterios: dict, reader=fetch, sleep=time.sleep,
        now: datetime | None = None) -> dict:
    """RSS y fichas nuevas de interés con presupuesto; una ficha que falla se reintenta la noche siguiente."""
    if max_peticiones < 1 or pausa < 0:
        raise ValueError("Hace falta al menos una petición (el RSS) y la pausa no puede ser negativa")
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    carpeta = datos / "cido"
    fichas = carpeta / "fichas"
    fichas.mkdir(parents=True, exist_ok=True)
    resumen = {"peticiones": 1, "elementos": 0, "de_interes": 0, "leidas": 0, "pendientes": 0, "errores": []}
    items = parse_rss(reader(RSS))
    if not items:
        raise LayoutError("RSS sin elementos")
    fuera = Counter()
    interesan = []
    for item in items:
        if motivo := motivo_exclusion(item["ens"], item["titulo"], criterios):
            fuera[motivo] += 1
        else:
            interesan.append(item)
    resumen.update(elementos=len(items), de_interes=len(interesan))
    _save(carpeta / "abiertas.json", {"leido": stamp, "elementos": len(items), "fuera": dict(sorted(fuera.items())),
                                      "de_interes": interesan})
    # Las más antiguas primero (antes saldrán del RSS), pero las que ya fallaron, al final: una ficha retirada no
    # debe bloquear cada noche a las sanas. Los fallos se olvidan cuando la ficha sale del RSS.
    vigentes = {str(i["id"]) for i in interesan}
    fallos = {k: v for k, v in _load(carpeta / "fallos.json", {}).items() if k in vigentes}
    nuevas = sorted((i for i in interesan if not (fichas / f"{i['id']}.json").exists()),
                    key=lambda i: (fallos.get(str(i["id"]), 0), i["publicada"] or "", i["id"]))
    errores_seguidos = 0
    for item in nuevas:
        if resumen["peticiones"] >= max_peticiones:
            break
        sleep(pausa)
        resumen["peticiones"] += 1
        try:
            ficha = parse_ficha(reader(item["url"]), item)
        except (LayoutError, OSError, ValueError, http.client.HTTPException) as error:
            # OSError incluye URLError, HTTPError y TimeoutError; ValueError, UnicodeDecodeError.
            errores_seguidos += 1
            resumen["errores"].append(f"{item['id']}: {error}")
            fallos[str(item["id"])] = fallos.get(str(item["id"]), 0) + 1
            if errores_seguidos >= MAX_ERRORES:
                break
            continue
        errores_seguidos = 0
        ficha.update(rss=item, leida=stamp)
        _save(fichas / f"{item['id']}.json", ficha)
        fallos.pop(str(item["id"]), None)
        resumen["leidas"] += 1
    _save(carpeta / "fallos.json", dict(sorted(fallos.items())))
    resumen["pendientes"] = sum(1 for i in nuevas if not (fichas / f"{i['id']}.json").exists())
    return resumen


# --- Informe -------------------------------------------------------------------------------------------------

def _dominio(url: str) -> str | None:
    host = urlsplit(url).hostname
    return host.removeprefix("www.").lower() if host else None


def _hosts(ficha: dict) -> set[str]:
    """Dominios de la web del ente, del trámite y de las publicaciones que no son boletines oficiales."""
    urls = [u for key in ENLACES for u in ficha.get("enlaces", {}).get(key, [])]
    urls += [u for p in ficha.get("publicaciones", []) for u in p.get("enlaces", [])]
    return {h for u in urls if (h := _dominio(u)) and not BOLETIN.search(h)}


def _celda(text: str) -> str:
    return text.replace("|", "\\|")


def seccion(datos: Path, dominios: set[str] | None, hoy: date, criterios: dict) -> list[str]:
    """«Cataluña (CIDO)» del informe: abiertos por ente y uso del tablón de la AOC; sin la API, «n/d»."""
    carpeta = datos / "cido"
    abiertas = _load(carpeta / "abiertas.json", None)
    guardadas = {f["id"]: f for f in (_load(p, {}) for p in sorted((carpeta / "fichas").glob("*.json")))}
    out = ["## Cataluña (CIDO)", ""]
    if abiertas is None:
        return out + ["Todavía no hay lectura del RSS del CIDO.", ""]
    # Abierto: en el último RSS (que solo trae abiertos) o con plazo orientativo sin vencer en la ficha guardada.
    procesos = {i["id"]: i for i in abiertas["de_interes"]}
    for ficha in guardadas.values():
        if ficha["id"] not in procesos and (ficha.get("plazo_fin") or "") >= hoy.isoformat() \
                and not motivo_exclusion(ficha["rss"]["ens"], ficha["rss"]["titulo"], criterios):
            procesos[ficha["id"]] = ficha["rss"]
    grupos: dict[str, list[dict]] = defaultdict(list)
    for item in procesos.values():
        grupos[item["ens"]].append(item)

    def fila(ens: str, items: list[dict]) -> str:
        leidas = [guardadas[i["id"]] for i in items if i["id"] in guardadas]
        personal = Counter(f["campos"].get("Tipus de personal", "?") for f in leidas)
        hosts = set().union(*(_hosts(f) for f in leidas)) if leidas else set()
        tipos = "; ".join(f"{k}: {v}" for k, v in personal.most_common())
        refs = ", ".join(f"[{i['id']}]({i['url']})" for i in sorted(items, key=lambda i: -i["id"])[:3])
        visto = "n/d" if dominios is None else ", ".join(sorted(hosts & dominios)) or "—"
        return (f"| {_celda(ens)} | {len(items)} | {len(leidas)} | {_celda(tipos) or '—'} "
                f"| {', '.join(sorted(hosts)) or '—'} | {visto} | {refs} |")

    fuera = ", ".join(f"{n} por {'ente' if m == 'ens' else m}" for m, n in abiertas["fuera"].items())
    out += [
        f"Procesos con plazo abierto según el RSS del CIDO (leído el {abiertas['leido'][:10]}: "
        f"{abiertas['elementos']} elementos, {len(abiertas['de_interes'])} de interés; fuera, según "
        f"`datos/criterios.json`: {fuera or 'ninguno'}), más las fichas guardadas con plazo orientativo sin vencer. "
        "Es una pista para revisar la web de cada ente: el CIDO no es fuente del portal.",
        "",
        f"{len(procesos)} procesos de {len(grupos)} entes; {sum(1 for i in procesos if i in guardadas)} "
        "con ficha leída. Los dominios salen de la web del ente, el trámite y las publicaciones (sin boletines).",
        "",
        "| Ente | Abiertos | Fichas leídas | Tipo de personal | Dominios | Dominio ya visto (no confirma cobertura) "
        "| Ejemplos |",
        "|---|---:|---:|---|---|---|---|",
        *[fila(e, i) for e, i in sorted(grupos.items(), key=lambda kv: (-len(kv[1]), kv[0]))],
        "",
    ]

    # Tablón de la AOC: si lo comparten muchos entes de interés, podría ser una fuente original común.
    aoc: dict[str, dict] = defaultdict(lambda: {"fichas": 0, "idEns": set()})
    for ficha in guardadas.values():
        urls = [u for key in ENLACES for u in ficha.get("enlaces", {}).get(key, [])]
        urls += [u for p in ficha.get("publicaciones", []) for u in p.get("enlaces", [])]
        urls = [u for u in urls if _dominio(u) == AOC]
        if urls:
            entrada = aoc[ficha["rss"]["ens"]]
            entrada["fichas"] += 1
            entrada["idEns"].update(v for u in urls for v in parse_qs(urlsplit(u).query).get("idEns", []))
    entes_leidos = {f["rss"]["ens"] for f in guardadas.values()}
    out += [
        f"### Tablón compartido de la AOC ({AOC})",
        "",
        f"{len(aoc)} de los {len(entes_leidos)} entes con fichas leídas enlazan a {AOC} "
        "(en cualquier ficha guardada, abierta o no).",
        "",
    ]
    if aoc:
        out += ["| Ente | Fichas con enlace | idEns |", "|---|---:|---|",
                *[f"| {_celda(e)} | {v['fichas']} | {', '.join(sorted(v['idEns'], key=int)) or '—'} |"
                  for e, v in sorted(aoc.items(), key=lambda kv: (-kv[1]["fichas"], kv[0]))], ""]
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max", type=int, default=120, help="peticiones como máximo, contando el RSS")
    parser.add_argument("--pausa", type=float, default=6, help="segundos entre peticiones")
    args = parser.parse_args()
    resumen = run(DATOS, args.max, args.pausa, _load(DATOS / "criterios.json", {}))
    print(json.dumps(resumen, ensure_ascii=False))
    for error in resumen["errores"]:
        print(f"AVISO {error}", file=sys.stderr)
    return 1 if resumen["errores"] else 0


if __name__ == "__main__":
    sys.exit(main())
