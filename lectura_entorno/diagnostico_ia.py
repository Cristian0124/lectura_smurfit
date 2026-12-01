"""Consulta de diagnóstico: no ejecuta rutas ni guarda señales en la base del proyecto."""
import ast
import json
import os
import tempfile
import sys
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError


def main():
    with tempfile.TemporaryDirectory(prefix="radar-diagnostico-") as temporal:
        os.environ.pop("DATABASE_URL", None)
        os.environ["DB"] = str(Path(temporal) / "diagnostico.sqlite3")
        import app
        # Reproduce exactamente el payload de la ruta, sin ejecutar su guardado.
        arbol = ast.parse(Path(app.__file__).read_text(encoding="utf-8"))
        ruta = next(n for n in arbol.body if isinstance(n, ast.FunctionDef) and n.name == "analizar_pagina")
        asignacion = next(n for n in ast.walk(ruta) if isinstance(n, ast.Assign)
                          and any(isinstance(t, ast.Name) and t.id == "payload" for t in n.targets))
        url = sys.argv[1] if len(sys.argv) > 1 else "https://www.nespresso.com/co/es/order/capsules/original"
        payload = eval(compile(ast.Expression(asignacion.value), "payload", "eval"),
                       {"json": json, "url": url, "esquema_senales_estructuradas": app.esquema_senales_estructuradas})
        solicitud = Request("https://api.firecrawl.dev/v2/scrape", data=payload,
                            headers={"Authorization": "Bearer " + os.environ["FIRECRAWL_API_KEY"],
                                     "Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(solicitud, timeout=120) as respuesta:
                resultado = json.load(respuesta)
            datos = resultado.get("data") or {}
            meta = datos.get("metadata") or {}
            print(json.dumps({"success": resultado.get("success"), "title": meta.get("title"),
                              "statusCode": meta.get("statusCode"), "json": datos.get("json"),
                              "warning": datos.get("warning")}, ensure_ascii=True))
        except HTTPError as error:
            print("HTTP", error.code)


if __name__ == "__main__":
    main()
