"""Informe de cobertura: convocatorias abiertas del PAG por órgano, frente a lo que ya publica alertapublica.es.

«Coincide» compara el dominio de los enlaces de la ficha (más información, pruebas selectivas) con los de las
ofertas y procesos de nuestra API. Es una pista para revisar a mano, no una prueba: un dominio compartido
(juntadeandalucia.es, gob.es…) coincide aunque el ente no esté cubierto.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import cido

DATOS = Path(__file__).parent / "datos"
SALIDA = Path(__file__).parent / "informe.md"
API = "https://alertapublica.es/api/"
ENLACES = ("Más información", "Pruebas Selectivas")
URL_CAMPOS = ("url", "url_portal", "url_inscripcion")


def dominio(url: str) -> str | None:
    host = urlsplit(url).hostname
    return host.removeprefix("www.").lower() if host else None


def nuestros_dominios(ofertas: dict, procesos: dict) -> set[str]:
    found = set()
    for item in ofertas.get("ofertas", []) + procesos.get("procesos", []):
        for key in URL_CAMPOS:
            if item.get(key) and (host := dominio(item[key])):
                found.add(host)
    return found


def _api(name: str) -> dict:
    request = urllib.request.Request(API + name, headers={"User-Agent": "pag-empleo/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def abierta(ficha: dict, hoy: date) -> bool:
    """Plazo sin vencer; sin fecha de fin pero ya iniciado cuenta como abierta (bolsas permanentes)."""
    inicio, fin = ficha.get("plazo_inicio"), ficha.get("plazo_fin")
    return fin >= hoy.isoformat() if fin else bool(inicio and inicio <= hoy.isoformat())


def _organos(n: int) -> str:
    return "1 órgano" if n == 1 else f"{n} órganos"


def _celda(text: str) -> str:
    return text.replace("|", "\\|")


def build(fichas: list[dict], dominios: set[str] | None, hoy: date, originales: dict | None = None) -> str:
    """Con `dominios` None (la API del portal no respondió) se avisa arriba y la comparación queda en «n/d»."""
    abiertas = [f for f in fichas if abierta(f, hoy)]
    sin_plazo = [f for f in fichas if not f.get("plazo_inicio") and not f.get("plazo_fin")]
    semana = (hoy - timedelta(days=7)).isoformat()
    grupos: dict[str, list[dict]] = defaultdict(list)
    for ficha in abiertas:
        grupos[ficha["campos"].get("Órgano convocante") or "(sin órgano)"].append(ficha)

    def fila(organo: str, items: list[dict]) -> str:
        personal = defaultdict(int)
        hosts, coinciden = set(), set()
        for item in items:
            personal[f'{item["campos"].get("Tipo de personal", "?")} / {item["campos"].get("Tipo de vía", "?")}'] += 1
            for name in ENLACES:
                for url in item["secciones"].get(name, {}).get("enlaces", []):
                    if host := dominio(url):
                        hosts.add(host)
                        if dominios and host in dominios:
                            coinciden.add(host)
        nuevas = sum(1 for i in items if (i.get("leida") or "") >= semana)
        refs = ", ".join(f'[{i["ref"]}]({i["url"]})' for i in sorted(items, key=lambda i: -i["ref"])[:3])
        tipos = "; ".join(f"{k}: {v}" for k, v in sorted(personal.items(), key=lambda kv: -kv[1]))
        return (f"| {_celda(organo)} | {len(items)} | {nuevas} | {_celda(tipos)} | {', '.join(sorted(hosts)) or '—'} "
                f"| {'n/d' if dominios is None else ', '.join(sorted(coinciden)) or '—'} | {refs} |")

    laboral = {o: i for o, i in grupos.items() if any("LABORAL" in x["campos"].get("Tipo de personal", "") for x in i)}
    resto = {o: i for o, i in grupos.items() if o not in laboral}
    head = ("| Órgano convocante | Abiertas | Leídas en 7 días | Personal / vía | Dominios | Dominio ya visto (no confirma cobertura) "
            "| Ejemplos |\n|---|---:|---:|---|---|---|---|")
    order = lambda d: sorted(d.items(), key=lambda kv: (-len(kv[1]), kv[0]))  # noqa: E731
    out = [
        "# Cobertura: convocatorias abiertas del PAG",
        "",
        *(["> **Comparación no disponible:** la API de alertapublica.es no respondió al generar el informe. «n/d» "
           "en «Dominio ya visto» (PAG y CIDO) no indica falta de cobertura.", ""] if dominios is None else []),
        "Un dominio compartido no demuestra que el convocante o la convocatoria estén cubiertos. "
        "Las fechas del PAG son indicativas; los datos del original se muestran aparte y requieren contraste.",
        "",
        f"Generado el {hoy.isoformat()} con {len(fichas)} fichas guardadas: {len(abiertas)} con plazo abierto "
        f"(según el plazo indicativo del PAG; sin fecha de fin pero ya iniciado cuenta como abierto, p. ej. bolsas "
        f"permanentes) y {len(sin_plazo)} sin plazo legible. Ver `informe.py` para el criterio.",
        "",
        f"## Con personal laboral ({_organos(len(laboral))})",
        "",
        head,
        *[fila(o, i) for o, i in order(laboral)],
        "",
        f"## Resto ({_organos(len(resto))})",
        "",
        head,
        *[fila(o, i) for o, i in order(resto)],
        "",
    ]
    if originales is not None:
        out += ["## Exploración de webs originales", "",
                "Lectura limitada de enlaces oficiales de convocantes de interés. No incorpora ofertas "
                "al portal ni confirma plazos. El marcado JobPosting también puede estar desfasado.", ""]
        refs = {f["ref"] for f in abiertas}
        vigentes = [(url, o) for url, o in originales.items() if refs.intersection(o.get("referencias", []))]
        if not vigentes:
            out += ["Todavía no hay resultados para las convocatorias con plazo sin vencer.", ""]
        for url, original in sorted(vigentes):
            destino = original.get("url_final", url)
            organos = "; ".join(original.get("organos", []))
            out += [f"### {_celda(organos)}", "",
                    f"- Enlace del PAG: <{url}>",
                    f"- Estado: {original.get('estado', 'pendiente')}; última consulta: "
                    f"{original.get('consultada', 'sin consultar')}."]
            if original.get("estado") != "leida":
                out += [f"- Motivo: {original.get('error', 'pendiente de presupuesto')}.", ""]
                continue
            out += [f"- Página: {_celda(original.get('titulo', ''))} (<{destino}>)."]
            seccion = original.get("seccion_empleo", {})
            if seccion:
                out += [f"- Sección de empleo consultada: <{seccion['url']}>."]
            for oferta in original.get("ofertas_estructuradas", []) + seccion.get("ofertas_estructuradas", []):
                out += [f"- Marcado JobPosting: {_celda(str(oferta.get('title', 'sin título')))}; "
                        f"validThrough literal: {_celda(str(oferta.get('validThrough', 'no indicado')))}."]
            links = {e["url"]: e for e in original.get("enlaces", []) + seccion.get("enlaces", [])}
            for enlace in list(links.values())[:8]:
                out += [f"- {_celda(enlace['titulo'])}: <{enlace['url']}>."]
            if original.get("seguimiento_pendiente"):
                out += [f"- Sección adicional pendiente: {original['seguimiento_pendiente']}."]
            out.append("")
    return "\n".join(out)


def main() -> int:
    fichas = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((DATOS / "fichas").glob("*.json"))]
    try:
        dominios = nuestros_dominios(_api("ofertas.json"), _api("procesos.json"))
    except (OSError, ValueError) as error:
        print(f"AVISO comparación no disponible, sin la API del portal: {error}", file=sys.stderr)
        dominios = None
    originales_path = DATOS / "originales.json"
    originales = json.loads(originales_path.read_text(encoding="utf-8")) if originales_path.exists() else {}
    texto = build(fichas, dominios, date.today(), originales)
    criterios = json.loads((DATOS / "criterios.json").read_text(encoding="utf-8"))
    texto += "\n".join(cido.seccion(DATOS, dominios, date.today(), criterios))
    SALIDA.write_text(texto, encoding="utf-8")
    comparacion = "sin la API del portal" if dominios is None else f"{len(dominios)} dominios nuestros"
    print(f"informe.md: {len(fichas)} fichas, {comparacion}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
