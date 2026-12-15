import json
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import informe
import pag

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class ParseTest(unittest.TestCase):
    def test_ficha_ordinaria_con_dos_disposiciones(self):
        f = pag.parse(fixture("ficha-200000.html"), 200000)
        self.assertEqual(f["titulo"], "BOMBERO CONDUCTOR")
        self.assertEqual(f["plazas"][:2], ["Convocadas: 14", "Libres: 14"])
        self.assertEqual(f["campos"]["Órgano convocante"], "Ayuntamiento de Linares")
        self.assertEqual(f["campos"]["Tipo de personal"], "PERSONAL FUNCIONARIO")
        self.assertEqual(f["campos"]["Provincia"], "JAÉN")
        self.assertEqual(f["secciones"]["Más información"]["enlaces"], ["https://linares.sedelectronica.es"])
        self.assertEqual((f["plazo_inicio"], f["plazo_fin"]), ("2022-11-08", "2022-12-05"))
        self.assertTrue(f["secciones"]["Plazo de presentación"]["texto"].startswith("Desde el 08/11/2022"))
        self.assertEqual([d["diario"] for d in f["disposiciones"]],
                         ["BOLETÍN OFICIAL DEL ESTADO", "BOLETÍN OFICIAL DE LA PROVINCIA"])
        self.assertEqual(f["disposiciones"][0]["fecha"], "2022-11-07")
        self.assertTrue(f["disposiciones"][0]["titulo"].startswith("Resolución de 27 de octubre de 2022"))
        self.assertEqual(f["disposiciones"][0]["enlaces"],
                         ["https://www.boe.es/boe/dias/2022/11/07/pdfs/BOE-A-2022-18215.pdf"])
        self.assertEqual(f["codigos"]["idsPersonal"], "1")
        self.assertEqual(f["url"], pag.ficha_url(200000))
        self.assertIn(";r=200000?", f["url"])

    def test_bolsa_con_pruebas_selectivas(self):
        f = pag.parse(fixture("ficha-223224.html"), 223224)
        self.assertEqual(f["titulo"], "CATEDRÁTICOS DE MÚSICA Y ARTES ESCÉNICAS")
        self.assertEqual(f["plazas"], ["Bolsa de Empleo"])
        self.assertEqual(f["campos"]["Tipo de vía"], "INTERINIDAD")
        self.assertEqual(f["secciones"]["Descripción"]["texto"], "Especialidades: Ver en la convocatoria.")
        self.assertEqual(f["secciones"]["Pruebas Selectivas"]["enlaces"],
                         ["https://www.juntadeandalucia.es/educacion/portales/profesorado/bolsas-de-trabajo-e-interinidades"])
        self.assertEqual((f["plazo_inicio"], f["plazo_fin"]), ("2026-11-16", "2026-11-27"))
        self.assertEqual(f["disposiciones"][0]["diario"], "BOLETÍN OFICIAL DE LA JUNTA DE ANDALUCÍA")

    def test_laboral_de_universidad(self):
        f = pag.parse(fixture("ficha-223214.html"), 223214)
        self.assertEqual(f["campos"]["Órgano convocante"], "Universitat de València (Estudi General)")
        self.assertEqual(f["campos"]["Tipo de personal"], "PERSONAL LABORAL")
        self.assertEqual(f["campos"]["Tipo de vía"], "CONTRATACIÓN TEMPORAL")
        self.assertIn("DarkWeb", f["secciones"]["Observaciones"]["texto"])
        self.assertTrue(f["plazo_fin"])
        self.assertTrue(any(dominio == "uv.es" for dominio in
                            map(informe.dominio, f["secciones"]["Más información"]["enlaces"])))

    def test_referencia_inexistente(self):
        self.assertIsNone(pag.parse(fixture("inexistente-223230.html"), 223230))

    def test_caché_con_otra_ficha(self):
        with self.assertRaisesRegex(pag.LayoutError, "trae la ficha 223205"):
            pag.parse(fixture("cache-223215-muestra-223205.html"), 223215)

    def test_página_sin_bloque(self):
        with self.assertRaises(pag.LayoutError):
            pag.parse("<html><body><h1>Mantenimiento</h1></body></html>", 1)

    def test_enlaces_sin_rutas_locales_ni_sesion(self):
        from bs4 import BeautifulSoup
        html = ('<div><a href="file:///C:/Users/alguien/Downloads/bases.pdf">bases</a>'
                '<a href=" https://ub.edu/oferta.jsp;jsessionid=ABC123?idConvocatoria=9 ">UB</a>'
                '<a href="mailto:rrhh@ente.es">correo</a></div>')
        self.assertEqual(pag._enlaces(BeautifulSoup(html, "html.parser")),
                         ["https://ub.edu/oferta.jsp?idConvocatoria=9", "mailto:rrhh@ente.es"])

    def test_plazo(self):
        self.assertEqual(pag._plazo("Desde el 13/11/2026 Hasta el 26/11/2026."), ("2026-11-13", "2026-11-26"))
        self.assertEqual(pag._plazo("Hasta el 26/11/2026."), (None, "2026-11-26"))
        self.assertEqual(pag._plazo("Ver convocatoria"), (None, None))


class RunTest(unittest.TestCase):
    PAGES = {200000: "ficha-200000.html", 223214: "ficha-223214.html", 223224: "ficha-223224.html"}

    def reader(self, ref):
        self.leidas.append(ref)
        if 223215 <= ref <= 223223:  # copias de 223214 con su referencia
            return fixture("ficha-223214.html").replace("<span>223214</span>", f"<span>{ref}</span>")
        return fixture(self.PAGES.get(ref, "inexistente-223230.html"))

    def setUp(self):
        self.leidas = []
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.dir = Path(temporal.name)
        (self.dir / "estado.json").write_text(json.dumps({"ultima": 223213}))
        (self.dir / "pendientes.json").write_text(json.dumps([200000, 223214]))

    def test_lee_nuevas_hasta_los_huecos_y_luego_pendientes(self):
        resumen = pag.run(self.dir, max_peticiones=100, pausa=0, huecos=3, reader=self.reader, sleep=lambda s: None)
        self.assertEqual(json.loads((self.dir / "estado.json").read_text())["ultima"], 223224)
        # Nuevas de 223214 a 223224, tres huecos (223225-223227) y las pendientes: 223214 ya está guardada.
        self.assertEqual(self.leidas, list(range(223214, 223228)) + [200000])
        self.assertEqual(resumen["nuevas"], 11)
        self.assertEqual(resumen["rellenadas"], 1)
        self.assertEqual(json.loads((self.dir / "pendientes.json").read_text()), [])
        self.assertTrue((self.dir / "fichas" / "223224.json").exists())
        self.assertIn("leida", json.loads((self.dir / "fichas" / "200000.json").read_text()))

    def test_respeta_el_máximo_de_peticiones(self):
        resumen = pag.run(self.dir, max_peticiones=2, pausa=0, huecos=3, reader=self.reader, sleep=lambda s: None)
        self.assertEqual(resumen["peticiones"], 2)
        self.assertEqual(json.loads((self.dir / "pendientes.json").read_text()), [200000])  # 223214 ya se leyó

    def test_pausa_entre_peticiones(self):
        pausas = []
        pag.run(self.dir, max_peticiones=3, pausa=15, huecos=3, reader=self.reader, sleep=pausas.append)
        self.assertEqual(pausas, [15, 15])

    def test_para_tras_errores_seguidos(self):
        def roto(ref):
            return "<html></html>"
        with self.assertRaisesRegex(RuntimeError, "errores seguidos"):
            pag.run(self.dir, max_peticiones=10, pausa=0, huecos=5, reader=roto, sleep=lambda s: None)

    def test_error_nuevo_se_conserva_aunque_el_cursor_avance(self):
        def intermitente(ref):
            if ref == 223214:
                raise urllib.error.URLError("fallo temporal")
            return self.reader(ref)
        resumen = pag.run(self.dir, 2, 0, 3, reader=intermitente)
        self.assertEqual(json.loads((self.dir / "estado.json").read_text())["ultima"], 223215)
        self.assertIn(223214, json.loads((self.dir / "pendientes.json").read_text()))
        self.assertEqual(json.loads((self.dir / "huecos.json").read_text()), {})  # un error no es un hueco
        self.assertEqual(len(resumen["errores"]), 1)

    def test_hueco_detras_del_cursor_se_vuelve_a_pedir_hasta_que_aparece(self):
        existen = {223214, 223216}

        def reader(ref):
            self.leidas.append(ref)
            if ref not in existen:
                return fixture("inexistente-223230.html")
            return fixture("ficha-223214.html").replace("<span>223214</span>", f"<span>{ref}</span>")

        (self.dir / "pendientes.json").write_text("[]")
        pag.run(self.dir, 20, 0, 3, reader=reader, now=datetime(2026, 11, 15, tzinfo=timezone.utc))
        self.assertEqual(json.loads((self.dir / "estado.json").read_text())["ultima"], 223216)
        # 223215 queda detrás del cursor; 223217-223219 no, se vuelven a pedir como nuevas.
        self.assertEqual(json.loads((self.dir / "huecos.json").read_text()), {"223215": "2026-11-15"})
        self.assertEqual(self.leidas.count(223215), 1)
        existen.add(223215)  # el PAG la publica más tarde
        resumen = pag.run(self.dir, 20, 0, 3, reader=reader, now=datetime(2026, 11, 16, tzinfo=timezone.utc))
        self.assertEqual(resumen["recuperadas"], 1)
        self.assertTrue((self.dir / "fichas/223215.json").exists())
        self.assertEqual(json.loads((self.dir / "huecos.json").read_text()), {})

    def test_hueco_caduca_a_los_siete_días(self):
        (self.dir / "pendientes.json").write_text("[]")
        (self.dir / "estado.json").write_text(json.dumps({"ultima": 223224}))
        (self.dir / "huecos.json").write_text(json.dumps({"223100": "2026-11-15"}))
        pag.run(self.dir, 10, 0, 1, reader=self.reader, now=datetime(2026, 11, 22, tzinfo=timezone.utc))
        self.assertIn(223100, self.leidas)
        self.leidas.clear()
        pag.run(self.dir, 10, 0, 1, reader=self.reader, now=datetime(2026, 11, 23, tzinfo=timezone.utc))
        self.assertNotIn(223100, self.leidas)
        self.assertEqual(json.loads((self.dir / "huecos.json").read_text()), {})

    def test_error_en_pendiente_no_la_elimina_y_la_siguiente_noche_se_recupera(self):
        (self.dir / "estado.json").write_text(json.dumps({"ultima": 223224}))
        def intermitente(ref):
            if ref == 200000:
                raise TimeoutError("fallo temporal")
            return self.reader(ref)
        pag.run(self.dir, 6, 0, 1, reader=intermitente)
        self.assertEqual(json.loads((self.dir / "pendientes.json").read_text()), [200000])
        pag.run(self.dir, 6, 0, 1, reader=self.reader)
        self.assertEqual(json.loads((self.dir / "pendientes.json").read_text()), [])
        self.assertTrue((self.dir / "fichas/200000.json").exists())

    def test_incluso_el_error_que_aborta_queda_pendiente(self):
        with self.assertRaises(RuntimeError):
            pag.run(self.dir, 10, 0, 5, reader=lambda ref: "<html></html>")
        pendientes = json.loads((self.dir / "pendientes.json").read_text())
        self.assertTrue({223214, 223215, 223216}.issubset(pendientes))

    def test_relee_detecta_ampliacion_y_conserva_la_primera_lectura(self):
        now = datetime(2026, 11, 15, tzinfo=timezone.utc)
        anterior = pag.parse(fixture("ficha-223214.html"), 223214)
        anterior.update(plazo_fin="2026-11-12", leida="2026-11-10T00:00:00+00:00")
        pag._save(self.dir / "fichas/223214.json", anterior)
        (self.dir / "pendientes.json").write_text("[]")
        (self.dir / "estado.json").write_text(json.dumps({"ultima": 223224}))
        resumen = pag.run(self.dir, 8, 0, 1, reader=self.reader, now=now)
        actual = json.loads((self.dir / "fichas/223214.json").read_text())
        self.assertEqual((resumen["revisadas"], resumen["modificadas"]), (1, 1))
        self.assertEqual(actual["plazo_fin"], "2026-11-26")
        self.assertEqual(actual["leida"], anterior["leida"])
        self.assertEqual(actual["cambios"][0]["plazo_fin_anterior"], "2026-11-12")
        self.leidas.clear()
        pag.run(self.dir, 8, 0, 1, reader=self.reader, now=now)
        self.assertNotIn(223214, self.leidas)  # no repetir una comprobación válida en el mismo día

    def test_reserva_presupuesto_aunque_sigan_entrando_nuevas(self):
        anterior = pag.parse(fixture("ficha-223224.html"), 223224)
        anterior["leida"] = "2026-11-10T00:00:00+00:00"
        pag._save(self.dir / "fichas/223224.json", anterior)
        resumen = pag.run(self.dir, 8, 0, 3, reader=self.reader,
                          now=datetime(2026, 11, 15, tzinfo=timezone.utc))
        self.assertLessEqual(resumen["peticiones"], 8)
        self.assertIn(200000, self.leidas)
        self.assertIn(223224, self.leidas)

    def test_ficha_retirada_no_borra_el_original_guardado(self):
        anterior = pag.parse(fixture("ficha-223214.html"), 223214)
        anterior["leida"] = "2026-11-10T00:00:00+00:00"
        pag._save(self.dir / "fichas/223214.json", anterior)
        (self.dir / "pendientes.json").write_text("[]")
        (self.dir / "estado.json").write_text(json.dumps({"ultima": 223224}))
        pag.run(self.dir, 8, 0, 1, reader=lambda ref: fixture("inexistente-223230.html"),
                now=datetime(2026, 11, 15, tzinfo=timezone.utc))
        actual = json.loads((self.dir / "fichas/223214.json").read_text())
        self.assertEqual(actual["titulo"], anterior["titulo"])
        self.assertIn("no_encontrada", actual)

    def test_un_error_aislado_hace_fallar_el_comando(self):
        with patch.object(pag, "run", return_value={"errores": ["fallo temporal"]}), patch("sys.argv", ["pag.py"]):
            self.assertEqual(pag.main(), 1)

    def test_relecturas_semanales_sin_plazo_y_limite_de_vencidas(self):
        hoy = date(2026, 11, 15)
        self.assertFalse(pag.revisable({"plazo_fin": "2026-10-01"}, hoy))
        self.assertTrue(pag.revisable({"leida": "2026-11-08T00:00:00Z"}, hoy))
        self.assertFalse(pag.revisable({"comprobada": "2026-11-14T00:00:00Z"}, hoy))


class InformeTest(unittest.TestCase):
    def test_agrupa_por_órgano_y_marca_coincidencias(self):
        fichas = [pag.parse(fixture(n), r) for n, r in
                  (("ficha-200000.html", 200000), ("ficha-223214.html", 223214), ("ficha-223224.html", 223224))]
        for f in fichas:
            f["leida"] = "2026-11-14T21:00:00+00:00"
        texto = informe.build(fichas, {"juntadeandalucia.es"}, date(2026, 11, 15))
        self.assertIn("3 fichas guardadas: 2 con plazo abierto", texto)
        self.assertNotIn("Linares", texto)  # cerrada
        laboral, resto = texto.split("## Resto")
        self.assertIn("Universitat de València", laboral)
        self.assertIn("| juntadeandalucia.es | [223224]", resto)

    def test_sin_api_del_portal_avisa_y_no_parece_falta_de_cobertura(self):
        ficha = pag.parse(fixture("ficha-223224.html"), 223224)
        ficha["leida"] = "2026-11-14T21:00:00+00:00"
        texto = informe.build([ficha], None, date(2026, 11, 15))
        self.assertIn("**Comparación no disponible:**", texto)
        self.assertIn("| juntadeandalucia.es | n/d | [223224]", texto)
        with tempfile.TemporaryDirectory() as tmp:
            datos = Path(tmp)
            (datos / "fichas").mkdir()
            (datos / "fichas" / "223224.json").write_text(json.dumps(ficha), encoding="utf-8")
            (datos / "criterios.json").write_text("{}", encoding="utf-8")
            with patch.object(informe, "_api", side_effect=urllib.error.URLError("caída")), \
                    patch.object(informe, "DATOS", datos), patch.object(informe, "SALIDA", datos / "informe.md"):
                self.assertEqual(informe.main(), 0)
            self.assertIn("Comparación no disponible", (datos / "informe.md").read_text(encoding="utf-8"))

    def test_abierta(self):
        hoy = date(2026, 11, 15)
        self.assertTrue(informe.abierta({"plazo_inicio": "2026-11-16", "plazo_fin": "2026-11-27"}, hoy))
        self.assertFalse(informe.abierta({"plazo_inicio": "2022-11-08", "plazo_fin": "2022-12-05"}, hoy))
        # «Desde el 16/11/2026 Hasta el . La bolsa estará abierta de forma permanente» (223225)
        self.assertTrue(informe.abierta({"plazo_inicio": "2026-11-14", "plazo_fin": None}, hoy))
        self.assertFalse(informe.abierta({"plazo_inicio": "2026-11-16", "plazo_fin": None}, hoy))
        self.assertFalse(informe.abierta({"plazo_inicio": None, "plazo_fin": None}, hoy))

    def test_plazo_sin_fin(self):
        self.assertEqual(pag._plazo("Desde el 16/11/2026 Hasta el . La bolsa estará abierta de forma permanente"),
                         ("2026-11-16", None))

    def test_nuestros_dominios(self):
        ofertas = {"ofertas": [{"url": "https://www.tragsa.es/x", "url_portal": None}]}
        procesos = {"procesos": [{"url": "https://sede.renfe.com/y", "url_inscripcion": "https://www.uv.es/z"}]}
        self.assertEqual(informe.nuestros_dominios(ofertas, procesos), {"tragsa.es", "sede.renfe.com", "uv.es"})


if __name__ == "__main__":
    unittest.main()
