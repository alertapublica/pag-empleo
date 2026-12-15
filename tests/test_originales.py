import io
import json
import ssl
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from unittest.mock import patch

import informe
import originales

NOW = datetime(2026, 11, 15, tzinfo=timezone.utc)


def ficha(ref=1, organo="Fundación Pública de Investigación", url="https://ente.es/empleo"):
    return {"ref": ref, "url": f"https://pag.es/{ref}", "titulo": "Personal investigador",
            "campos": {"Órgano convocante": organo, "Tipo de personal": "PERSONAL LABORAL"},
            "plazo_fin": "2026-11-27", "secciones": {"Más información": {"enlaces": [url]}}}


class CandidatasTest(unittest.TestCase):
    def test_deduplica_urls_y_no_descarta_por_dominio_compartido(self):
        ofertas = {"ofertas": [{"url": "https://ente.es/otra-oferta", "titulo": "Personal investigador",
                                 "empresa": "Fundación Pública de Investigación"}]}
        result = originales.candidatas([ficha(), ficha(2)], ofertas, {}, {}, NOW.date())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["referencias"], [1, 2])
        self.assertTrue(result[0]["dominio_coincide"])
        self.assertFalse(originales.candidatas([ficha(url="https://ente.es/otra-oferta")], ofertas, {}, {}, NOW.date()))

    def test_url_generica_ya_publicada_no_oculta_otro_convocante_o_puesto(self):
        ofertas = {"ofertas": [{"url": "https://ente.es/empleo", "titulo": "Personal investigador",
                                 "empresa": "Otra Fundación"}]}
        self.assertTrue(originales.candidatas([ficha()], ofertas, {}, {}, NOW.date()))
        ofertas["ofertas"][0].update(empresa="Fundación Pública de Investigación", titulo="Administrativo")
        self.assertTrue(originales.candidatas([ficha()], ofertas, {}, {}, NOW.date()))

    def test_interes_excluye_administraciones_y_permite_criterios_explicitos(self):
        for nombre in ("Ayuntamiento de Linares", "Universitat de València", "Consejería de Agricultura"):
            self.assertFalse(originales.interesa(ficha(organo=nombre), {}))
        self.assertTrue(originales.interesa(ficha(organo="SANDETEL"), {}))
        self.assertTrue(originales.interesa(ficha(organo="Universitat de València"),
                                           {"incluir_organos": ["Universitat de València"]}))
        self.assertFalse(originales.interesa(ficha(), {"excluir_organos": ["fundacion publica de investigacion"]}))

    def test_ente_adscrito_a_un_ministerio_por_el_dominio_de_su_web(self):
        hacienda = "Ministerio de Hacienda"
        for url in ("https://sede.agenciatributaria.gob.es/x", "https://ips.redsara.es/x", "https://www.inap.es/x"):
            self.assertFalse(originales.interesa(ficha(organo=hacienda, url=url), {}))
        zona_franca = ficha(organo=hacienda, url="https://www.zonafrancacadiz.com/empleo")
        zona_franca["campos"]["Tipo de personal"] = "PERSONAL FUNCIONARIO"  # el PAG etiqueta mal; cuenta como ente
        self.assertTrue(originales.interesa(zona_franca, {}))
        self.assertEqual(originales.entes_adscritos(ficha(organo=hacienda, url="https://sede.airef.es/a")), ["airef.es"])
        # Fuera de los ministerios sigue mandando el nombre: los ayuntamientos no tienen un dominio común.
        self.assertFalse(originales.interesa(ficha(organo="Ayuntamiento de Granada"), {}))

    def test_entidad_de_interes_aunque_el_pag_etiquete_otro_personal(self):
        f = ficha()
        f["campos"]["Tipo de personal"] = "OTRO"
        self.assertTrue(originales.interesa(f, {}))

    def test_cerradas_y_enlaces_no_web_no_se_exploran(self):
        f = ficha()
        f["plazo_fin"] = "2026-10-01"
        self.assertFalse(originales.candidatas([f], {}, {}, {}, NOW.date()))
        for url in ("mailto:empleo@ente.es", "file:///etc/passwd", "https://usuario:clave@ente.es/", "https://ente.es:8443/"):
            self.assertIsNone(originales.url_normal(url))


class AnalizarTest(unittest.TestCase):
    def test_extrae_jobposting_y_enlaces_sin_listas_de_personas_ni_cuerpo(self):
        html = '''<title>Convocatorias de la fundación</title>
        <script type="application/ld+json">{"@graph":[{"@type":"JobPosting","title":"Técnico",
        "validThrough":"2026-11-28T12:00:00+01:00","hiringOrganization":{"name":"Fundación"},
        "description":"Texto que no se guarda"}]}</script>
        <a href="/bases.pdf">Bases de la convocatoria</a>
        <a href="/admitidos.pdf">Convocatoria: lista de admitidos</a>
        <a href="mailto:rrhh@ente.es">Solicitudes</a>
        <a href="/empleo">Ofertas de empleo</a>'''
        datos = originales.analizar(html, "https://ente.es/")
        self.assertEqual(datos["ofertas_estructuradas"][0]["validThrough"], "2026-11-28T12:00:00+01:00")
        self.assertEqual(datos["ofertas_estructuradas"][0]["convocante"], "Fundación")
        self.assertEqual([e["url"] for e in datos["enlaces"]], ["https://ente.es/bases.pdf", "https://ente.es/empleo"])
        self.assertNotIn("Texto que no se guarda", json.dumps(datos))

    def test_microdatos_y_jsonld_invalido_no_impiden_leer(self):
        html = '''<script type="application/ld+json">{roto}</script>
        <div itemtype="https://schema.org/JobPosting"><h1 itemprop="title">Analista</h1>
        <meta itemprop="validThrough" content="2026-11-28"></div>'''
        self.assertEqual(originales.analizar(html, "https://ente.es/")["ofertas_estructuradas"],
                         [{"title": "Analista", "validThrough": "2026-11-28"}])

    def test_listado_con_titulo_vacio_y_puestos_sin_la_palabra_empleo(self):
        # SuccessFactors puede dejar <title> vacío: el nombre de la categoría está en h1.
        html = '''<title></title><h1></h1><h1>Ofertas de empleo</h1>
        <a href="/job/Analista/123/">Analista</a><a href="/privacidad">Privacidad</a>'''
        datos = originales.analizar(html, "https://empleo.ente.es/")
        self.assertEqual(datos["titulo"], "Ofertas de empleo")
        self.assertEqual([e["url"] for e in datos["enlaces"]], ["https://empleo.ente.es/job/Analista/123/"])


def response(body, content_type="text/html"):
    r = io.BytesIO(body.encode())
    r.headers = Message()
    r.headers["Content-Type"] = content_type
    return r


def redirige(destino, code=301):
    headers = Message()
    headers["Location"] = destino
    return urllib.error.HTTPError("", code, "redirect", headers, None)


class ClienteTest(unittest.TestCase):
    def test_respeta_robots_y_cuenta_su_peticion(self):
        cliente = originales.Cliente(4, 0)
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", return_value=response(
                "User-agent: pag-empleo\nDisallow: /privado\n", "text/plain")) as abrir:
            with self.assertRaisesRegex(ValueError, "robots.txt no permite"):
                cliente.leer("https://ente.es/privado")
        self.assertEqual((cliente.peticiones, abrir.call_count), (1, 1))

    def test_presupuesto_incluye_robots_y_no_se_excede(self):
        cliente = originales.Cliente(1, 0)
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", return_value=response(
                "User-agent: *\nAllow: /\n", "text/plain")) as abrir:
            with self.assertRaises(originales.Limite):
                cliente.leer("https://ente.es/empleo")
        self.assertEqual((cliente.peticiones, abrir.call_count), (1, 1))

    def test_robots_redirigido_de_http_a_https_se_sigue(self):
        cliente = originales.Cliente(4, 0)
        replies = [redirige("https://www.airef.es/robots.txt"), response("User-agent: *\nAllow: /", "text/plain"),
                   response("<title>AIReF</title>")]
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies) as abrir:
            self.assertEqual(cliente.leer("http://www.airef.es/")[0], "https://www.airef.es/")
        # La página se pide ya por https: la redirección del robots.txt lo anunció y así sobra una petición.
        self.assertEqual([c.args[0].full_url for c in abrir.call_args_list],
                         ["http://www.airef.es/robots.txt", "https://www.airef.es/robots.txt", "https://www.airef.es/"])

    def test_robots_redirigido_a_otro_host_aplica_sus_reglas_al_original(self):
        cliente = originales.Cliente(4, 0)
        replies = [redirige("https://www.ente.es/robots.txt", 307),
                   response("User-agent: *\nDisallow: /privado", "text/plain")]
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies):
            with self.assertRaisesRegex(ValueError, "robots.txt no permite"):
                cliente.leer("https://ente.es/privado")
        self.assertEqual(list(cliente.robots), ["ente.es"])

    def test_robots_redirigido_no_baja_a_http_ni_vuelve_sobre_si_ni_acepta_html(self):
        casos = [([redirige("http://ente.es/robots.txt")], "HTTP 301"),
                 ([redirige("https://www.ente.es/robots.txt"), redirige("https://ente.es/robots.txt")], "HTTP 301"),
                 ([redirige("https://web.ente.es/buscador"), response("<html><title>Buscador</title>")],
                  "no legible")]
        for replies, error in casos:
            cliente = originales.Cliente(6, 0)
            with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies):
                with self.assertRaisesRegex(ValueError, error):
                    cliente.leer("https://ente.es/")

    def test_robots_cuyas_redirecciones_agotan_el_host_queda_para_revision(self):
        cliente = originales.Cliente(10, 0)
        replies = [redirige(f"https://ente.es/robots{n}.txt") for n in range(4)]
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies):
            with self.assertRaisesRegex(ValueError, "límite por host"):
                cliente.leer("https://ente.es/")

    def test_redireccion_revalida_el_robots_del_destino(self):
        cliente = originales.Cliente(6, 0)
        headers = Message()
        headers["Location"] = "https://otro.es/prohibido"
        redireccion = urllib.error.HTTPError("https://ente.es/", 302, "redirect", headers, None)
        replies = [response("User-agent: *\nAllow: /", "text/plain"), redireccion,
                   response("User-agent: *\nDisallow: /prohibido", "text/plain")]
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies) as abrir:
            with self.assertRaisesRegex(ValueError, "robots.txt no permite"):
                cliente.leer("https://ente.es/")
        self.assertEqual(abrir.call_count, 3)

    def test_enlace_muerto_queda_para_revision_sin_ser_un_fallo_de_red(self):
        cliente = originales.Cliente(4, 0)
        no_existe = urllib.error.HTTPError("https://ente.es/empleo", 404, "", Message(), None)
        replies = [response("User-agent: *\nAllow: /", "text/plain"), no_existe]
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies):
            candidatos = originales.candidatas([ficha(url="https://ente.es/empleo")], {}, {}, {}, NOW.date())
            guardadas = {}
            resumen = originales.explorar(candidatos, guardadas, cliente, NOW)
        self.assertEqual((resumen["errores"], resumen["revision_manual"]), (0, 1))
        self.assertIn("HTTP 404", guardadas["https://ente.es/empleo"]["error"])

    def test_certificado_no_verificable_queda_para_revision_sin_ser_un_fallo_de_red(self):
        cliente = originales.Cliente(4, 0)
        certificado = ssl.SSLCertVerificationError(1, "certificate verify failed")
        certificado.verify_message = "unable to get local issuer certificate"
        with patch.object(originales, "publica"), \
                patch.object(cliente.opener, "open", side_effect=urllib.error.URLError(certificado)):
            candidatos = originales.candidatas([ficha(url="https://sede.ente.es/")], {}, {}, {}, NOW.date())
            guardadas = {}
            resumen = originales.explorar(candidatos, guardadas, cliente, NOW)
        self.assertEqual((resumen["errores"], resumen["revision_manual"]), (0, 1))
        self.assertIn("Certificado no verificable", guardadas["https://sede.ente.es/"]["error"])

    def test_un_pdf_no_se_descarga_como_html(self):
        cliente = originales.Cliente(4, 0)
        replies = [response("User-agent: *\nAllow: /", "text/plain"), response("PDF", "application/pdf")]
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies):
            with self.assertRaisesRegex(ValueError, "no es una página HTML"):
                cliente.leer("https://ente.es/bases.pdf")

    def test_rechaza_redes_privadas(self):
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 80))]):
            with self.assertRaisesRegex(ValueError, "dirección pública"):
                originales.publica("https://interno.es/")

    def test_pausa_y_crawl_delay_del_servidor(self):
        pausas = []
        cliente = originales.Cliente(4, 0, sleep=pausas.append)
        replies = [response("User-agent: *\nCrawl-delay: 20\nAllow: /", "text/plain"), response("<title>Empleo</title>")]
        with patch.object(originales, "publica"), patch.object(cliente.opener, "open", side_effect=replies), \
                patch("time.monotonic", return_value=100):
            cliente.leer("https://ente.es/")
        self.assertEqual(pausas, [20])


class ExplorarTest(unittest.TestCase):
    def test_sigue_solo_una_seccion_y_no_repite_la_lectura_en_la_semana(self):
        class Fake:
            max = 20
            peticiones = 0
            def leer(self, url):
                self.peticiones += 1
                return url, '<title>Empleo</title><a href="/empleo">Ofertas de empleo</a>'
        candidatos = originales.candidatas([ficha(url="https://ente.es/")], {}, {}, {}, NOW.date())
        guardadas, cliente = {}, Fake()
        originales.explorar(candidatos, guardadas, cliente, NOW)
        self.assertEqual(cliente.peticiones, 2)
        self.assertIn("seccion_empleo", guardadas["https://ente.es/"])
        originales.explorar(candidatos, guardadas, cliente, NOW)
        self.assertEqual(cliente.peticiones, 2)
        informe_texto = informe.build([ficha(url="https://ente.es/")], set(), NOW.date(), guardadas)
        self.assertIn("Sección de empleo consultada", informe_texto)
        self.assertIn("no confirma cobertura", informe_texto)

    def test_no_sigue_enlaces_de_tasas_ni_genericos(self):
        # Agencia Tributaria Canaria: el único enlace «de empleo» era el pago de la tasa de inscripción.
        class Fake:
            max = 20
            peticiones = 0
            def leer(self, url):
                self.peticiones += 1
                return url, ('<title>Trámite</title><a href="/mod700/formulario.jsp">Modelo 700: Concepto 411 '
                             'abono de tasas por la inscripción en la convocatoria</a>')
        candidatos = originales.candidatas([ficha(url="https://sede.ente.es/tramite/8965")], {}, {}, {}, NOW.date())
        guardadas, cliente = {}, Fake()
        originales.explorar(candidatos, guardadas, cliente, NOW)
        self.assertEqual(cliente.peticiones, 1)
        self.assertNotIn("seccion_empleo", guardadas["https://sede.ente.es/tramite/8965"])

    def test_elige_la_seccion_de_empleo_por_puntos(self):
        final = "https://www.aragon.es/tramite/iacs"
        def mejor(*titulos):
            return originales.seccion_empleo(
                [{"titulo": t, "url": f"https://www.aragon.es/{i}"} for i, t in enumerate(titulos)], final)
        # aragon.es: «Empleo público» antes que el tema genérico y que una bolsa; el genérico solo no basta.
        self.assertEqual(mejor("Empleo, empresa y otras entidades", "Bolsa de empleo y temporal",
                               "Trámites de Empleo, empresa y otras entidades", "Empleo público"),
                         "https://www.aragon.es/3")
        self.assertIsNone(mejor("Empleo, empresa y otras entidades"))
        # Nombres claros, pero no los habituales: en empate, el primero de la página.
        self.assertEqual(mejor("Convocatorias oposiciones", "Empleo", "Bolsas de empleo"), "https://www.aragon.es/1")
        self.assertEqual(mejor("Ver histórico de ofertas de empleo recientes", "Procesos selectivos finalizados"),
                         "https://www.aragon.es/0")
        # Una convocatoria suelta, la propia página con «/» final y otro host no son una sección.
        self.assertIsNone(originales.seccion_empleo([
            {"titulo": "Convocatoria del proceso selectivo para cubrir una plaza", "url": final + "/5115"},
            {"titulo": "Ofertas de trabajo", "url": final + "/"},
            {"titulo": "Trabaja con nosotros", "url": "https://www.otro.es/empleo"}], final))
        self.assertIsNone(originales.seccion_empleo([{"titulo": "Empleo", "url": "https://ente.es/empleo/?q=1"}],
                                                    "https://ente.es/empleo?q=1"))

    def test_la_seccion_se_elige_entre_todos_los_enlaces(self):
        # «Trabaja con nosotros» no encaja con DOCUMENTO y «Empleo público» llega tras 30 convocatorias.
        html = ("<title>Ente</title>" + "".join(f'<a href="/convocatoria-{i}">Convocatoria {i}</a>' for i in range(35))
                + '<a href="/trabaja-con-nosotros">Trabaja con nosotros</a>'
                + '<a href="/empleo-publico">Empleo público</a><a href="/aviso-legal">Aviso legal</a>')
        datos = originales.analizar(html, "https://ente.es/")
        self.assertEqual(len(datos["enlaces"]), 32)
        self.assertEqual(originales.seccion_empleo(datos["enlaces"], "https://ente.es/"),
                         "https://ente.es/trabaja-con-nosotros")

    def test_error_en_una_web_no_impide_la_siguiente_ni_borra_resultados_previos(self):
        class Fake:
            max = 20
            peticiones = 0
            def leer(self, url):
                self.peticiones += 1
                if "malo" in url:
                    raise TimeoutError("servidor no disponible")
                return url, "<title>Convocatoria</title>"
        candidatos = originales.candidatas([ficha(url="https://malo.es/"), ficha(2, url="https://bueno.es/")],
                                           {}, {}, {}, NOW.date())
        guardadas = {"https://malo.es/": {"titulo": "Última lectura válida"}}
        resumen = originales.explorar(candidatos, guardadas, Fake(), NOW)
        self.assertEqual(resumen, {"consultadas": 2, "errores": 1, "avisos": 0, "revision_manual": 0})
        self.assertEqual(guardadas["https://bueno.es/"]["estado"], "leida")
        self.assertEqual(guardadas["https://malo.es/"]["titulo"], "Última lectura válida")

    def test_fallos_de_red_seguidos_rojo_aviso_y_revision_manual(self):
        class Fake:
            max = 20
            peticiones = 0
            def leer(self, url):
                self.peticiones += 1
                raise TimeoutError("servidor no disponible")
        candidatos = originales.candidatas([ficha()], {}, {}, {}, NOW.date())
        url = candidatos[0]["url"]
        guardadas, cliente = {}, Fake()
        cuentas = []
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            for dia in (0, 0, 1, 2, 3, 9):  # el día 0 dos veces; el 3, antes de la revisión semanal
                resumen = originales.explorar(candidatos, guardadas, cliente, NOW + timedelta(days=dia))
                cuentas.append((resumen["errores"], resumen["avisos"], resumen["revision_manual"]))
        self.assertEqual(cuentas, [(1, 0, 0), (0, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0), (0, 0, 1)])
        self.assertEqual(cliente.peticiones, 4)
        self.assertEqual((guardadas[url]["estado"], guardadas[url]["fallos_consecutivos"]), ("revision_manual", 4))
        self.assertIn("revisar manualmente. Último: servidor no disponible", guardadas[url]["error"])
        self.assertIn("2.º fallo de red seguido", stderr.getvalue())

    def test_contador_sin_presupuesto_tras_exito_y_con_errores_anteriores(self):
        class Fake:
            max = 20
            peticiones = 0
            def __init__(self, resultado=None):
                self.resultado = resultado
            def leer(self, url):
                self.peticiones += 1
                if self.resultado:
                    raise self.resultado
                return url, "<title>Convocatoria</title>"
        candidatos = originales.candidatas([ficha()], {}, {}, {}, NOW.date())
        url = candidatos[0]["url"]
        ayer = (NOW - timedelta(days=1)).isoformat(timespec="seconds")
        # Una noche sin presupuesto no suma ni reinicia, y la URL sigue pendiente de consulta.
        guardadas = {url: {"estado": "error", "fallos_consecutivos": 2, "consultada": ayer}}
        originales.explorar(candidatos, guardadas, Fake(originales.Limite("sin presupuesto")), NOW)
        self.assertEqual((guardadas[url]["fallos_consecutivos"], guardadas[url]["consultada"]), (2, ayer))
        # Un éxito o una revisión manual directa cortan la racha.
        for resultado, estado in ((None, "leida"), (ValueError("robots.txt no permite consultar"), "revision_manual")):
            guardadas = {url: {"estado": "error", "fallos_consecutivos": 2, "consultada": ayer}}
            originales.explorar(candidatos, guardadas, Fake(resultado), NOW)
            self.assertEqual(guardadas[url]["estado"], estado)
            self.assertEqual(guardadas[url]["fallos_consecutivos"], 0)
        # Lo que ya estaba en «error» antes del contador cuenta como un fallo: el siguiente solo avisa.
        guardadas = {url: {"estado": "error", "error": "timed out", "consultada": ayer}}
        with patch("sys.stderr", new_callable=io.StringIO):
            resumen = originales.explorar(candidatos, guardadas, Fake(TimeoutError("timed out")), NOW)
        self.assertEqual((resumen["errores"], resumen["avisos"], guardadas[url]["fallos_consecutivos"]), (0, 1, 2))

    def test_robots_no_permitido_queda_para_revision_sin_ser_un_fallo_de_red(self):
        class Fake:
            max = 20
            peticiones = 0
            def leer(self, url):
                self.peticiones += 1
                raise ValueError("robots.txt no permite consultar esta página")
        candidatos = originales.candidatas([ficha()], {}, {}, {}, NOW.date())
        guardadas = {}
        resumen = originales.explorar(candidatos, guardadas, Fake(), NOW)
        self.assertEqual(resumen["errores"], 0)
        self.assertEqual(guardadas[candidatos[0]["url"]]["estado"], "revision_manual")

    def test_sin_presupuesto_se_conservan_todas_las_candidatas_para_el_informe(self):
        class Fake:
            max = 0
            peticiones = 0
        candidatos = originales.candidatas([ficha(), ficha(2, url="https://otro.es/")], {}, {}, {}, NOW.date())
        guardadas = {}
        originales.explorar(candidatos, guardadas, Fake(), NOW)
        self.assertEqual(len(guardadas), 2)
        self.assertNotIn("consultada", guardadas[candidatos[0]["url"]])


class MainTest(unittest.TestCase):
    def test_sin_api_del_portal_se_salta_la_noche_sin_tocar_los_datos(self):
        for error in (urllib.error.URLError("caída"), json.JSONDecodeError("vacía", "", 0)):
            with self.subTest(error=error), patch.object(informe, "_api", side_effect=error), \
                    patch.object(originales, "_load") as load, patch.object(originales, "_save") as save, \
                    patch("sys.argv", ["originales.py"]), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(originales.main(), 0)
                load.assert_not_called()
                save.assert_not_called()
                self.assertIn("esta noche no se exploran originales", stderr.getvalue())

    def test_solo_el_primer_fallo_de_red_pone_la_noche_en_rojo(self):
        class Fake:
            max, peticiones = 20, 0
            def __init__(self, *args):
                pass
            def leer(self, url):
                raise TimeoutError("servidor no disponible")
        candidato = {"url": "https://ente.es/", "organos": ["Ente"], "referencias": [1], "dominio_coincide": False}
        ayer = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
        for anterior, codigo in (({}, 1), ({"estado": "error", "fallos_consecutivos": 1, "consultada": ayer}, 0),
                                 ({"estado": "error", "fallos_consecutivos": 2, "consultada": ayer}, 0)):
            guardadas = {"https://ente.es/": anterior} if anterior else {}
            cargar = lambda path, default: guardadas if path.name == "originales.json" else default  # noqa: E731
            with self.subTest(anterior=anterior), patch.object(informe, "_api", return_value={}), \
                    patch.object(originales, "candidatas", return_value=[dict(candidato)]), \
                    patch.object(originales, "_load", side_effect=cargar), patch.object(originales, "_save"), \
                    patch.object(originales, "Cliente", Fake), patch("sys.argv", ["originales.py"]), \
                    patch("sys.stdout", new_callable=io.StringIO), patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(originales.main(), codigo)


if __name__ == "__main__":
    unittest.main()
