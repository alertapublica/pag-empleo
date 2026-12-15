"""Convocantes de interés del PAG que nadie ha revisado todavía: cuerpo del issue «Candidatos a fuente sin revisar».

El interés es el mismo de la exploración de originales (`originales.interesa`). Un órgano sale de la lista cuando se
anota en `revisados` de `datos/criterios.json` con la decisión y el motivo; hasta entonces sigue en ella aunque su
convocatoria haya cerrado. Escribe `candidatos.md` (vacío si no queda ninguno) y `candidatos-nuevos.md` con los
órganos vistos por primera vez hoy (vacío si no hay), para el comentario que avisa de ellos: editar el cuerpo de un
issue no notifica.
"""
from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

import informe
import originales
from pag import DATOS, _load

SALIDA = Path(__file__).parent / "candidatos.md"
NUEVOS = Path(__file__).parent / "candidatos-nuevos.md"
# El texto del PAG va al issue como Markdown: sin escapar podría dar formato, enlaces o HTML, y una @ mencionaría a
# un usuario de GitHub (el espacio de ancho cero tras ella lo evita, como hace Dependabot).
MARKDOWN = re.compile(r"([\\`*_\[\]<>|~#!])")


def texto(valor: str) -> str:
    return MARKDOWN.sub(r"\\\1", valor).replace("@", "@\u200b")


def clave(ficha: dict) -> str:
    """Nombre del órgano; bajo un ministerio, con el dominio de su ente adscrito: «Ministerio de Hacienda · airef.es»."""
    organo = ficha["campos"].get("Órgano convocante", "")
    entes = originales.entes_adscritos(ficha)
    return f"{organo} · {', '.join(entes)}" if entes else organo


def pendientes(fichas: list[dict], criterios: dict) -> list[list[dict]]:
    """Fichas de interés agrupadas por órgano (sin distinguir mayúsculas ni tildes), sin los ya revisados."""
    # Sin el espacio invisible tras la @ ni las barras del escape, por si el nombre se copia del issue.
    revisados = {originales.normal(k.replace("\u200b", "").replace("\\", ""))
                 for k in criterios.get("revisados", {}) if not k.startswith("_")}
    grupos: dict[str, list[dict]] = defaultdict(list)
    for ficha in fichas:
        grupo = originales.normal(clave(ficha))
        if grupo not in revisados and originales.interesa(ficha, criterios):
            grupos[grupo].append(ficha)
    return list(grupos.values())


def _desde(items: list[dict]) -> str:
    return min((i.get("leida") or "")[:10] for i in items)


def build(fichas: list[dict], criterios: dict, dominios: set[str] | None, hoy: date) -> tuple[str, str]:
    grupos = sorted(pendientes(fichas, criterios),
                    key=lambda items: (_desde(items), max(i["ref"] for i in items)), reverse=True)
    if not grupos:
        return "", ""
    nombre = lambda items: texto(clave(max(items, key=lambda i: i["ref"])))  # noqa: E731
    out = [
        f"Convocantes de interés del PAG que aún no se han revisado como posible fuente del portal: "
        f"{len(grupos)} {'órgano' if len(grupos) == 1 else 'órganos'} (lista del {hoy.isoformat()}).",
        "",
        "Para quitar uno de la lista, anótalo en `revisados` de `datos/criterios.json` con el nombre del encabezado, la "
        "decisión y el motivo (fuente, fuera, centinela…). La lista se actualiza cada noche y el issue se cierra solo "
        "cuando no queda ninguno. Un dominio ya visto en el portal es una pista, no prueba que lo cubramos; la "
        "exploración de la web original está en `informe.md`.",
        "",
    ]
    if dominios is None:
        out += ["Sin la API del portal esta noche: no se marcan los dominios ya vistos.", ""]
    for items in grupos:
        hosts = {h for i in items for campo in informe.ENLACES
                 for u in i["secciones"].get(campo, {}).get("enlaces", []) if (h := informe.dominio(u))}
        visto = lambda h: texto(f"{h} (ya visto en el portal)" if dominios and h in dominios else h)  # noqa: E731
        personal = Counter(texto(f'{i["campos"].get("Tipo de personal", "?")} / {i["campos"].get("Tipo de vía", "?")}')
                           for i in items)
        abiertas = sum(1 for i in items if informe.abierta(i, hoy))
        out += [
            f"### {nombre(items)}",
            "",
            f"- {len(items)} {'convocatoria' if len(items) == 1 else 'convocatorias'} de interés, la primera leída "
            f"el {_desde(items)}; {abiertas} con plazo sin vencer.",
            f"- {'; '.join(f'{k}: {v}' for k, v in personal.most_common())}.",
            f"- Dominios: {', '.join(visto(h) for h in sorted(hosts)) or '—'}.",
            *[f"- [{i['ref']}]({i['url']}) {texto(i.get('titulo', ''))}, "
              f"{'hasta el ' + i['plazo_fin'] if i.get('plazo_fin') else 'sin fecha de fin'}."
              for i in sorted(items, key=lambda i: -i["ref"])[:3]],
            "",
        ]
    nuevos = [g for g in grupos if _desde(g) == hoy.isoformat()]
    aviso = ""
    if nuevos:
        aviso = "\n".join(["Nuevos candidatos (vistos hoy por primera vez en el PAG):", "",
                           *[f"- {nombre(g)} ({len(g)})" for g in nuevos], ""])
    return "\n".join(out), aviso


def main() -> int:
    fichas = [_load(p, {}) for p in sorted((DATOS / "fichas").glob("*.json"))]
    try:
        dominios = informe.nuestros_dominios(informe._api("ofertas.json"), informe._api("procesos.json"))
    except (OSError, ValueError) as error:
        print(f"AVISO sin la API del portal: {error}", file=sys.stderr)
        dominios = None
    cuerpo, aviso = build(fichas, _load(DATOS / "criterios.json", {}), dominios, datetime.now(timezone.utc).date())
    SALIDA.write_text(cuerpo, encoding="utf-8")
    NUEVOS.write_text(aviso, encoding="utf-8")
    organos = sum(linea.startswith("### ") for linea in cuerpo.splitlines())
    print(f"candidatos.md: {organos} órganos sin revisar; "
          f"{sum(linea.startswith('- ') for linea in aviso.splitlines())} nuevos hoy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
