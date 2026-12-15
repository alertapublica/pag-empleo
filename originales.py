"""Exploración limitada de los enlaces oficiales del PAG para descubrir fuentes de interés.

Solo HTML y JSON-LD JobPosting. Sin IA, formularios, PDF ni listas de personas. Los hallazgos
son pistas para revisar una fuente: no se convierten automáticamente en ofertas del portal.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import socket
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

import informe
from pag import DATOS, _load, _save

AGENTE = "pag-empleo"
CABECERAS = {"User-Agent": "pag-empleo/1.0", "Accept": "text/html,application/xhtml+xml"}
MAX_BYTES = 2_000_000
EMPLEO = re.compile(r"empleo|convocatori|ofertas? de trabajo|selecci[oó]n|trabaja con|jobs|careers", re.I)
DOCUMENTO = re.compile(r"bases|convocatori|inscripci[oó]n|solicitud|empleo|vacante|oferta|selecci[oó]n|/jobs?/", re.I)
# Enlace a la «sección de empleo»: 3 puntos, sus nombres habituales (en plural: «proceso selectivo» es una
# convocatoria suelta); 2, otros nombres claros; 1, lo demás que encaja con EMPLEO; 0, tasas, modelos y abonos.
# Se sigue el mejor si llega a 2.
SECCION = re.compile(r"ofertas de empleo|empleo p[uú]blico|trabaja con nosotros|procesos selectivos", re.I)
SECCION_CLARA = re.compile(
    r"^(?:empleo|trabajo|jobs|careers)$|ofertas de trabajo|bolsas? de (?:empleo|trabajo)|convocatorias (?:de )?empleo",
    re.I)
NO_SECCION = re.compile(r"\b(?:tasas?|modelos?|abonos?)\b", re.I)
PERSONAS = re.compile(r"admitid|excluid|aspirantes|puntuaci|calificaci|adjudic|aprobados|resultados|tribunal", re.I)
ADMINISTRACION = re.compile(
    r"^(?:ayuntamiento|diputacion|ministerio|consejeria|universidad|universitat|universidade|"
    r"parlamento|cortes|cabildo|consell insular|gobierno de|comunidad autonoma)\b")
ENTIDAD = re.compile(r"\b(?:fundacion|sociedad|empresa|consorcio|agencia|instituto|autoridad portuaria|ente publico)\b")
# Fallos de red seguidos de una URL, en días distintos: el primero pone la ejecución en rojo, el segundo solo avisa y
# desde el tercero queda para revisión manual (semanal). Cada tipo de error necesitaba su PR (#3, #8, #9).
FALLOS_REVISION = 3
# Dominios de la Administración del Estado: lo que cuelga de un ministerio fuera de ellos es un ente con web propia.
ESTADO = {"gob.es", "redsara.es", "inap.es"}


def normal(texto: str) -> str:
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", texto.casefold())
                            if not unicodedata.combining(c)).split())


def url_normal(url: str) -> str | None:
    try:
        parts = urlsplit(urldefrag(url.strip())[0])
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            return None
        if parts.port not in (None, 80, 443):
            return None
        return parts._replace(scheme=parts.scheme.lower(), netloc=parts.netloc.lower(),
                              path=parts.path or "/").geturl()
    except ValueError:
        return None


def entes_adscritos(ficha: dict) -> list[str]:
    """Dominios, sin subdominios, de los enlaces de fuera del Estado en una ficha cuyo órgano es un ministerio.

    El PAG pone el ministerio como convocante de sus entes adscritos (la AIReF y la Zona Franca de Cádiz, bajo el
    Ministerio de Hacienda): el nombre no basta para descartarlos.
    """
    if not re.match(r"ministerio\b", normal(ficha["campos"].get("Órgano convocante", ""))):
        return []
    found = {".".join(host.split(".")[-2:]) for campo in informe.ENLACES
             for url in ficha["secciones"].get(campo, {}).get("enlaces", []) if (host := informe.dominio(url))}
    return sorted(found - ESTADO)


def interesa(ficha: dict, criterios: dict) -> bool:
    organo = normal(ficha["campos"].get("Órgano convocante", ""))
    if not organo or organo in map(normal, criterios.get("excluir_organos", [])):
        return False
    if organo in map(normal, criterios.get("incluir_organos", [])):
        return True
    if ADMINISTRACION.search(organo):
        return bool(entes_adscritos(ficha))
    return "LABORAL" in ficha["campos"].get("Tipo de personal", "").upper() or bool(ENTIDAD.search(organo))


def candidatas(fichas: list[dict], ofertas: dict, procesos: dict, criterios: dict, hoy: date) -> list[dict]:
    conocidas = {}
    for item in ofertas.get("ofertas", []) + procesos.get("procesos", []):
        # Una URL genérica de empleo o inscripción puede servir a muchas convocatorias y entidades.
        identidad = (normal(item.get("empresa") or ""), normal(item.get("titulo") or ""))
        if all(identidad):
            conocidas.setdefault(identidad, set()).update(
                url_normal(item.get(key) or "") for key in ("url", "url_inscripcion"))
    dominios = informe.nuestros_dominios(ofertas, procesos)
    found = {}
    for ficha in fichas:
        # Incluye las que abrirán pronto; «abierta» en el informe significa plazo sin vencer.
        if not informe.abierta(ficha, hoy) or not interesa(ficha, criterios):
            continue
        identidad = (normal(ficha["campos"]["Órgano convocante"]), normal(ficha["titulo"]))
        for campo in informe.ENLACES:
            for raw in ficha["secciones"].get(campo, {}).get("enlaces", []):
                url = url_normal(raw)
                if not url or url in conocidas.get(identidad, set()) or PERSONAS.search(url):
                    continue
                item = found.setdefault(url, {"url": url, "organos": [], "referencias": [],
                                              "dominio_coincide": informe.dominio(url) in dominios})
                organo = ficha["campos"]["Órgano convocante"]
                if organo not in item["organos"]:
                    item["organos"].append(organo)
                if ficha["ref"] not in item["referencias"]:
                    item["referencias"].append(ficha["ref"])
    return sorted(found.values(), key=lambda item: (item["dominio_coincide"], item["url"]))


def analizar(html: str, url: str) -> dict:
    """Metadatos y enlaces de convocatoria; nunca guarda el cuerpo completo de la página."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.find("title")
    if title is None or not title.get_text(strip=True):
        title = next((node for node in soup.find_all("h1") if node.get_text(strip=True)), None)
    ofertas = []

    def visitar(value):
        if isinstance(value, list):
            for item in value:
                visitar(item)
        elif isinstance(value, dict):
            tipo = value.get("@type", [])
            if "JobPosting" in ([tipo] if isinstance(tipo, str) else tipo or []):
                # El marcado puede estar desfasado: se conserva literal y separado del plazo del PAG.
                oferta = {key: value[key] for key in ("title", "datePosted", "validThrough", "employmentType")
                          if key in value and isinstance(value[key], (str, list))}
                organization = value.get("hiringOrganization")
                if isinstance(organization, dict) and isinstance(organization.get("name"), str):
                    oferta["convocante"] = organization["name"]
                ofertas.append(oferta)
            if "@graph" in value:
                visitar(value["@graph"])

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            visitar(json.loads(script.string or script.get_text()))
        except (ValueError, TypeError, RecursionError):
            continue
    for posting in soup.select('[itemtype*="JobPosting"]'):
        oferta = {}
        for key in ("title", "datePosted", "validThrough", "employmentType"):
            node = posting.find(attrs={"itemprop": key})
            if node:
                oferta[key] = " ".join((node.get("content") or node.get_text(" ")).split())
        if oferta and oferta not in ofertas:
            ofertas.append(oferta)
    enlaces = {}
    for link in soup.select("a[href]"):
        label = " ".join(link.get_text(" ").split())
        dest = url_normal(urljoin(url, link["href"]))
        if not dest or PERSONAS.search(label + " " + dest):
            continue
        # PDF y formularios solo se enlazan; el explorador no los descarga ni los envía. Un enlace con nombre de
        # sección de empleo entra aunque no encaje con DOCUMENTO o llegue tras los 30 primeros: se elige entre todos.
        documento = len(enlaces) < 30 and DOCUMENTO.search(label + " " + urlsplit(dest).path)
        if documento or puntos_seccion(label) >= 2:
            enlaces.setdefault(dest, {"titulo": label[:250], "url": dest})
            if len(enlaces) >= 40:
                break
    return {"titulo": " ".join(title.get_text(" ").split())[:500] if title else "",
            "ofertas_estructuradas": ofertas[:20], "enlaces": list(enlaces.values())}


def puntos_seccion(titulo: str) -> int:
    if NO_SECCION.search(titulo):
        return 0
    if SECCION.search(titulo):
        return 3
    if SECCION_CLARA.search(titulo):
        return 2
    return 1 if EMPLEO.search(titulo) else 0


def seccion_empleo(enlaces: list[dict], final: str) -> str | None:
    """El enlace del mismo host que más parece una sección de empleo, si llega al mínimo; en empate, el primero."""
    sin_barra = lambda u: urlsplit(u)._replace(path=urlsplit(u).path.rstrip("/")).geturl()  # noqa: E731
    validos = [e for e in enlaces if sin_barra(e["url"]) != sin_barra(final)
               and urlsplit(e["url"]).netloc == urlsplit(final).netloc
               and not urlsplit(e["url"]).path.lower().endswith((".pdf", ".doc", ".docx"))]
    mejor = max(validos, key=lambda e: puntos_seccion(e["titulo"]), default=None)
    return mejor["url"] if mejor and puntos_seccion(mejor["titulo"]) >= 2 else None


class Limite(Exception):
    pass


class NoRedirigir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # cada destino se comprueba antes de abrirlo


def publica(url: str) -> None:
    """Los enlaces de un catálogo externo solo pueden apuntar a servidores públicos."""
    if not url_normal(url):
        raise ValueError("URL no admitida")
    host = urlsplit(url).hostname
    addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError("El destino no es una dirección pública")


class Cliente:
    """Presupuesto total (incluye robots y redirecciones), pausa por host y sin reintentos inmediatos."""
    def __init__(self, max_peticiones: int, pausa: float = 15, sleep=time.sleep):
        self.max = max_peticiones
        self.pausa = pausa
        self.sleep = sleep
        self.peticiones = 0
        self.robots = {}
        self.a_https = set()  # hosts cuyo robots.txt redirige de http a https: sus páginas se piden ya por https
        self.ultimas = {}
        self.por_host = {}
        self.opener = urllib.request.build_opener(NoRedirigir())

    def pedir(self, url: str):
        host = urlsplit(url).netloc
        if self.peticiones >= self.max or self.por_host.get(host, 0) >= 4:
            raise Limite("Presupuesto total o límite de cuatro peticiones por host alcanzado")
        publica(url)
        robots = self.robots.get(host)
        demora = max(self.pausa, robots.crawl_delay(AGENTE) or 0) if robots else self.pausa
        if robots and (rate := robots.request_rate(AGENTE)):
            demora = max(demora, rate.seconds / rate.requests)
        espera = self.ultimas.get(host, 0) + demora - time.monotonic()
        if espera > 0:
            self.sleep(espera)
        self.peticiones += 1
        self.por_host[host] = self.por_host.get(host, 0) + 1
        try:
            return self.opener.open(urllib.request.Request(url, headers=CABECERAS), timeout=30)
        except urllib.error.URLError as error:
            if isinstance(error.reason, ssl.SSLCertVerificationError):
                # Cadena de certificados incompleta en el servidor: el navegador la completa, reintentar no.
                raise ValueError(f"Certificado no verificable ({error.reason.verify_message}); "
                                 "revisar en el navegador") from error
            raise
        finally:
            self.ultimas[host] = time.monotonic()

    def permitido(self, url: str) -> bool:
        parts = urlsplit(url)
        host = parts.netloc
        if host not in self.robots:
            robots = urllib.robotparser.RobotFileParser()
            robots_url = f"{parts.scheme}://{host}/robots.txt"
            vistas = set()
            # RFC 9309 §2.3.1.2: hasta cinco redirecciones, aunque cambien de host; las reglas valen para el original.
            for _ in range(6):
                vistas.add(robots_url)
                try:
                    with self.pedir(robots_url) as response:
                        contenido = response.read(256_001)
                        if len(contenido) > 256_000 or b"<html" in contenido.lower():
                            raise ValueError("robots.txt no legible")
                        robots.parse(contenido.decode("utf-8", "replace").splitlines())
                    break
                except urllib.error.HTTPError as error:
                    if error.code in (404, 410):
                        robots.parse([])
                        break
                    if error.code not in (301, 302, 303, 307, 308, 401, 403):
                        raise
                    destino = url_normal(urljoin(robots_url, error.headers.get("Location") or ""))
                    if (error.code in (401, 403) or not destino or destino in vistas
                            or (urlsplit(robots_url).scheme == "https" and urlsplit(destino).scheme != "https")):
                        raise ValueError(f"robots.txt no disponible: HTTP {error.code}") from error
                    if len(vistas) == 1 and urlsplit(destino)[:2] == ("https", host):
                        self.a_https.add(host)
                    robots_url = destino
                except Limite as error:
                    if len(vistas) > 1 and self.peticiones < self.max:
                        # Las redirecciones agotaron las peticiones de un host: reintentarlo cada noche no lo arregla.
                        raise ValueError("robots.txt: sus redirecciones agotan el límite por host; "
                                         "revisar manualmente") from error
                    raise
            else:
                raise ValueError("robots.txt: demasiadas redirecciones")
            self.robots[host] = robots
        return self.robots[host].can_fetch(AGENTE, url)

    def leer(self, url: str) -> tuple[str, str]:
        for _ in range(4):
            if not self.permitido(url):
                raise ValueError("robots.txt no permite consultar esta página")
            if urlsplit(url).scheme == "http" and urlsplit(url).netloc in self.a_https:
                url = urlsplit(url)._replace(scheme="https").geturl()  # ahorra la redirección a https
            try:
                with self.pedir(url) as response:
                    if response.headers.get_content_type() not in ("text/html", "application/xhtml+xml"):
                        raise ValueError("El enlace no es una página HTML; revisar el documento manualmente")
                    body = response.read(MAX_BYTES + 1)
                    if len(body) > MAX_BYTES:
                        raise ValueError("Página mayor de 2 MB; revisar manualmente")
                    return url, body.decode(response.headers.get_content_charset() or "utf-8", "replace")
            except urllib.error.HTTPError as error:
                if error.code in (404, 410):
                    # Enlace muerto del convocante: no se arregla reintentando cada noche.
                    raise ValueError(f"Enlace no disponible: HTTP {error.code}; revisar manualmente") from error
                if error.code not in (301, 302, 303, 307, 308) or not error.headers.get("Location"):
                    raise
                destino = url_normal(urljoin(url, error.headers["Location"]))
                if not destino or (urlsplit(url).scheme == "https" and urlsplit(destino).scheme != "https"):
                    raise ValueError("Redirección no admitida") from error
                url = destino
        raise ValueError("Demasiadas redirecciones")


def explorar(candidatos: list[dict], guardadas: dict, cliente: Cliente, now: datetime, guardar=lambda: None) -> dict:
    """`errores` cuenta solo los primeros fallos de red (los que hacen fallar la ejecución); `avisos`, los segundos."""
    resumen = {"consultadas": 0, "errores": 0, "avisos": 0, "revision_manual": 0}
    # Las nunca visitadas van primero; después las más antiguas, sin monopolio del primer dominio.
    candidatos = sorted(candidatos, key=lambda c: (guardadas.get(c["url"], {}).get("consultada", ""),
                                                 c["dominio_coincide"], c["url"]))
    for item in candidatos:
        guardadas[item["url"]] = {**guardadas.get(item["url"], {}), **item}
    for item in candidatos:
        url = item["url"]
        anterior = guardadas.get(url, {})
        dias = 1 if anterior.get("estado") == "error" else 7
        if anterior.get("consultada", "")[:10] > (now.date() - timedelta(days=dias)).isoformat():
            continue
        if cliente.peticiones >= cliente.max:
            break
        try:
            final, html = cliente.leer(url)
            datos = analizar(html, final)
            # Un paso adicional como máximo, dentro del mismo host y solo hacia una sección de empleo.
            seguir = seccion_empleo(datos["enlaces"], final)
            for key in ("error", "seccion_empleo", "seguimiento_pendiente"):
                guardadas[url].pop(key, None)
            guardadas[url].update(estado="leida", url_final=final, fallos_consecutivos=0, **datos)
            if seguir and not datos["ofertas_estructuradas"]:
                try:
                    siguiente, body = cliente.leer(seguir)
                    guardadas[url]["seccion_empleo"] = {"url": siguiente, **analizar(body, siguiente)}
                except (ValueError, OSError, Limite) as error:
                    guardadas[url]["seguimiento_pendiente"] = str(error)
        except Limite:
            continue  # queda sin fecha ni fallo: se intentará con el presupuesto de otra noche
        except ValueError as error:
            guardadas[url].update(estado="revision_manual", error=str(error), fallos_consecutivos=0)
            resumen["revision_manual"] += 1
        except (OSError, LookupError) as error:
            # Un error no se reintenta el mismo día, así que cada fallo es de un día distinto. Lo que ya estaba en
            # «error» antes del contador cuenta como un fallo.
            fallos = guardadas[url].get("fallos_consecutivos", int(guardadas[url].get("estado") == "error")) + 1
            if fallos >= FALLOS_REVISION:
                motivo = f"{fallos} fallos de red seguidos, en días distintos; revisar manualmente. Último: {error}"
                guardadas[url].update(estado="revision_manual", error=motivo)
                resumen["revision_manual"] += 1
            else:
                guardadas[url].update(estado="error", error=str(error))
                resumen["errores" if fallos == 1 else "avisos"] += 1
            guardadas[url]["fallos_consecutivos"] = fallos
            print(f"AVISO {url}: {fallos}.º fallo de red seguido ({error})", file=sys.stderr)
        guardadas[url]["consultada"] = now.isoformat(timespec="seconds")
        resumen["consultadas"] += 1
        guardar()
    guardar()
    return resumen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max", type=int, default=20, help="peticiones totales, incluyendo robots.txt")
    parser.add_argument("--pausa", type=float, default=15)
    args = parser.parse_args()
    if args.max < 0 or args.pausa < 0:
        parser.error("El presupuesto y la pausa no pueden ser negativos")
    try:
        ofertas, procesos = informe._api("ofertas.json"), informe._api("procesos.json")
    except (OSError, ValueError) as error:
        # Sin la API no se pueden omitir los enlaces ya publicados y dominio_coincide saldría falso en todas.
        print(f"AVISO sin la API del portal: esta noche no se exploran originales ({error})", file=sys.stderr)
        return 0
    fichas = [_load(p, {}) for p in sorted((DATOS / "fichas").glob("*.json"))]
    candidatos = candidatas(fichas, ofertas, procesos, _load(DATOS / "criterios.json", {}),
                           datetime.now(timezone.utc).date())
    guardadas = _load(DATOS / "originales.json", {})
    cliente = Cliente(args.max, args.pausa)
    resumen = explorar(candidatos, guardadas, cliente, datetime.now(timezone.utc),
                       guardar=lambda: _save(DATOS / "originales.json", guardadas))
    print(json.dumps({**resumen, "candidatas": len(candidatos), "peticiones": cliente.peticiones}, ensure_ascii=False))
    return 1 if resumen["errores"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
