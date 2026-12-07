"""
Herramienta interactiva para descubrir endpoints JSON/XHR internos de tiendas online
(ej. supermercado.eroski.es, tienda.consum.es, amazon.es).

Uso:
    python3 descubrir_api.py https://supermercado.eroski.es/ "bonito"
    python3 descubrir_api.py https://www.amazon.es/ "bonito ortiz"
"""

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse


TRACKERS_IGNORADOS = (
    "google-analytics", "googletagmanager", "doubleclick", "facebook",
    "sentry", "datadog", "hotjar", "clarity", "cookiebot", "onetrust",
    "bing.com", "tiktok", "criteo", "amazon-adsystem"
)

CLAVES_PRECIO = ("price", "precio", "pvp", "offer", "amount", "salesprice", "unitprice")


def _contiene_pista(texto, palabra_filtro):
    low = texto.lower()
    tiene_precio = any(k in low for k in CLAVES_PRECIO)
    tiene_filtro = bool(palabra_filtro) and (palabra_filtro.lower() in low)
    return tiene_precio or tiene_filtro


async def capturar_apis(url_inicial, palabra_filtro="", salida="api_descubierta.json"):
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("❌ Necesitas Playwright instalado: pip install playwright && playwright install chromium")
        return

    capturas = []
    vistas = set()

    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch(headless=False)
        except Exception:
            browser = await p.chromium.launch(channel="chrome", headless=False)
        context = await browser.new_context(
            locale="es-ES",
            timezone_id="Europe/Madrid",
            viewport={"width": 1366, "height": 860},
        )
        page = await context.new_page()

        async def _on_response(response):
            try:
                req = response.request
                if req.resource_type not in ("xhr", "fetch"):
                    return
                r_url = response.url
                if any(t in r_url.lower() for t in TRACKERS_IGNORADOS):
                    return
                ctype = (response.headers.get("content-type") or "").lower()
                if "json" not in ctype and "javascript" not in ctype and "text/plain" not in ctype:
                    return

                body = await response.text()
                if not body or len(body) > 500_000:
                    return
                if not _contiene_pista(f"{r_url} {body[:4000]}", palabra_filtro):
                    return

                clave = f"{req.method}:{r_url}"
                if clave in vistas:
                    return
                vistas.add(clave)

                try:
                    payload = json.loads(body)
                except Exception:
                    payload = body[:1500]

                item = {
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "method": req.method,
                    "status": response.status,
                    "url": r_url,
                    "host": urlparse(r_url).netloc,
                    "post_data": req.post_data[:500] if req.post_data else None,
                    "response_sample": payload if isinstance(payload, str) else json.loads(json.dumps(payload)[:3000]) if len(json.dumps(payload)) < 3000 else body[:2000],
                }
                capturas.append(item)
                print(f"🔌 [{response.status}] {req.method} {r_url[:110]}")
            except Exception:
                pass

        page.on("response", _on_response)

        print(f"🌐 Abriendo {url_inicial} ...")
        print("👉 Busca el producto en el navegador (ej. 'bonito ortiz'), entra en su ficha y cuando termines CIERRA la ventana del navegador o pulsa Ctrl+C.")
        await page.goto(url_inicial, wait_until="domcontentloaded", timeout=30000)

        try:
            while not page.is_closed():
                await asyncio.sleep(0.5)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            await browser.close()

    out_path = Path(salida)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(capturas, f, indent=2, ensure_ascii=False)

    print(f"\n✅ Capturadas {len(capturas)} peticiones relevantes en: {out_path.resolve()}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Uso: python3 descubrir_api.py <URL> [palabra_filtro] [archivo_salida.json]")
        print("Ejemplo Eroski: python3 descubrir_api.py https://supermercado.eroski.es/ bonito eroski_api.json")
        print("Ejemplo Amazon: python3 descubrir_api.py https://www.amazon.es/ bonito amazon_api.json")
        sys.exit(1)

    url = sys.argv[1]
    filtro = sys.argv[2] if len(sys.argv) > 2 else ""
    out = sys.argv[3] if len(sys.argv) > 3 else "api_descubierta.json"
    asyncio.run(capturar_apis(url, filtro, out))
