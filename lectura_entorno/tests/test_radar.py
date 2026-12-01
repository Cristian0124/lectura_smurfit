import io
import json
import os
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


_temporal = tempfile.TemporaryDirectory(prefix="radar-cafetero-test-")
os.environ.pop("DATABASE_URL", None)
os.environ["DB"] = os.path.join(_temporal.name, "test.sqlite3")
os.environ["SECRET_KEY"] = "clave-test-local"

import bd
from app import AMBITOS, FACTORES, TIPOS, app, esquema_senales_estructuradas
import worker


class RadarAppTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.client = app.test_client()

    def _login(self, usuario="admin", clave="admin123"):
        respuesta = self.client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', respuesta.text).group(1)
        return self.client.post("/login", data={"csrf_token": csrf, "usuario": usuario, "clave": clave},
                                follow_redirects=True)

    def _csrf(self):
        with self.client.session_transaction() as session:
            return session["csrf"]

    def test_articulo_individual_y_url_con_tilde(self):
        html = '<nav><p>Menú café</p></nav><h1>Café</h1><p>El <b>café</b> es una bebida obtenida del cafeto.</p>'
        respuesta = io.BytesIO(html.encode('utf-8'))
        respuesta.headers = {'Content-Type': 'text/html'}
        fuente = {'id': 1, 'nombre': 'Wikipedia', 'url': 'https://es.wikipedia.org/wiki/Café'}
        with patch.object(worker, 'urlopen', return_value=respuesta) as abrir:
            datos = worker._analizar_pagina_directa(fuente, solo_pagina=True)
        self.assertEqual(abrir.call_args.args[0].full_url, 'https://es.wikipedia.org/wiki/Caf%C3%A9')
        self.assertEqual(datos[0]['titulo'], 'Café')
        self.assertNotIn('Menú', datos[0]['descripcion'])
        self.assertIn('El café es', datos[0]['descripcion'])
        with patch.object(worker, '_leer_html', return_value='<nav><p>Café</p></nav><p>Historia del fútbol</p>'):
            self.assertEqual(worker._analizar_pagina_directa(fuente, solo_pagina=True), [])

    def test_lectura_repetida_de_fuente_registrada(self):
        self._login()
        url = 'https://es.wikipedia.org/wiki/Caf%C3%A9'
        html = '<h1>Café de prueba</h1><p>El café es una bebida obtenida del cafeto.</p>'
        with app.app_context():
            if not bd.buscar_fuente_por_url(url):
                bd.crear_fuente_analizada('Wikipedia de prueba', url)
            fuente = bd.buscar_fuente_por_url(url)
            self.assertEqual(fuente['url'], url)
            self.assertTrue(fuente['nombre'])
        with patch.object(worker, '_leer_html', return_value=html):
            for _ in range(2):
                respuesta = self.client.post('/analizar-pagina', data={
                    'csrf_token': self._csrf(), 'url': url, 'modo': 'directa'})
                self.assertEqual(respuesta.status_code, 302)
        with app.app_context():
            filas = bd._ejecutar('SELECT COUNT(*) FROM senales WHERE fuente_id=? AND titulo=?',
                                (fuente['id'], 'Café de prueba')).fetchone()
            self.assertEqual(filas[0], 1)

    def test_fechas_colombianas(self):
        from app import hora_colombia
        self.assertEqual(hora_colombia("2026-12-01T14:32:25+00:00"), "01/12/2026 · 09:32 (Colombia)")
        self.assertEqual(hora_colombia("2026-12-01T02:00:00Z"), "30/11/2026 · 21:00 (Colombia)")
        self.assertEqual(hora_colombia("2026-12-01 14:32:25"), "01/12/2026 · 09:32 (Colombia)")
        self.assertEqual(hora_colombia("2026-12-01"), "01/12/2026")
        self.assertEqual(hora_colombia(None), "Pendiente")
        self.assertEqual(hora_colombia("incorrecta"), "Fecha no disponible")

    def test_lectura_gratuita_no_llama_ia(self):
        import app as modulo_app
        self._login()
        with patch.object(worker, "_analizar_pagina_directa", return_value=[]) as directa, patch.object(modulo_app, "urlopen") as ia:
            respuesta = self.client.post("/analizar-pagina", data={"csrf_token": self._csrf(), "url": "https://ministerio.gov.co/noticias/cafe"})
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("La página se abrió", respuesta.text)
        directa.assert_called_once()
        ia.assert_not_called()

    def test_programacion_descuenta_tiempo_del_escaneo(self):
        import worker_local
        with patch.object(worker_local, "ejecutar_ciclo_local", return_value={}), patch.object(worker_local.time, "monotonic", side_effect=[0, 45]), patch.object(worker_local.time, "sleep", side_effect=[None, InterruptedError]) as dormir, patch.dict(os.environ, {"RADAR_FRECUENCIA_LOCAL_SEGUNDOS": "600"}):
            with self.assertRaises(InterruptedError):
                worker_local.iniciar_bucle_local()
        self.assertEqual(dormir.call_args_list[-1].args, (555,))

    def test_login_permiso_y_csrf(self):
        self.assertEqual(self.client.get("/").status_code, 302)
        self._login("analista", "analista123")
        bloqueado = self.client.post("/senal/nueva", data={"titulo": "sin token"})
        self.assertEqual(bloqueado.status_code, 400)
        self.assertEqual(self.client.get("/usuarios").status_code, 403)

    def test_registro_manual_panel_filtro_y_exportaciones(self):
        self._login()
        csrf = self._csrf()
        respuesta = self.client.post("/senal/nueva", data={
            "csrf_token": csrf, "titulo": "Lluvias intensas en zona cafetera", "descripcion": "Alerta oficial",
            "implicaciones": "Revisar cosecha", "factor": "Ecológico", "ambito": "País o región",
            "tipo": "Amenaza", "horizonte": "Corto plazo", "fuente_id": "0", "impacto": "4",
            "probabilidad": "3", "vigencia": ""})
        self.assertEqual(respuesta.status_code, 302)
        panel = self.client.get("/?factor=Ecol%C3%B3gico&tipo=Amenaza")
        self.assertEqual(panel.status_code, 200)
        self.assertIn("Lluvias intensas en zona cafetera", panel.text)
        self.assertNotIn("Mercado y costos", panel.text)
        analisis_cafetero = self.client.get("/analisis-cafetero")
        self.assertEqual(analisis_cafetero.status_code, 200)
        self.assertIn("Análisis Cafetero", analisis_cafetero.text)
        self.assertIn("Análisis de Entorno", analisis_cafetero.text)
        self.assertIn("TRM oficial", analisis_cafetero.text)
        self.assertIn("Precio interno de referencia", analisis_cafetero.text)
        self.assertIn("cultivo, la producción, la calidad, los costos y la venta de café", analisis_cafetero.text)
        self.assertIn('href="/analisis-cafetero">Análisis Cafetero</a>', analisis_cafetero.text)
        self.assertIn("Novedades agrícolas y ambientales", analisis_cafetero.text)
        self.assertIn("Novedades políticas y económicas", analisis_cafetero.text)
        self.assertIn("Factor de rendimiento del café", analisis_cafetero.text)
        fuentes = self.client.get("/fuentes")
        self.assertEqual(fuentes.status_code, 200)
        self.assertIn("Enlace consultado", fuentes.text)
        self.assertIn("Fecha de revisión", fuentes.text)
        self.assertNotIn("Automatización", fuentes.text)
        self.assertNotIn("Agregar fuente", fuentes.text)
        excel = self.client.get("/exportar.xlsx?factor=Ecol%C3%B3gico")
        pdf = self.client.get("/exportar.pdf?factor=Ecol%C3%B3gico")
        self.assertEqual(excel.status_code, 200)
        self.assertTrue(excel.data.startswith(b"PK"))
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.data.startswith(b"%PDF-1.4"))

    def test_decisor_ve_todos_los_estados_sin_poder_editar(self):
        estados = ['Nueva', 'En análisis', 'Publicada', 'Cerrada']
        with app.app_context():
            ids = []
            for estado in estados:
                fila = bd._ejecutar('''INSERT INTO senales
                    (titulo,descripcion,factor,ambito,tipo,horizonte,impacto,probabilidad,puntaje,autor,estado)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?) RETURNING id''',
                    ('Café visible ' + estado, 'Información sobre producción de café', 'Económico',
                     'Sector', 'Oportunidad', 'Corto plazo', 2, 2, 4, 'admin', estado)).fetchone()
                ids.append(fila[0])
            bd.obtener_conexion().commit()
            self.assertEqual({s['id'] for s in bd.consultar_senales('admin')},
                             {s['id'] for s in bd.consultar_senales('decisor')})
        self._login('directivo', 'decisor123')
        for ruta in ['/', '/analisis-cafetero', '/pestel?dimension=Econ%C3%B3mico', '/informe']:
            respuesta = self.client.get(ruta)
            self.assertEqual(respuesta.status_code, 200)
            for estado in estados:
                self.assertIn('Café visible ' + estado, respuesta.text)
            self.assertNotIn('Registrar seguimiento', respuesta.text)
        for ruta in ['/senal/nueva', '/analizar-pagina', '/usuarios', f'/senal/{ids[0]}/editar']:
            self.assertEqual(self.client.get(ruta).status_code, 403)
        self.assertEqual(self.client.post(f'/senal/{ids[0]}/editar', data={
            'csrf_token': self._csrf(), 'accion': 'comentar', 'contenido': 'No permitido'}).status_code, 403)
        for ruta in ['/exportar.xlsx', '/exportar.pdf']:
            self.assertEqual(self.client.get(ruta).status_code, 200)

    def test_catalogo_y_esquema_pestel(self):
        self._login()
        with app.app_context():
            fuentes = bd.listar_fuentes()
        self.assertGreaterEqual(len(fuentes), 12)
        self.assertTrue(any("IDEAM" in fuente["nombre"] for fuente in fuentes))
        oficiales = [fuente for fuente in fuentes if str(fuente["tipo"]).startswith("Entidad oficial")]
        self.assertTrue(all(fuente["escaneo_habilitado"] for fuente in oficiales))
        self.assertTrue(all(fuente["frecuencia_minutos"] == 10 for fuente in oficiales))
        schema = esquema_senales_estructuradas()["properties"]["senales"]["items"]
        self.assertEqual(schema["properties"]["factor"]["enum"], FACTORES)
        self.assertIn("Información de seguimiento", TIPOS)
        self.assertEqual(len(FACTORES), 6)
        self.assertTrue(AMBITOS)
        pestel = self.client.get("/pestel?dimension=Ecol%C3%B3gico")
        self.assertEqual(pestel.status_code, 200)
        self.assertIn("El Niño y La Niña", pestel.text)

    def test_configuracion_de_frecuencia_de_fuente(self):
        self._login()
        with app.app_context():
            fuente = bd.buscar_fuente_por_url("https://www.ideam.gov.co/sala-de-prensa/boletines")
        respuesta = self.client.post("/fuentes", data={"csrf_token": self._csrf(), "accion": "programar",
            "fuente_id": str(fuente["id"]), "frecuencia_minutos": "180", "escaneo_habilitado": "on"})
        self.assertEqual(respuesta.status_code, 302)
        with app.app_context():
            actualizado = next(f for f in bd.listar_fuentes() if f["id"] == fuente["id"])
        self.assertEqual(actualizado["frecuencia_minutos"], 180)
        self.assertTrue(actualizado["escaneo_habilitado"])

    def test_migracion_aditiva_preserva_senales_y_fuentes(self):
        ruta = os.path.join(_temporal.name, "db-anterior.sqlite3")
        conexion = sqlite3.connect(ruta)
        conexion.executescript("""
        CREATE TABLE usuarios(id INTEGER PRIMARY KEY, usuario TEXT UNIQUE NOT NULL, clave TEXT NOT NULL, rol TEXT NOT NULL);
        CREATE TABLE fuentes(id INTEGER PRIMARY KEY, nombre TEXT UNIQUE NOT NULL, tipo TEXT NOT NULL, confiabilidad TEXT NOT NULL, url TEXT);
        CREATE TABLE senales(id INTEGER PRIMARY KEY, titulo TEXT NOT NULL, descripcion TEXT, factor TEXT NOT NULL,
          ambito TEXT NOT NULL, tipo TEXT NOT NULL, horizonte TEXT NOT NULL, fuente_id INTEGER, impacto INTEGER NOT NULL,
          probabilidad INTEGER NOT NULL, puntaje INTEGER NOT NULL, vigencia TEXT, estado TEXT NOT NULL DEFAULT 'Nueva',
          autor TEXT, creada TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE comentarios(id INTEGER PRIMARY KEY, senal_id INTEGER NOT NULL, autor TEXT NOT NULL, contenido TEXT NOT NULL,
          creado TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE indicadores_empresa(id INTEGER PRIMARY KEY, clave TEXT NOT NULL, valor REAL NOT NULL, unidad TEXT NOT NULL,
          fecha TEXT NOT NULL, autor TEXT NOT NULL, detalle TEXT, creado TEXT DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO usuarios VALUES(1,'historico','hash','admin');
        INSERT INTO fuentes VALUES(1,'Fuente histórica','Institucional','Alta','https://institucion.gov.co/');
        INSERT INTO senales(id,titulo,descripcion,factor,ambito,tipo,horizonte,fuente_id,impacto,probabilidad,puntaje,autor)
          VALUES(1,'Señal histórica','Registro previo','Económico','Sector','Amenaza','Corto plazo',1,3,3,9,'historico');
        INSERT INTO indicadores_empresa(id,clave,valor,unidad,fecha,autor) VALUES(1,'historico',9,'COP/kg','2025-01-01','historico');
        """)
        conexion.commit()
        conexion.close()
        original = bd.RUTA_BD
        try:
            bd.RUTA_BD = ruta
            bd.inicializar_bd()
            with app.app_context():
                senales = bd.consultar_senales("admin")
                fuentes = bd.listar_fuentes()
                indicadores = bd.listar_indicadores()
            self.assertEqual(senales[0]["titulo"], "Señal histórica")
            self.assertEqual(senales[0]["origen"], "manual")
            self.assertTrue(any(f["nombre"] == "Fuente histórica" for f in fuentes))
            self.assertEqual(indicadores[0]["clave"], "historico")
        finally:
            bd.RUTA_BD = original

    def test_worker_guardar_y_deduplicar_sin_llamada_real(self):
        self._login()
        with app.app_context():
            fuente_id = bd.buscar_fuente_por_url("https://www.ideam.gov.co/sala-de-prensa/boletines")["id"]
            fuente = next(f for f in bd.fuentes_para_escaneo() if f["id"] == fuente_id)
            ahora = worker.datetime.now(worker.timezone.utc).isoformat(timespec="seconds")
            for clave in ("precio_interno_fnc", "precio_ico_icip", "trm",
                          "precio_productor_faostat_colombia"):
                bd.registrar_intento_indicador(clave, ahora, "correcto")
        item = {"titulo": "Alerta lluvias zona cafetera", "descripcion": "Boletín de prueba institucional.",
            "implicaciones": "Posible afectación a cultivos.", "factor": "Ecológico", "ambito": "País o región",
            "tipo": "Amenaza", "horizonte": "Corto plazo", "impacto": 3, "probabilidad": 3,
            "vigencia": None, "fecha_publicacion": "2026-11-09", "justificacion": "La alerta cubre la región.",
            "evidencia": "lluvias intensas", "region_afectada": "Huila", "tipo_publicacion": "Alerta",
            "url_original": "https://www.ideam.gov.co/boletin-prueba", "impacto_produccion": "Riesgo por lluvia",
            "impacto_comercializacion": "No disponible"}
        payload = json.dumps({"success": True, "data": {"json": {"senales": [item]}}}).encode()
        respuesta_mapa = json.dumps({"success": True, "links": [{"url":
            "https://www.ideam.gov.co/boletin-prueba", "title": "Alerta lluvias zona cafetera"}]}).encode()
        paginas_extraidas = []
        def firecrawl_simulado(solicitud, *args, **kwargs):
            if solicitud.full_url.endswith("/scrape"):
                paginas_extraidas.append(solicitud.full_url)
            contenido = respuesta_mapa if solicitud.full_url.endswith("/map") else payload
            return io.BytesIO(contenido)
        with app.app_context(), patch.object(worker, "urlopen", side_effect=firecrawl_simulado):
            extraidas = worker._analizar_pagina_fuente(fuente, "test-key")
            nuevas, _, _ = worker._guardar_senales(fuente, extraidas, worker.datetime.now(worker.timezone.utc))
        self.assertGreaterEqual(nuevas, 1)
        self.assertEqual(len(paginas_extraidas), 1)
        with app.app_context():
            self.assertTrue(bd.pagina_fuente_ya_revisada("https://www.ideam.gov.co/boletin-prueba"))
        with app.app_context():
            self.assertTrue(bd.senal_ya_registrada(fuente["id"], item["titulo"], item["factor"]))
            repetidas = worker._guardar_senales(fuente, [item], worker.datetime.now(worker.timezone.utc))
        self.assertEqual(repetidas, (0, 1, 0))
        item_actualizado = {**item, "descripcion": "Boletín de prueba institucional actualizado."}
        with app.app_context():
            cambios = worker._guardar_senales(
                fuente, [item_actualizado], worker.datetime.now(worker.timezone.utc))
            historial = bd._ejecutar(
                "SELECT COUNT(*) FROM historial_senales WHERE senal_id IN "
                "(SELECT id FROM senales WHERE fuente_id=? AND lower(titulo)=lower(?) AND factor=?)",
                (fuente["id"], item["titulo"], item["factor"])).fetchone()[0]
        self.assertEqual(cambios, (0, 0, 1))
        self.assertEqual(historial, 1)

    def test_worker_local_ejecuta_ciclo_fuera_de_ruta_web(self):
        import worker_local
        resultado = {"procesadas": 1, "nuevas": 0, "duplicadas": 0, "actualizadas": 0, "errores": 0}
        with patch.object(worker, "ejecutar_escaneo", return_value=resultado) as ejecutar:
            self.assertEqual(worker_local.ejecutar_ciclo_local(), resultado)
        ejecutar.assert_called_once_with()

    def test_ia_distingue_vacio_invalido_y_bloqueo(self):
        import app as modulo_app
        self._login()
        casos = [
            ({'json': {'senales': []}}, 'La IA respondió con 0 señales PESTEL'),
            ({'json': {'senales': [{'titulo': 'Incompleto'}]}}, 'no cumplieron los campos'),
            ({'metadata': {'statusCode': 403}, 'json': {'senales': []}}, 'página de origen devolvió HTTP 403'),
            ({'metadata': {'statusCode': 200}}, 'respuesta que no se pudo interpretar'),
        ]
        with patch.dict(os.environ, {'FIRECRAWL_API_KEY': 'test-key'}):
            for datos, mensaje in casos:
                with self.subTest(mensaje=mensaje), patch.object(modulo_app, 'urlopen',
                        return_value=io.BytesIO(json.dumps({'success': True, 'data': datos}).encode())):
                    respuesta = self.client.post('/analizar-pagina', data={
                        'csrf_token': self._csrf(), 'url': 'https://ejemplo.org/cafe', 'modo': 'ia'})
                self.assertEqual(respuesta.status_code, 200)
                self.assertIn(mensaje, respuesta.text)
                self.assertIn('value="ia" selected', respuesta.text)

    def test_analisis_url_y_precio_fnc_simulados(self):
        import app as modulo_app
        self._login()
        csrf = self._csrf()
        os.environ["FIRECRAWL_API_KEY"] = "test-key"
        senal = {"titulo": "Cambio en requisitos de exportación de café", "descripcion": "La entidad publica un requisito.",
            "implicaciones": "Verificar documentación antes de exportar.", "factor": "Legal", "ambito": "Sector",
            "tipo": "Información de seguimiento", "horizonte": "Corto plazo", "impacto": 2,
            "probabilidad": 5, "vigencia": None, "fecha_publicacion": "2026-11-09",
            "justificacion": "La fuente describe el nuevo requisito.", "evidencia": "requisito de exportación",
            "region_afectada": "Colombia", "tipo_publicacion": "Norma",
            "numero_norma": "Resolución 123 de 2026", "entidad_emisora": "Ministerio de Agricultura",
            "url_original": "https://ministerio.gov.co/norma-cafe", "impacto_produccion": "No disponible",
            "impacto_comercializacion": "Verificar requisitos"}
        payload = json.dumps({"success": True, "data": {"metadata": {"title": "Fuente institucional"},
            "json": {"senales": [senal]}}}).encode()
        with patch.object(modulo_app, "urlopen", side_effect=lambda *args, **kwargs: io.BytesIO(payload)):
            respuesta = self.client.post("/analizar-pagina", data={"csrf_token": csrf,
                "url": "https://ministerio.gov.co/noticias/cafe", "modo": "ia"})
        self.assertEqual(respuesta.status_code, 302)
        panel_texto = self.client.get("/").text
        self.assertIn("Radar Cafetero", panel_texto)
        self.assertIn("Resolución 123 de 2026", panel_texto)

        precios = {"precio_interno": {"valor": 2000000, "fecha": "2026-11-09"},
                   "bolsa_ny": {"valor": 250.25, "fecha": "2026-11-09"},
                   "fuente": "FNC", "url": "https://federaciondecafeteros.org/inicio/",
                   "consultado": "2026-11-09T14:00:00+00:00"}
        with patch.object(modulo_app.mercado, "obtener_precios_fnc", return_value=precios):
            respuesta_precio = self.client.post("/api/precio-fnc", data={"csrf_token": self._csrf()})
            respuesta_ico = self.client.post("/api/precio-ico", data={"csrf_token": self._csrf()})
        self.assertEqual(respuesta_precio.status_code, 200)
        self.assertEqual(respuesta_precio.json["valor"], 2000000)
        self.assertEqual(respuesta_ico.status_code, 200)
        self.assertEqual(respuesta_ico.json["valor"], 250.25)



if __name__ == "__main__":
    unittest.main()
