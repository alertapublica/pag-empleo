import json
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

import cido
from pag import LayoutError

FIXTURES = Path(__file__).parent / "fixtures"
CRITERIOS = json.loads((Path(__file__).parent.parent / "datos" / "criterios.json").read_text(encoding="utf-8"))
AHORA = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def items() -> dict[int, dict]:
    return {i["id"]: i for i in cido.parse_rss(fixture("cido-rss.xml"))}


class RssTest(unittest.TestCase):
    def test_elementos_literales(self):
        todos = items()
        self.assertEqual(len(todos), 11)
        uab = todos[22609806]
        self.assertEqual(uab["ens"], "Universitat Autònoma de Barcelona (UAB)")
        self.assertEqual(uab["referencia"], "20261203O60")
        self.assertEqual(uab["publicada"], "2026-12-03")
        self.assertTrue(uab["titulo"].startswith("1 plaça de Tècnic especialista de suport a la recerca"))
        self.assertTrue(uab["url"].startswith("https://cido.diba.cat/oposicions/22609806/"))

    def test_entidades_en_el_titulo(self):
        xml = fixture("cido-rss.xml").replace("<![CDATA[1 plaça de Tècnic de Serveis Públics]]>",
                                              "<![CDATA[Borsa&nbsp;de treball de places d&#39;Infermer]]>")
        corbera = next(i for i in cido.parse_rss(xml) if i["id"] == 22498758)
        self.assertEqual(corbera["titulo"], "Borsa de treball de places d'Infermer")
        self.assertEqual(cido.motivo_exclusion("Consorci Sanitari de Terrassa", corbera["titulo"], CRITERIOS), "bolsa")

    def test_rss_roto_o_sin_ens(self):
        with self.assertRaises(LayoutError):
            cido.parse_rss("<html>mantenimiento</html")
        with self.assertRaises(LayoutError):
            cido.parse_rss("<rss><channel><item><title>x</title><link>http://cido.diba.cat/oposicions/1/x</link>"
                           "<description>sin ente</description></item></channel></rss>")
        with self.assertRaises(LayoutError):
            cido.parse_rss("<rss><channel><item><title>x</title><link>http://169.254.169.254/oposicions/1/x</link>"
                           "<description><p><strong>Ens:</strong> Ens</p></description></item></channel></rss>")

    def test_solo_urls_y_redirecciones_del_cido(self):
        self.assertTrue(cido.del_cido("http://CIDO.diba.cat/oposicions/1/x"))
        self.assertTrue(cido.del_cido("https://cido.diba.cat:443/oposicions/1/x"))
        self.assertFalse(cido.del_cido("ftp://cido.diba.cat/oposicions/1/x"))
        self.assertFalse(cido.del_cido("https://cido.diba.cat.example/oposicions/1/x"))
        handler, request = cido.SoloCido(), urllib.request.Request("https://cido.diba.cat/oposicions/1/x")
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(request, None, 302, "Found", {}, "http://169.254.169.254/latest/")
        self.assertEqual(handler.redirect_request(request, None, 302, "Found", {}, "https://cido.diba.cat/oposicions/1/y")
                         .full_url, "https://cido.diba.cat/oposicions/1/y")


class CriteriosTest(unittest.TestCase):
    def motivo(self, ens, titulo="1 plaça de Tècnic", criterios=CRITERIOS):
        return cido.motivo_exclusion(ens, titulo, criterios)

    def test_entes_fuera(self):
        for ens in ("Ajuntament de Corbera de Llobregat", "Ajuntament de Palau-solità i Plegamans",
                    "Consell Comarcal del Segrià", "Diputació de Girona", "Ministerio de Defensa",
                    "Generalitat de Catalunya - Departament de Salut", "Àrea Metropolitana de Barcelona (AMB)",
                    "Entitat Municipal Descentralitzada de Jesús", "Universitat Internacional de Catalunya (UIC)",
                    "Universitat de Vic (UVic)"):
            self.assertEqual(self.motivo(ens), "ens", ens)

    def test_entes_dentro(self):
        for ens in ("Ajuntament de Barcelona - Barcelona Activa, SA", "Diputació de Barcelona - Institut del Teatre",
                    "Generalitat de Catalunya - Agència Catalana de la Joventut",
                    "Ministerio de Ciencia, Innovación y Universidades - Consejo Superior de Investigaciones "
                    "Científicas (CSIC) - Institut de Ciències del Mar (ICM)",
                    "Universitat Oberta de Catalunya (UOC)", "Universitat de Barcelona (UB)",
                    "Àrea Metropolitana de Barcelona (AMB) - Transports de Barcelona, SA",
                    "Consorci Sanitari de Terrassa"):
            self.assertIsNone(self.motivo(ens), ens)

    def test_profesorado_solo_en_universidades(self):
        self.assertEqual(self.motivo("Universitat de Girona (UdG)", "1 plaça de Professor associat per a l'Àrea"),
                         "profesorado")
        self.assertEqual(self.motivo("Universitat de Vic (UVic)", "1 plaça de PDI associat"), "ens")
        self.assertEqual(self.motivo("Universitat Oberta de Catalunya (UOC)", "1 plaça de Professor de l'àmbit"),
                         "profesorado")
        self.assertIsNone(self.motivo("Consorci de l'Auditori i l'Orquestra", "2 places de Professor músic de banda"))
        # Investigación, prácticas y predoctorales entran.
        for titulo in ("1 plaça d'Investigador postdoctoral", "1 plaça de Pràctiques a l'Àrea de Comunicació",
                       "1 plaça d'Investigador predoctoral en formació"):
            self.assertIsNone(self.motivo("Universitat de Barcelona (UB)", titulo), titulo)

    def test_bolsas_en_cualquier_ente(self):
        self.assertEqual(self.motivo("Universitat Rovira i Virgili (URV)",
                                     "Borsa de places de Professor substitut - Departament de Psicologia"),
                         "profesorado")
        self.assertEqual(self.motivo("Consorci Sanitari de Terrassa", "Borsa de treball de places d'Infermer"),
                         "bolsa")
        self.assertIsNone(self.motivo("Consorci Sanitari de Terrassa", "1 plaça de Tècnic de la Borsa de Valors"))

    def test_incluir_prevalece_sobre_ente_pero_no_sobre_titulo(self):
        criterios = {"cido": dict(CRITERIOS["cido"], incluir_entes=["ministerio de defensa"])}
        self.assertIsNone(self.motivo("Ministerio de Defensa", criterios=criterios))
        self.assertEqual(self.motivo("Ministerio de Defensa", "Borsa de treball de places de Fuster", criterios),
                         "bolsa")


class FichaTest(unittest.TestCase):
    def test_uab_con_tablon_de_la_aoc(self):
        f = cido.parse_ficha(fixture("cido-22609806.html"), items()[22609806])
        self.assertEqual(f["ens"], "Universitat Autònoma de Barcelona (UAB)")
        self.assertEqual(f["plazo_fin"], "2026-12-15")
        self.assertEqual(f["estat"], "Termini obert")
        self.assertEqual(f["campos"]["Tipus de personal"], "Laboral temporal")
        self.assertEqual(f["campos"]["Expedient"], "2026PILIFRUA200")
        self.assertTrue(f["campos"]["Grup de titulació o assimilat"].startswith("C1"))
        self.assertEqual(f["enlaces"]["Web de l'ens convocant"], ["https://tauler.seu-e.cat/inici?idEns=11"])
        self.assertEqual(f["publicaciones"], [{
            "fecha": "2026-12-03", "butlleti": "TA", "numero": "0", "descripcion": "Bases específiques. Convocatòria",
            "enlaces": ["https://tauler.seu-e.cat/detall?idEns=11&idEdicte=662753"]}])
        self.assertEqual(cido._hosts(f), {"tauler.seu-e.cat", "seleccio.uab.cat"})

    def test_plazo_sin_time_y_boletines_fuera_de_los_dominios(self):
        upc = cido.parse_ficha(fixture("cido-22595973.html"), items()[22595973])
        self.assertEqual(upc["campos"][cido.PLAZO], "10/12/2026 14:00 h")
        self.assertEqual(upc["plazo_fin"], "2026-12-10")
        agencia = cido.parse_ficha(fixture("cido-21310632.html"), items()[21310632])
        self.assertEqual(agencia["plazo_fin"], "2026-12-14")
        self.assertEqual(len(agencia["publicaciones"]), 2)
        self.assertEqual(cido._hosts(agencia), {"tramits.gencat.cat"})

    def test_plazo_relativo_queda_literal(self):
        html = fixture("cido-22595973.html").replace("10/12/2026 14:00 h", "20 dies hàbils a partir de l'endemà")
        f = cido.parse_ficha(html, items()[22595973])
        self.assertIsNone(f["plazo_fin"])
        self.assertEqual(f["campos"][cido.PLAZO], "20 dies hàbils a partir de l'endemà")

    def test_fecha_dentro_de_un_plazo_relativo_no_es_el_cierre(self):
        html = fixture("cido-22595973.html").replace(
            "10/12/2026 14:00 h", "20 dies hàbils a partir de la publicació del 01/12/2026")
        self.assertIsNone(cido.parse_ficha(html, items()[22595973])["plazo_fin"])

    def test_sin_identificador_o_de_otro_ente(self):
        uab = items()[22609806]
        with self.assertRaises(LayoutError):
            cido.parse_ficha(fixture("cido-22609806.html").replace("<dt>Identificador</dt>", "<dt>Codi</dt>"), uab)
        with self.assertRaises(LayoutError):
            cido.parse_ficha(fixture("cido-22609806.html"), dict(uab, ens="Universitat de Barcelona (UB)"))

    def test_tabla_de_publicaciones_sin_tbody(self):
        html = fixture("cido-21310632.html").replace("<tbody>", "").replace("</tbody>", "")
        f = cido.parse_ficha(html, items()[21310632])
        self.assertEqual([p["butlleti"] for p in f["publicaciones"]], ["DOGC", "DOGC"])

    def test_otra_ficha_o_pagina_sin_ficha(self):
        with self.assertRaises(LayoutError):
            cido.parse_ficha(fixture("cido-22604059.html"), items()[22609806])
        with self.assertRaises(LayoutError):
            cido.parse_ficha("<html><body>No trobat</body></html>", items()[22609806])


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.datos = Path(self.tmp.name)
        self.pedidas = []

    def tearDown(self):
        self.tmp.cleanup()

    def reader(self, url):
        self.pedidas.append(url)
        if url == cido.RSS:
            return fixture("cido-rss.xml")
        ref = int(cido.ID.search(url).group(1))
        if (FIXTURES / f"cido-{ref}.html").exists():
            return fixture(f"cido-{ref}.html")
        raise urllib.error.URLError("sin fixture")

    def run_cido(self, max_peticiones):
        return cido.run(self.datos, max_peticiones, 6, CRITERIOS, reader=self.reader, sleep=lambda s: None, now=AHORA)

    def test_presupuesto_antiguas_primero_y_fallo_reintentable(self):
        resumen = self.run_cido(4)
        # Interesan: Agència (27/11), Barcelona Activa y UPC (1/12), UB (2/12), ICM y UAB (3/12).
        self.assertEqual(resumen["elementos"], 11)
        self.assertEqual(resumen["de_interes"], 6)
        self.assertEqual([u.split("/")[4] for u in self.pedidas[1:]], ["21310632", "22594465", "22595973"])
        self.assertEqual((resumen["peticiones"], resumen["leidas"], resumen["pendientes"]), (4, 2, 4))
        self.assertEqual(len(resumen["errores"]), 1)
        abiertas = json.loads((self.datos / "cido" / "abiertas.json").read_text(encoding="utf-8"))
        self.assertEqual(abiertas["fuera"], {"ens": 3, "profesorado": 2})
        self.assertEqual(len(abiertas["de_interes"]), 6)
        guardada = json.loads((self.datos / "cido" / "fichas" / "21310632.json").read_text(encoding="utf-8"))
        self.assertEqual(guardada["rss"]["referencia"], "20250723O94")
        self.assertEqual(guardada["leida"], "2026-12-04T03:00:00+00:00")
        # La noche siguiente no relee lo guardado y reintenta lo que falló.
        self.pedidas.clear()
        self.run_cido(120)
        leidas = [u.split("/")[4] for u in self.pedidas[1:]]
        self.assertNotIn("21310632", leidas)
        self.assertIn("22594465", leidas)
        self.assertTrue((self.datos / "cido" / "fichas" / "22609806.json").exists())

    def test_las_que_fallan_pasan_al_final_y_no_bloquean(self):
        rotas = {"21310632", "22594465", "22595973"}  # las tres más antiguas

        def reader(url):
            if url != cido.RSS and url.split("/")[4] in rotas:
                self.pedidas.append(url)
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return self.reader(url)

        primera = cido.run(self.datos, 120, 0, CRITERIOS, reader=reader, sleep=lambda s: None, now=AHORA)
        self.assertEqual((primera["leidas"], len(primera["errores"])), (0, 3))
        fallos = json.loads((self.datos / "cido" / "fallos.json").read_text(encoding="utf-8"))
        self.assertEqual(fallos, {"21310632": 1, "22594465": 1, "22595973": 1})
        self.pedidas.clear()
        segunda = cido.run(self.datos, 120, 0, CRITERIOS, reader=reader, sleep=lambda s: None, now=AHORA)
        # Primero las que nunca fallaron: UB, ICM (sin fixture: falla) y UAB; después, las rotas.
        self.assertEqual(segunda["leidas"], 2)
        leidas = [u.split("/")[4] for u in self.pedidas[1:]]
        self.assertEqual(leidas[:3], ["22604059", "22609627", "22609806"])

    def test_errores_de_transporte_no_abortan(self):
        def reader(url):
            if url == cido.RSS:
                return fixture("cido-rss.xml")
            if "21310632" in url:
                raise cido.http.client.IncompleteRead(b"")
            if "22594465" in url:
                raise ValueError("URL rara")
            return self.reader(url)

        resumen = cido.run(self.datos, 120, 0, CRITERIOS, reader=reader, sleep=lambda s: None, now=AHORA)
        self.assertEqual(len(resumen["errores"]), 3)  # las dos de arriba y el ICM sin fixture
        self.assertEqual(resumen["leidas"], 3)

    def test_tres_errores_seguidos_paran(self):
        resumen = cido.run(self.datos, 120, 0, CRITERIOS, reader=lambda url: fixture("cido-rss.xml")
                           if url == cido.RSS else (_ for _ in ()).throw(urllib.error.URLError("caído")),
                           sleep=lambda s: None, now=AHORA)
        self.assertEqual(resumen["peticiones"], 1 + cido.MAX_ERRORES)
        self.assertEqual(resumen["pendientes"], 6)

    def test_seccion_del_informe(self):
        self.run_cido(120)
        texto = "\n".join(cido.seccion(self.datos, {"seleccio.uab.cat"}, date(2026, 12, 4), CRITERIOS))
        self.assertIn("## Cataluña (CIDO)", texto)
        self.assertIn("11 elementos, 6 de interés; fuera, según `datos/criterios.json`: 3 por ente, 2 por profesorado",
                      texto)
        fila_uab = next(l for l in texto.splitlines() if l.startswith("| Universitat Autònoma"))
        self.assertIn("| 1 | 1 | Laboral temporal: 1 | seleccio.uab.cat, tauler.seu-e.cat | seleccio.uab.cat |",
                      fila_uab)
        self.assertIn("| Universitat Autònoma de Barcelona (UAB) | 1 | 11 |", texto)
        self.assertIn("1 de los 4 entes con fichas leídas enlazan a tauler.seu-e.cat", texto)
        sin_api = "\n".join(cido.seccion(self.datos, None, date(2026, 12, 4), CRITERIOS))
        self.assertIn("| seleccio.uab.cat, tauler.seu-e.cat | n/d |", sin_api)

    def test_abiertas_fuera_del_rss_por_plazo(self):
        self.run_cido(120)
        abiertas_path = self.datos / "cido" / "abiertas.json"
        abiertas = json.loads(abiertas_path.read_text(encoding="utf-8"))
        abiertas["de_interes"] = []  # ya salieron del RSS
        abiertas_path.write_text(json.dumps(abiertas), encoding="utf-8")
        texto = "\n".join(cido.seccion(self.datos, set(), date(2026, 12, 12), CRITERIOS))
        # Siguen abiertas UAB (15/12), UB (17/12) y Agència (14/12); la UPC venció el 10/12.
        self.assertIn("3 procesos de 3 entes; 3 con ficha leída", texto)
        self.assertNotIn("| Universitat Politècnica", texto)

    def test_sin_lectura(self):
        self.assertIn("Todavía no hay lectura del RSS del CIDO.",
                      cido.seccion(self.datos, set(), date(2026, 12, 4), CRITERIOS))


if __name__ == "__main__":
    unittest.main()
