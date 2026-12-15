import json
import unittest
from datetime import date
from pathlib import Path

import candidatos

HOY = date(2026, 12, 4)
CRITERIOS = json.loads((Path(__file__).parent.parent / "datos" / "criterios.json").read_text(encoding="utf-8"))


def ficha(ref, organo="Instituto Valenciano de Investigaciones Agrarias (IVIA)", leida="2026-12-02",
          plazo_fin="2026-12-16", personal="PERSONAL LABORAL", url="https://ivia.gva.es/es/convocatorias"):
    return {"ref": ref, "url": f"https://pag.es/{ref}", "titulo": "INVESTIGADOR",
            "campos": {"Órgano convocante": organo, "Tipo de personal": personal,
                       "Tipo de vía": "CONTRATACIÓN TEMPORAL"},
            "secciones": {"Pruebas Selectivas": {"enlaces": [url]}},
            "plazo_inicio": "2026-12-01", "plazo_fin": plazo_fin, "leida": f"{leida}T02:07:31+00:00"}


class CandidatosTest(unittest.TestCase):
    def test_revisados_y_sin_interes_no_salen(self):
        criterios = {"revisados": {"_nota": "x", "INSTITUTO valenciano de investigaciones agrarias (ivia)": "fuente"}}
        fichas = [ficha(1), ficha(2, organo="Ayuntamiento de Burgos")]
        self.assertEqual(candidatos.build(fichas, criterios, set(), HOY), ("", ""))

    def test_los_ya_revisados_del_repo_no_salen(self):
        fichas = [ficha(1, organo="Fundación Instituto de Investigación Sanitaria de las Illes Balears"),
                  ficha(2, organo="Agencia Tributaria Canaria", personal="PERSONAL FUNCIONARIO")]
        self.assertEqual(candidatos.build(fichas, CRITERIOS, set(), HOY), ("", ""))

    def test_cerrada_sigue_pendiente_y_solo_avisa_de_las_nuevas(self):
        fichas = [ficha(1, plazo_fin="2026-11-20", leida="2026-11-15"),
                  ficha(3, organo="Gestión de Emergencias de las Illes Balears", leida="2026-12-04",
                        url="https://www.caib.es/emergencias")]
        cuerpo, aviso = candidatos.build(fichas, {}, {"caib.es"}, HOY)
        self.assertIn("2 órganos", cuerpo)
        # El más reciente primero; la cerrada sigue hasta que se revise.
        self.assertLess(cuerpo.index("### Gestión de Emergencias"), cuerpo.index("### Instituto Valenciano"))
        self.assertIn("0 con plazo sin vencer", cuerpo)
        self.assertIn("caib.es (ya visto en el portal)", cuerpo)
        self.assertIn("ivia.gva.es.", cuerpo)
        self.assertIn("- Gestión de Emergencias de las Illes Balears (1)", aviso)
        self.assertNotIn("Instituto Valenciano", aviso)

    def test_agrupa_sin_mayusculas_ni_tildes_y_resume(self):
        fichas = [ficha(1, organo="INSTITUTO VALENCIANO DE INVESTIGACIONES AGRARIAS (IVIA)"), ficha(2),
                  ficha(4, plazo_fin=None), ficha(3)]
        cuerpo, aviso = candidatos.build(fichas, {}, None, HOY)
        self.assertIn("1 órgano (", cuerpo)
        self.assertEqual(cuerpo.count("### "), 1)
        self.assertIn("4 convocatorias de interés, la primera leída el 2026-12-02; 4 con plazo sin vencer.", cuerpo)
        self.assertIn("PERSONAL LABORAL / CONTRATACIÓN TEMPORAL: 4.", cuerpo)
        self.assertIn("Sin la API del portal", cuerpo)
        self.assertNotIn("(ya visto en el portal)", cuerpo)
        # Tres ejemplos, del más reciente al más antiguo.
        self.assertIn("[4](https://pag.es/4) INVESTIGADOR, sin fecha de fin.", cuerpo)
        self.assertIn("[3](https://pag.es/3) INVESTIGADOR, hasta el 2026-12-16.", cuerpo)
        self.assertNotIn("[1](", cuerpo)
        self.assertEqual(aviso, "")

    def test_entes_de_un_ministerio_se_agrupan_y_revisan_por_dominio(self):
        hacienda = "Ministerio de Hacienda"
        fichas = [ficha(1, organo=hacienda, url="https://www.airef.es/es/empleo"),
                  ficha(2, organo=hacienda, url="https://sede.airef.es/convocatoria"),
                  ficha(3, organo=hacienda, url="https://www.zonafrancacadiz.com/empleo"),
                  ficha(4, organo=hacienda, url="https://sede.agenciatributaria.gob.es/empleo")]
        cuerpo, _ = candidatos.build(fichas, {}, set(), HOY)
        self.assertEqual(cuerpo.count("### "), 2)
        self.assertIn("### Ministerio de Hacienda · airef.es\n\n- 2 convocatorias", cuerpo)
        self.assertIn("### Ministerio de Hacienda · zonafrancacadiz.com", cuerpo)
        cuerpo, _ = candidatos.build(fichas, {"revisados": {"MINISTERIO DE HACIENDA · AIReF.es": "fuente"}}, set(), HOY)
        self.assertEqual(cuerpo.count("### "), 1)
        self.assertIn("zonafrancacadiz.com", cuerpo)

    def test_el_texto_del_pag_no_da_formato_ni_menciona(self):
        f = ficha(1)
        f["titulo"] = "TÉCNICO @equipo [pulse](https://mal.example) <img src=x> *urgente*"
        cuerpo, _ = candidatos.build([f], {}, set(), HOY)
        self.assertIn("TÉCNICO @\u200bequipo \\[pulse\\](https://mal.example) \\<img src=x\\> \\*urgente\\*", cuerpo)
        self.assertNotIn("@equipo", cuerpo)

    def test_revisado_copiado_del_encabezado_con_arroba(self):
        f = ficha(1, organo="Instituto Valenciano de Investigaciones Agrarias (IVIA) @Valencia")
        cuerpo, _ = candidatos.build([f], {}, set(), HOY)
        self.assertIn("### Instituto Valenciano de Investigaciones Agrarias (IVIA) @\u200bValencia", cuerpo)
        copiado = "Instituto Valenciano de Investigaciones Agrarias (IVIA) @\u200bValencia"
        self.assertEqual(candidatos.build([f], {"revisados": {copiado: "fuente"}}, set(), HOY), ("", ""))

    def test_dominio_raro_no_da_formato(self):
        cuerpo, _ = candidatos.build([ficha(1, url="http://*ivia*/convocatorias")], {}, set(), HOY)
        self.assertIn("Dominios: \\*ivia\\*.", cuerpo)


if __name__ == "__main__":
    unittest.main()
