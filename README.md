# pag-empleo

Lectura nocturna de las fichas del buscador de empleo público del Punto de Acceso General (PAG, [administracion.gob.es/empleopublico](https://administracion.gob.es/empleopublico/)), para **descubrir fuentes y contrastar la cobertura** de [alertapublica.es](https://alertapublica.es). No publica nada: el portal lee cada convocante en su propia web.

## Cómo funciona

- Cada convocatoria del PAG tiene una referencia numérica correlativa y una ficha HTML que monta el servidor. Trae título, plazas, tipo de personal y de vía, órgano convocante, plazo (el PAG lo llama indicativo), enlace a la web del convocante y disposiciones (diario, título y enlace al boletín).
- **Caché:** CloudFront guarda cada ruta 10 minutos sin mirar los parámetros. Por eso la URL lleva la referencia también en la ruta: `detalle-empleo;r=<ref>?selectorServicio=bolsa_empleo&selectorget=<ref>`. Además se comprueba que la ficha recibida es la pedida.
- **Cada noche** (`noche.yml`, que después lee también el CIDO, dentro del horario del robots.txt; la lanza el Worker `empleo-cron` del portal a las 02:07, 03:07 y 05:07 UTC, porque el cron de GitHub se saltaba ejecuciones; los intentos que encuentran la lectura del día ya guardada o llegan después de las 06:00 no hacen nada), `pag.py`:
  1. lee las referencias nuevas, desde la última vista (`datos/estado.json`) hasta 25 seguidas sin ficha;
  2. lee las pendientes de `datos/pendientes.json`. Al empezar son las 245 abiertas de una exportación manual del 14/11/2026. Después, los huecos de `datos/huecos.json`: referencias sin ficha que el cursor dejó atrás. Se vuelven a pedir cada noche durante 7 días, si cabe en el presupuesto, porque el PAG puede publicarlas más tarde (la 223593 no existía el 05/12 y el 06/12 sí);
  3. vuelve a comprobar las fichas con plazo sin vencer y las vencidas hace hasta 14 días, una vez al día. Las que no tienen fecha de fin se revisan semanalmente.
- Presupuesto del PAG: 200 peticiones por noche, 10 s entre una y otra. Se reserva hasta un cuarto para pendientes y huecos y otro cuarto para relecturas, para que las nuevas no las desplacen siempre. Se atienden primero las fichas menos recientemente comprobadas.
- Una lectura fallida queda pendiente aunque avance el cursor. No se confunde con una referencia inexistente ni se borra la ficha anterior. Los errores hacen fallar la ejecución para que se vean en Actions.
- Cada ficha se guarda en `datos/fichas/<ref>.json` con el texto literal. `leida` conserva la primera lectura; `comprobada` dice cuándo se revisó. `cambios` registra los campos modificados y el plazo anterior. Las escrituras son atómicas.
- `informe.py` genera `informe.md`: convocatorias abiertas por órgano (primero las que tienen personal laboral), con los dominios de sus enlaces y si coinciden con los de las ofertas y procesos de la [API de alertapublica.es](https://alertapublica.es/datos/). La coincidencia es una pista para revisar a mano: un dominio compartido (juntadeandalucia.es) coincide aunque el ente no esté cubierto. Si la API no responde, el informe se genera igualmente con el aviso «Comparación no disponible» y «n/d» en esa columna, para que no parezca falta de cobertura.

Sin IA: todo determinista.

## Exploración de los originales

Después del PAG, `originales.py` consulta los enlaces de «Más información» y «Pruebas Selectivas» de convocantes de interés con plazo sin vencer. Prioriza dominios sin coincidencia en nuestro portal, pero un dominio compartido **no descarta** al convocante. Solo omite enlaces que coinciden con una ficha o inscripción de nuestra API si también coinciden el título y el nombre del convocante: una misma URL genérica puede servir a varias entidades o puestos. Ante una coincidencia dudosa se mantiene la exploración. Si la API no responde, esa noche no se exploran originales: sin ella no se pueden omitir esos enlaces.

Por defecto interesan las convocatorias con personal laboral y los organismos cuyo nombre indica empresa, fundación, sociedad, consorcio, agencia, instituto, autoridad portuaria o ente público. Se excluyen los órganos de administración general, ayuntamientos, diputaciones y universidades identificables por su nombre. Excepción: el PAG pone el ministerio como convocante de sus entes adscritos (la AIReF o la Zona Franca de Cádiz, bajo «Ministerio de Hacienda»), así que una ficha de un ministerio interesa, como ente, si enlaza a un dominio que no es del Estado (`gob.es`, `redsara.es`, `inap.es`). Es una selección orientativa: el PAG puede etiquetar mal el personal. En `datos/criterios.json` se pueden incluir o excluir órganos por su nombre completo, ignorando mayúsculas y tildes; la exclusión prevalece.

- Máximo de **20 peticiones adicionales por noche**, contando `robots.txt` y redirecciones; cuatro por host, con pausa de 15 s o la mayor que pida el servidor. Si no se puede comprobar `robots.txt`, se deja para revisión. No se eluden restricciones.
- Cada URL se consulta una sola vez aunque aparezca en varias fichas. Una consulta correcta se renueva semanalmente; un fallo de red se reintenta al día siguiente. El primer fallo de red hace fallar la ejecución para que se vea en Actions; el segundo seguido solo deja un aviso en el registro; al tercero, la URL queda para revisión manual, sin rojo. Cuentan intentos en días distintos: una noche sin presupuesto no suma ni reinicia, y una lectura correcta o una revisión manual directa ponen a cero el contador (`fallos_consecutivos` en `datos/originales.json`). Las restricciones, los enlaces muertos (HTTP 404 o 410) o documentos que requieren revisión manual quedan anotados y se vuelven a comprobar semanalmente, sin hacer fallar la ejecución por una prohibición de robots.
- Se leen el título, los datos declarados en JSON-LD o microdatos `JobPosting` y los enlaces a empleo, convocatorias y bases. Como máximo se sigue un enlace adicional del mismo host, el que más parece una sección de empleo: primero «Ofertas de empleo», «Empleo público», «Trabaja con nosotros» o «Procesos selectivos»; después nombres claros como «Empleo» a secas, «Bolsa de empleo» o «Convocatorias de empleo». Si solo hay enlaces genéricos («Empleo, empresa y otras entidades»), convocatorias sueltas o de tasas, modelos y abonos, no se sigue ninguno. No se recorren webs completas ni se envían formularios. Los PDF se enlazan para revisión, sin descargarlos; se filtran enlaces a relaciones de personas.
- Los resultados van a `datos/originales.json` y a una sección de `informe.md`, con URL, fecha, incidencias y enlaces encontrados. No se guarda el cuerpo completo de las páginas. Los datos del original quedan separados de los del PAG: `validThrough` puede indicar la retirada del anuncio, no el plazo de candidatura.
- Descubrir una web no la incorpora automáticamente a alertapublica.es. Los hallazgos sirven para decidir y preparar una fuente propia con pruebas.

## Candidatos sin revisar (issue)

`candidatos.py` reúne, por órgano convocante, todas las fichas guardadas que interesan con el criterio de la exploración de originales, abiertas o ya cerradas, salvo las de los órganos anotados en `revisados` de `datos/criterios.json`. Los entes adscritos a un ministerio se agrupan por el ministerio y el dominio de su web, sin subdominios («Ministerio de Hacienda · airef.es»), para que revisar uno no oculte a los demás. Cada órgano se anota con el nombre de su encabezado (sin distinguir mayúsculas ni tildes), la decisión y el motivo («fuente: idisba», «fuera: solo funcionarios»…). Al final de la lectura nocturna, `noche.yml` mantiene un único issue con la etiqueta `candidatos`: lo crea si hay pendientes, actualiza su lista cada noche y lo cierra cuando no queda ninguno. Como editar el cuerpo no notifica, los órganos que se ven por primera vez ese día van además en un comentario. Del CIDO todavía no salen candidatos.

## Cataluña: el CIDO

`cido.py` lee el CIDO de la Diputació de Barcelona ([cido.diba.cat](https://cido.diba.cat)) para descubrir entes de Cataluña. Igual que el PAG, no es fuente del portal: normaliza los títulos, a veces da plazos relativos y no recoge lo que solo se publica en la web del ente.

- **Entrada:** el RSS de procesos abiertos (`/rss/oposicions/obertes`), con las 1.000 publicaciones más recientes (unas dos semanas). Se sirve como text/html aunque es XML. Se lee una vez por noche y los elementos de interés se guardan en `datos/cido/abiertas.json`, con el recuento de los descartados.
- **Interés** (`datos/criterios.json`, clave `cido`, expresiones regulares): quedan fuera los ayuntamientos, consejos comarcales, diputaciones, EMD, mancomunidades y el AMB a secas. Sus entidades dependientes («Ajuntament de Barcelona - Barcelona Activa, SA») entran. También quedan fuera los departamentos de la Generalitat (sus agencias, institutos y empresas entran), los ministerios a secas (entran los entes que dependen de ellos, como el CSIC) y las universidades privadas (la UOC entra). Por título quedan fuera las bolsas, en cualquier ente, y el profesorado, solo en universidades (opción C). Las prácticas y los predoctorales entran. `incluir_entes` (nombre exacto) prevalece sobre la exclusión por ente, pero no sobre la de título.
- **Fichas** (`/oposicions/<id>/<slug>`): se lee una vez cada ficha nueva de interés, de la más antigua a la más reciente, con 120 peticiones por noche (incluido el RSS) y 6 s entre una y otra. Se comprueba que el identificador y el ente coinciden con los del RSS. Se guardan literales en `datos/cido/fichas/<id>.json`: campos del `dl`, enlaces, plazo (la fecha de `<time>` es orientativa; si es texto relativo, `plazo_fin` queda vacío y el texto, literal) y la tabla de publicaciones con los enlaces al edicto original. Una ficha que falla se reintenta la noche siguiente, pero detrás de las que nunca han fallado (`datos/cido/fallos.json`), para que una ficha retirada no bloquee a las demás. Tres errores seguidos detienen la lectura y la ejecución falla.
- **Informe:** la sección «Cataluña (CIDO)» de `informe.md` agrupa por ente los procesos del último RSS y las fichas guardadas con plazo sin vencer. Muestra los dominios de la web del ente, del trámite y de las publicaciones (sin boletines oficiales), cruzados con la API del portal como en el PAG. También mide qué entes enlazan al tablón compartido de la AOC (`tauler.seu-e.cat`, con su `idEns`), por si fuera una fuente original común.

## Límites conocidos

- CIDO: una ficha que no llega a leerse antes de salir del RSS (unas dos semanas) se pierde. Las redirecciones no cuentan en el presupuesto, pero se pide directamente la URL `https`.
- Las relecturas son un muestreo sujeto al presupuesto: una ampliación puede detectarse con retraso. Pasados 14 días desde el cierre no se sigue revisando esa ficha.
- Si aparecieran más de 25 referencias seguidas sin ficha, la lectura se pararía antes de llegar a las nuevas. Si en unos días no entra ninguna, revisar los huecos.
- El PAG etiqueta mal algunos tipos de contrato (comprobado en SANDETEL, IdISBa y el Parlamento de Navarra): para publicar manda el original.
- No sirven: los RSS (rotos desde la migración), el sitemap (no incluye fichas), datos.gob.es (HTML y PDF) ni la exportación XML/CSV (exige token).

## Uso

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest
.venv/bin/python pag.py --max 10 --pausa 10
.venv/bin/python originales.py --max 20 --pausa 15
.venv/bin/python cido.py --max 120 --pausa 6
.venv/bin/python informe.py
.venv/bin/python candidatos.py
```

La batería completa se ejecuta en CI e incluye las pérdidas de referencias por fallos temporales, ampliaciones,
reservas de presupuesto, selección de convocantes, robots, redirecciones y extracción del original sin llamadas de red.
