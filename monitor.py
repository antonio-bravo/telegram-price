import asyncio
import aiohttp
import csv
import hashlib
import html
import json
import os
import re
import sys
import time
import random
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

# LIBRERÍA CLAVE: Imita la huella digital TLS de Chrome (con fallback seguro)
try:
    from curl_cffi import requests as curl_requests
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
except ImportError:
    curl_requests = None
    CurlAsyncSession = None

# Mantenemos requests estándar para Telegram y reintentos
import requests 
import urllib3
from requests.adapters import HTTPAdapter
from ddgs import DDGS

# ============================================================
# RUTAS Y ARCHIVOS
# ============================================================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR))
CONFIG_FILE = Path(os.getenv("CONFIG_PATH", os.getenv("CONFIG_FILE", DATA_DIR / "config.json")))
STATE_FILE = Path(os.getenv("STATE_PATH", os.getenv("STATE_FILE", DATA_DIR / "monitor_state.json")))
HISTORY_FILE = Path(os.getenv("HISTORY_PATH", os.getenv("HISTORY_FILE", DATA_DIR / "historico.csv")))

TERMINOS_EXCLUSION_DEFECTO = [
    "reacondicionado", "refurbished", "recertified",
    "segunda mano", "usado", "used", "renewed",
    "cable", "carcasa", "caddy", "funda", "dock", "adaptador"
]

TIENDAS_ALIMENTACION_DEFECTO = [
    "carrefour.es", "alcampo.es", "elcorteingles.es", "hipercor.es",
    "makro.es", "dia.es", "eroski.es", "consum.es", "miravia.es",
    "gadisline.com", "condisline.com"
]

UNIDADES_ALIMENTACION = {"g", "gr", "grs", "kg", "ml", "cl", "l", "lt", "ud", "uds"}

COLUMNAS_CSV = [
    "fecha", "producto_id", "producto", "tienda", "pais",
    "precio_producto", "envio", "envio_confirmado", "total_unidad_con_envio",
    "cantidad", "total_pedido_con_envio", "precio_unidad_medida", "cumple_objetivo", "url",
]

# ============================================================
# CARGA DE CONFIGURACION Y ESTADO
# ============================================================
def cargar_configuracion():
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)
    config.setdefault("solo_union_europea", True)
    if "buscar_en_europa" in config and "solo_union_europea" not in config:
        config["solo_union_europea"] = config["buscar_en_europa"]
    config.setdefault("pais", "España")
    config.setdefault("moneda", "EUR")
    config.setdefault("tasa_pln_eur", 0.235)
    config.setdefault("incluir_wallapop_vinted", True)
    config.setdefault("ignorar_vendidos", True)
    config.setdefault("envio_wallapop_vinted_estimado", 4.50)
    config.setdefault("envio_europa_estimado", 6.50)
    config.setdefault("incluir_envio", True)
    config.setdefault("exigir_envio_confirmado", False)
    config.setdefault("envio_por_defecto", 4.50)
    config.setdefault("notificar_bajadas", True)
    config.setdefault("solo_nuevas_ofertas", True)
    config.setdefault("aplicar_cheque_regalo_en_objetivo", True)
    config.setdefault("incluir_alimentacion", True)
    config.setdefault("tiendas_alimentacion", list(TIENDAS_ALIMENTACION_DEFECTO))
    config.setdefault("ddg_delay_min_segundos", float(os.getenv("DDG_DELAY_MIN", "8.0")))
    config.setdefault("ddg_delay_max_segundos", float(os.getenv("DDG_DELAY_MAX", "15.0")))
    config.setdefault("ddg_proxy", os.getenv("DDG_PROXY", "").strip() or None)
    config.setdefault("ddg_backend", os.getenv("DDG_BACKEND", "").strip() or "auto")
    config.setdefault("ddg_cooldown_horas", float(os.getenv("DDG_COOLDOWN_HORAS", "6.0")))
    config.setdefault("ddg_max_consultas_por_ciclo", int(os.getenv("DDG_MAX_CONSULTAS", "15")))
    config.setdefault("excluir_terminos", list(TERMINOS_EXCLUSION_DEFECTO))
    config.setdefault("productos", [])
    return config

def cargar_estado():
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                datos = json.load(f)
                if isinstance(datos, dict):
                    datos.setdefault("ofertas", {})
                    # Limpiamos registros sin alerta previa para no bloquear ofertas futuras
                    datos["ofertas"] = {
                        k: v for k, v in datos["ofertas"].items()
                        if isinstance(v, dict) and v.get("ultima_alerta") is not None
                    }
                    return datos
        except (OSError, json.JSONDecodeError):
            print("Estado anterior inválido. Se inicia uno nuevo.")
    return {"ofertas": {}}

def guardar_estado(estado):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporal = STATE_FILE.with_suffix(".tmp")
    try:
        with open(temporal, "w", encoding="utf-8") as f:
            json.dump(estado, f, indent=2, ensure_ascii=False)
        try:
            temporal.replace(STATE_FILE)
        except OSError:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(estado, f, indent=2, ensure_ascii=False)
            if temporal.exists():
                temporal.unlink()
    except Exception as e:
        print(f"⚠️ Error al guardar estado: {e}")

# ============================================================
# EXTRACCION Y PARSEO DE NUMEROS, PRECIOS Y ENVIOS
# ============================================================
TASA_PLN_A_EUR = 0.235

def convertir_numero(texto):
    if isinstance(texto, (int, float)):
        return float(texto)
    texto = str(texto).replace("\u00a0", " ").replace("&nbsp;", " ")
    texto = re.sub(r'[,.](?:-+|\u2013+|\u2014+)(?:\*)?', ',00', texto)
    m = re.search(r"(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d+)?)", texto)
    if not m:
        raise ValueError(f"No se encontró un número válido en: {texto}")
    num_str = m.group(1).strip()
    if "," in num_str and "." in num_str:
        if num_str.rfind(",") > num_str.rfind("."):
            num_str = num_str.replace(".", "").replace(",", ".")
        else:
            num_str = num_str.replace(",", "")
    elif "," in num_str:
        num_str = num_str.replace(",", ".")
    return float(num_str)

def extraer_precio_amazon(texto):
    if not texto: return None

    def _extraer_de_snippet(snippet):
        # Evitar precios tachados (PVP recomendado / basisPrice) o precios sin IVA
        snippet_lower = snippet.lower()
        if any(bad in snippet_lower[:120] for bad in ["basisprice", "a-text-price", "taxexclusive", "sin iva", "excl. vat", "ohne mwst"]):
            return None
        m_off = re.search(r"""class=["\x27][^"\x27]*a-offscreen[^"\x27]*["\x27][^>]*>([^<]+)</span>""", snippet, re.IGNORECASE)
        if m_off and re.search(r'\d', m_off.group(1)):
            try:
                val = convertir_numero(m_off.group(1))
                if 0.10 <= val <= 100000: return val
            except ValueError: pass
        m_whole = re.search(r"""class=["\x27]a-price-whole["\x27][^>]*>(\d+).*?class=["\x27]a-price-fraction["\x27][^>]*>(\d+)""", snippet, re.DOTALL | re.IGNORECASE)
        if m_whole:
            try:
                val = float(f"{m_whole.group(1)}.{m_whole.group(2)}")
                if 0.10 <= val <= 100000: return val
            except ValueError: pass
        return None

    # 1. PRIORIDAD MÁXIMA: Precio visible real a pagar (priceToPay / reinventPricePriceToPayMargin / apex-pricetopay-value)
    # Iterar sobre todas las ocurrencias por si la primera está en un bloque oculto/plantilla
    for id_contenedor in ["corePriceDisplay_desktop_feature_div", "corePrice_desktop", "apex_desktop", "desktop_buybox", "buybox", "corePrice_feature_div", "centerCol"]:
        for m_id in re.finditer(re.escape(id_contenedor), texto):
            zona = texto[m_id.start():m_id.start()+8000]
            for cls in ["priceToPay", "reinventPricePriceToPayMargin", "apex-pricetopay-value"]:
                for m_cls in re.finditer(re.escape(cls), zona):
                    val = _extraer_de_snippet(zona[max(0, m_cls.start()-50):m_cls.start()+1500])
                    if val is not None: return val

    # 2. Clases directas de precio a pagar en cualquier punto del BuyBox
    for cls in ["priceToPay", "reinventPricePriceToPayMargin", "apex-pricetopay-value"]:
        for m_cls in re.finditer(re.escape(cls), texto):
            val = _extraer_de_snippet(texto[max(0, m_cls.start()-50):m_cls.start()+1500])
            if val is not None: return val

    # 3. Input oficial de precio visible para el cliente (siempre incluye IVA)
    m_cust = re.search(r"""<input[^>]+name=["\x27]items\[0\.base\]\[customerVisiblePrice\]\[amount\]["\x27][^>]+value=["\x27]([\d.,]+)["\x27]""", texto, re.IGNORECASE)
    if m_cust:
        try:
            val = convertir_numero(m_cust.group(1))
            if 0.10 <= val <= 100000: return val
        except ValueError: pass

    # 4. Contenedores principales de precio de Amazon (fallback si no tiene clase priceToPay)
    for id_contenedor in ["corePriceDisplay_desktop_feature_div", "corePrice_desktop", "apex_desktop", "desktop_buybox", "buybox", "corePrice_feature_div"]:
        pos = texto.find(id_contenedor)
        if pos != -1:
            val = _extraer_de_snippet(texto[pos:pos+4000])
            if val is not None: return val

    # 5. Selectores clásicos de Amazon
    m_pb = re.search(r"""id=["\x27](?:priceblock_ourprice|priceblock_dealprice|price_inside_buybox)["\x27][^>]*>([^<]+)</span>""", texto, re.IGNORECASE)
    if m_pb:
        try:
            val = convertir_numero(m_pb.group(1))
            if 0.10 <= val <= 100000: return val
        except ValueError: pass

    # 6. Inputs ocultos y JSON de twister (último recurso porque a veces contienen precio neto sin IVA)
    patrones_input = [
        r"""<input[^>]+id=["\x27]twister-plus-price-data-price["\x27][^>]+value=["\x27]([\d.,]+)["\x27]""",
        r"""<input[^>]+name=["\x27]priceValue["\x27][^>]+value=["\x27]([\d.,]+)["\x27]""",
        r"""<input[^>]+id=["\x27]displayedPrice["\x27][^>]+value=["\x27]([\d.,]+)["\x27]""",
    ]
    for p in patrones_input:
        m = re.search(p, texto, re.IGNORECASE)
        if m:
            try:
                val = convertir_numero(m.group(1))
                if 0.10 <= val <= 100000: return val
            except ValueError: pass

    m_twister = re.search(r"""twister-plus-buying-options-price-data["\x27][^>]*>(\{.*?\})</div>""", texto, re.DOTALL)
    if m_twister:
        m_amt = re.search(r"""["\x27]priceAmount["\x27]\s*:\s*([\d.]+)""", m_twister.group(1))
        if m_amt:
            try:
                val = convertir_numero(m_amt.group(1))
                if 0.10 <= val <= 100000: return val
            except ValueError: pass

    # 7. Ofertas de otros vendedores (OLP / "opciones desde")
    m_olp = re.search(r"""href=["\x27][^"\x27]*(?:/gp/offer-listing/|/dp-olp/)[^"\x27]*["\x27][^>]*>.*?<span[^>]*class=["\x27][^"\x27]*a-offscreen[^"\x27]*["\x27][^>]*>([^<]+)</span>""", texto, re.DOTALL | re.IGNORECASE)
    if m_olp:
        try:
            val = convertir_numero(m_olp.group(1))
            if 0.10 <= val <= 100000: return val
        except ValueError: pass

    pos_olp_widget = texto.find("olpLinkWidget_feature_div")
    if pos_olp_widget != -1:
        zona_olp = re.sub(r'<[^>]+>', ' ', texto[pos_olp_widget:pos_olp_widget+2500])
        m_desde = re.search(r'(?:desde|from|ab|da|à partir de)\s*(\d+(?:[.,]\d{1,2})?)\s*€', zona_olp, re.IGNORECASE)
        if m_desde:
            try:
                val = convertir_numero(m_desde.group(1))
                if 0.10 <= val <= 100000: return val
            except ValueError: pass

    # En Amazon NUNCA usar fallback global para evitar capturar anuncios patrocinados de otros artículos
    return None

KEEPA_DOMAIN_IDS = {
    "amazon.com": 1, "amazon.co.uk": 2, "amazon.de": 3, "amazon.fr": 4,
    "amazon.co.jp": 5, "amazon.ca": 6, "amazon.it": 8, "amazon.es": 9,
    "amazon.nl": 10, "amazon.com.be": 16, "amazon.pl": 18,
}

def extraer_detalles_amazon(texto, url, precio_actual=None):
    """Extrae metadatos estilo Keepa (vendedor, logística FBA/Amazon, PVP tachado, cupón, enlace Keepa)."""
    if not texto or not url:
        return None
    texto_unescaped = html.unescape(texto)
    parsed = urlparse(url)
    domain = parsed.netloc.lower().removeprefix("www.")
    if "amazon." not in domain:
        return None

    info = {}

    # 1. Enlace directo al histórico de precios en Keepa
    m_asin = re.search(r'/(?:dp|gp/product)/([A-Z0-9]{10})', parsed.path)
    domain_id = next((v for k, v in KEEPA_DOMAIN_IDS.items() if k in domain), None)
    if m_asin and domain_id:
        info["asin"] = m_asin.group(1)
        info["keepa_url"] = f"https://keepa.com/#!product/{domain_id}-{m_asin.group(1)}"

    # 2. Vendedor y Logística (Amazon Directo vs FBA vs Tercero)
    vendedor = None
    enviado_por = None

    zona_seller = ""
    for marker in ['id="tabular-buybox"', "id='tabular-buybox'", "fulfillerInfoFeature_feature_div", "merchantInfoFeature_feature_div", 'id="merchant-info"', "id='merchant-info'"]:
        pos_m = texto_unescaped.find(marker)
        if pos_m != -1:
            zona_seller = texto_unescaped[pos_m:pos_m+3500]
            break

    if zona_seller:
        zona_clean = re.sub(r'<[^>]+>', ' ', zona_seller)
        zona_clean = re.sub(r'\s+', ' ', zona_clean).strip()
        zona_lower = zona_clean.lower()

        if re.search(r'(?:vendido y enviado por amazon|sold and shipped by amazon|verkauf und versand durch amazon|venduto e spedito da amazon|expédié et vendu par amazon|remitente\s*/\s*vendedor\s*:?\s*amazon)', zona_lower):
            vendedor = "Amazon"
            enviado_por = "Amazon"
        else:
            m_rv = re.search(r'remitente\s*/\s*vendedor\s*:?\s*([A-Za-z0-9À-ÿ\s.,&_-]{2,45}?)(?:\s+(?:remitente|vendedor|se puede|devoluciones|pago|política|ver|see|detalles)|$)', zona_clean, re.IGNORECASE)
            if m_rv:
                vendedor = m_rv.group(1).strip(" .:-")
                # Si el nombre aparece repetido (ej. "MarcMax GmbH MarcMax GmbH" por dos divs juntos), quedarnos con una sola copia
                palabras_v = vendedor.split()
                if len(palabras_v) >= 2 and len(palabras_v) % 2 == 0 and palabras_v[:len(palabras_v)//2] == palabras_v[len(palabras_v)//2:]:
                    vendedor = " ".join(palabras_v[:len(palabras_v)//2])
                enviado_por = vendedor
            else:
                m_env = re.search(r'(?:env[ií]o desde|enviado por|remitente|ships from|versandt durch|spedito da|expédié par)\s*:?\s*([A-Za-z0-9À-ÿ\s.,&_-]{2,45}?)(?:\s+(?:vendido|vendedor|sold|verkauf|venduto|vendu|ver|see|detalles|política)|$)', zona_clean, re.IGNORECASE)
                if m_env:
                    enviado_por = m_env.group(1).strip(" .:-")
                m_vend = re.search(r'(?:vendido por|vendedor|sold by|verkäufer|venduto da|vendu par)\s*:?\s*([A-Za-z0-9À-ÿ\s.,&_-]{2,45}?)(?:\s+(?:enviado|remitente|ships|versandt|spedito|expédié|y\s+enviado|and\s+fulfilled|und\s+versand|ver|see|detalles|se puede|devoluciones|pago)|$)', zona_clean, re.IGNORECASE)
                if m_vend:
                    vendedor = m_vend.group(1).strip(" .:-")

    if vendedor and "amazon" in vendedor.lower():
        info["tipo_vendedor"] = "🟠 Amazon Directo (Vendido y enviado por Amazon)"
    elif enviado_por and "amazon" in enviado_por.lower():
        v_txt = vendedor or "Tercero"
        info["tipo_vendedor"] = f"🔵 Nuevo FBA ({v_txt} · Envío por Amazon)"
    elif vendedor:
        info["tipo_vendedor"] = f"🟣 Nuevo Tercero ({vendedor})"

    # 3. PVP recomendado / Precio anterior tachado (basisPrice)
    for id_cont in ["corePriceDisplay_desktop_feature_div", "corePrice_desktop", "apex_desktop"]:
        pos = texto_unescaped.find(id_cont)
        if pos != -1:
            zona_p = texto_unescaped[pos:pos+4000]
            m_basis = re.search(r'(?:basisPrice|a-text-price)[^>]*>.*?class=["\'][^"\']*a-offscreen[^"\']*["\'][^>]*>([^<]+)</span>', zona_p, re.DOTALL | re.IGNORECASE)
            if m_basis:
                try:
                    pvp = convertir_numero(m_basis.group(1))
                    if pvp and (precio_actual is None or pvp > precio_actual * 1.02) and pvp <= 100000:
                        info["pvp_tachado"] = pvp
                        if precio_actual:
                            info["descuento_pct"] = round((1 - (precio_actual / pvp)) * 100)
                        break
                except ValueError:
                    pass

    # 4. Cupón de descuento activo
    m_cup = re.search(r'(?:id=["\']couponBadge[^"\']*["\'][^>]*>|class=["\'][^"\']*couponLabelText[^"\']*["\'][^>]*>|promoPriceBlockMessage[^>]*>)(.{0,400})', texto_unescaped, re.DOTALL | re.IGNORECASE)
    if m_cup:
        cup_txt = re.sub(r'<[^>]+>', ' ', m_cup.group(1))
        cup_txt = re.sub(r'\s+', ' ', cup_txt).strip()
        m_ahorro = re.search(r'(?:aplicar\s+cup[óo]n\s+de\s+|ahorra\s+|cup[óo]n\s+(?:de|del)\s+|save\s+|coupon\s+|rabatt\s+)([\d.,]+\s*(?:€|%))', cup_txt, re.IGNORECASE)
        if m_ahorro:
            info["cupon"] = m_ahorro.group(1).strip()

    return info

def es_articulo_disponible(texto, url):
    if not texto or not url:
        return True
    texto_lower = texto.lower()
    url_lower = url.lower()

    # 1. WALLAPOP
    if "wallapop.com" in url_lower:
        if '"httpcode":404' in texto_lower or '"httpcode": 404' in texto_lower or "no hemos encontrado lo que buscas" in texto_lower:
            return False
        patrones_wallapop_sold = [
            r'["\']sold["\']\s*:\s*true',
            r'["\']reserved["\']\s*:\s*true',
            r'["\']status["\']\s*:\s*["\'](?:sold|reserved|expired|deleted|not_available)["\']',
            r'class=["\'][^"\']*(?:itemdetailstatus|badge|status)[^"\']*["\'][^>]*>\s*(?:vendido|reservado|sold|reserved)\s*<',
            r'<button[^>]*disabled[^>]*>.*?(?:reservado|vendido).*?</button>',
            r'\b(?:este producto ya se ha vendido|artículo no disponible|producto no disponible)\b',
        ]
        for p in patrones_wallapop_sold:
            if re.search(p, texto_lower):
                return False
        return True

    # 2. VINTED
    if "vinted." in url_lower:
        patrones_vinted_sold = [
            r'["\']is_closed["\']\s*:\s*true',
            r'["\']is_reserved["\']\s*:\s*true',
            r'["\']status["\']\s*:\s*["\'](?:sold|closed)["\']',
            r'data-testid=["\']item-status["\'][^>]*>\s*(?:vendido|vendu|sold|verkauft|venduto)\s*<',
            r'\b(?:este artículo está vendido|este artículo está reservado|cet article est vendu|this item is sold)\b',
        ]
        for p in patrones_vinted_sold:
            if re.search(p, texto_lower):
                return False
        return True

    # 3. EBAY
    if "ebay." in url_lower:
        patrones_ebay_sold = [
            r'\b(?:este artículo se ha vendido|el anuncio ha finalizado|este anuncio ha finalizado|this listing was ended|this item is out of stock)\b',
            r'class=["\'][^"\']*(?:ended-status|status-banner)[^"\']*["\'][^>]*>(?:finalizado|vendido|ended|sold)',
        ]
        for p in patrones_ebay_sold:
            if re.search(p, texto_lower):
                return False
        return True

    # 4. AMAZON (Disponibilidad principal)
    if "amazon." in url_lower:
        m_avail = re.search(r'id=["\']availability["\'][^>]*>(.{0,800}?)</div>', texto_lower, re.DOTALL)
        if m_avail:
            avail_text = re.sub(r'<[^>]+>', ' ', m_avail.group(1))
            avail_text = re.sub(r'\s+', ' ', avail_text).strip()
            patron_amz_no_disp = r'\b(?:no disponible|agotado|currently unavailable|out of stock|temporarily out of stock|derzeit nicht verfügbar|nicht auf lager|actuellement indisponible|temporairement en rupture|attualmente non disponibile)\b'
            if re.search(patron_amz_no_disp, avail_text):
                # Si hay botón de añadir al carrito o enlaces a ofertas de otros vendedores (OLP), sigue disponible
                if not re.search(r'id=["\']add-to-cart-button["\']|/gp/offer-listing/|/dp-olp/', texto_lower):
                    return False

    return True

# Retrocompatibilidad
es_articulo_disponible_c2c = es_articulo_disponible

def extraer_precio(texto, url=""):
    if not texto:
        return None
    texto_unescaped = html.unescape(texto)

    # 1. Extractor especializado para Amazon
    if url and ("amazon." in url.lower() or "/dp/" in url.lower()):
        p_amz = extraer_precio_amazon(texto_unescaped)
        if p_amz is not None:
            return p_amz
        return None  # Si Amazon no tiene precio en su buybox/inputs, no inventar con anuncios o carruseles

    # 2. Extractor especializado para Wallapop
    if url and "wallapop.com" in url.lower():
        # JSON en __NEXT_DATA__
        m_w_json = re.search(r'["\']price["\']\s*:\s*\{[^}]*?["\']amount["\']\s*:\s*([\d.]+)', texto_unescaped)
        if m_w_json:
            try:
                p = float(m_w_json.group(1))
                if 0.10 <= p <= 100000: return p
            except ValueError: pass
        # En el título de la página (ej: 'por 319,95 EUR' o 'per 319,95 EUR')
        m_w_title = re.search(r'(?:por|per|for|pour)\s*([\d.,]+)\s*(?:€|eur)\b', texto_unescaped, re.IGNORECASE)
        if m_w_title:
            try:
                p = float(m_w_title.group(1).replace(",", "."))
                if 0.10 <= p <= 100000: return p
            except ValueError: pass
        # Elemento DOM de precio
        m_w_dom = re.search(r'class=["\'][^"\']*(?:itemprice|item-detail-price)[^"\']*["\'][^>]*>.*?([\d.,]+)\s*€', texto_unescaped, re.DOTALL | re.IGNORECASE)
        if m_w_dom:
            try:
                p = float(m_w_dom.group(1).replace(",", "."))
                if 0.10 <= p <= 100000: return p
            except ValueError: pass

    # 3. Extractor especializado para PcComponentes
    if url and "pccomponentes.com" in url.lower():
        m_pcc = re.search(r'id=["\']pdp-price["\'][^>]*>([^\x3c]+)</span>', texto_unescaped, re.IGNORECASE) or re.search(r'id=["\']precio-main["\'][^>]*>.*?<span[^>]*>([^\x3c]+)</span>', texto_unescaped, re.DOTALL | re.IGNORECASE) or re.search(r'data-price=["\']([\d.,]+)["\']', texto_unescaped, re.IGNORECASE)
        if m_pcc:
            try:
                clean = re.sub(r"[^\d.,]", "", m_pcc.group(1).replace(",", "."))
                p = float(clean)
                if 0.10 <= p <= 100000: return p
            except ValueError: pass

    # 4. Extractor especializado para Geizhals y Guenstiger
    if url and any(x in url.lower() for x in ["geizhals.", "guenstiger."]):
        m_gh = re.search(r'class=["\'][^"\']*(?:gh_price|notrans|offer__price|price-tag)[^"\']*["\'][^>]*>.*?([\d.,]+)\s*€', texto_unescaped, re.DOTALL | re.IGNORECASE) or re.search(r'(?:ab|desde)\s*(?:€\s*)?([\d.,]+)\s*(?:€)?', texto_unescaped, re.IGNORECASE)
        if m_gh:
            try:
                clean = re.sub(r"[^\d.,]", "", m_gh.group(1).replace(",", "."))
                val = float(clean)
                if 0.10 <= val <= 100000: return val
            except ValueError: pass

    moneda = r"(?:€|eur(?:os)?)"
    texto_limpio = re.sub(rf"\b(?:under|moins de|sous|menos de|unter|less than|sotto|gifts under|regalos por debajo de|cadeaux de moins de)\s+\d+(?:[.,]\d+)?\s*{moneda}(?!\w)", "", texto_unescaped, flags=re.IGNORECASE)
    texto_limpio = re.sub(rf"\b(?:desde\s+)?\d+(?:[.,]\d+)?\s*{moneda}?\s*(?:/|\s*al\s*|\s*por\s*|\s*cada\s*)?(?:mes|m|month|monat)\b", "", texto_limpio, flags=re.IGNORECASE)
    texto_limpio = re.sub(rf"\b\d+\s*(?:cuotas?|plazos?|meses)\s*(?:de)?\s*\d+(?:[.,]\d+)?\s*{moneda}(?!\w)", "", texto_limpio, flags=re.IGNORECASE)
    texto_limpio = re.sub(rf"\b(?:ahorra|ahorro|descuento|rebaja|save|rabatt|remise|économisez)\s*(?:de|hasta|up to|jusqu'à)?\s*\d+(?:[.,]\d+)?\s*{moneda}(?!\w)", "", texto_limpio, flags=re.IGNORECASE)
    texto_limpio = re.sub(rf"\b(?:antes|pvp|precio anterior|precio recomendado|was|statt|au lieu de)\s*:\s*\d+(?:[.,]\d+)?\s*{moneda}(?!\w)", "", texto_limpio, flags=re.IGNORECASE)
    texto_limpio = re.sub(rf"\d+(?:[.,]\d+)?\s*{moneda}\s*/\s*(?:kg|kilo|g|gr|100\s*g|l|litro|ml|100\s*ml|ud|unidad)\b", "", texto_limpio, flags=re.IGNORECASE)
    texto_limpio = re.sub(rf"\b(?:env[ií]o\s+gratis|pedido\s+m[ií]nimo|compra\s+m[ií]nima|a\s+partir\s+de|desde)\s+(?:de\s+)?\d+(?:[.,]\d+)?\s*{moneda}(?!\w)", "", texto_limpio, flags=re.IGNORECASE)

    # 5. JSON-LD estructurado
    for m in re.finditer(r'<script[^>]*type=[\'"]application/ld\+json[\'"][^>]*>(.*?)</script>', texto_limpio, re.DOTALL | re.IGNORECASE):
        try:
            datos_ld = json.loads(m.group(1))
            bloques = []
            if isinstance(datos_ld, list): bloques.extend(datos_ld)
            elif isinstance(datos_ld, dict):
                if "@graph" in datos_ld and isinstance(datos_ld["@graph"], list): bloques.extend(datos_ld["@graph"])
                else: bloques.append(datos_ld)
            for b in bloques:
                if not isinstance(b, dict): continue
                offers = b.get("offers")
                lista_ofertas = []
                if isinstance(offers, list): lista_ofertas.extend(offers)
                elif isinstance(offers, dict):
                    if isinstance(offers.get("offers"), list): lista_ofertas.extend(offers["offers"])
                    lista_ofertas.append(offers)
                elif "price" in b or "lowPrice" in b: lista_ofertas.append(b)
                for off in lista_ofertas:
                    if not isinstance(off, dict): continue
                    avail = str(off.get("availability", "")).lower()
                    if any(s in avail for s in ["outofstock", "soldout", "discontinued"]): continue
                    val = off.get("price") or off.get("lowPrice") or off.get("highPrice")
                    if val is None:
                        ps = off.get("priceSpecification")
                        if isinstance(ps, dict): val = ps.get("price") or ps.get("minPrice")
                        elif isinstance(ps, list) and ps: val = ps[0].get("price") if isinstance(ps[0], dict) else None
                    if val is not None:
                        try:
                            precio_ld = convertir_numero(val)
                            curr = str(off.get("priceCurrency", "")).upper()
                            if curr == "PLN": precio_ld = round(precio_ld * TASA_PLN_A_EUR, 2)
                            if 0.10 <= precio_ld <= 100000: return precio_ld
                        except ValueError: pass
        except Exception: pass

    # 6. Metadatos HTML
    m_meta = re.search(r'<meta[^>]+(?:property|name)=[\'"][^\'"]*(?:price:amount|data1|price)[\'"][^>]+content=[\'"]([^\'"]+)[\'"]', texto_limpio, re.IGNORECASE) or re.search(r'<meta[^>]+content=[\'"]([^\'"]+)[\'"][^>]+(?:property|name)=[\'"][^\'"]*(?:price:amount|data1|price)[\'"]', texto_limpio, re.IGNORECASE)
    if m_meta:
        try:
            p = convertir_numero(m_meta.group(1))
            if 0.10 <= p <= 100000: return p
        except ValueError: pass

    m_itemprop = re.search(r'<[^>]+itemprop=[\'"](?:price|lowPrice|highPrice)[\'"][^>]*content=[\'"]([^\'"]+)[\'"]', texto_limpio, re.IGNORECASE) or re.search(r'<[^>]+content=[\'"]([^\'"]+)[\'"][^>]*itemprop=[\'"](?:price|lowPrice|highPrice)[\'"]', texto_limpio, re.IGNORECASE)
    if m_itemprop:
        try:
            p = convertir_numero(m_itemprop.group(1))
            if 0.10 <= p <= 100000: return p
        except ValueError: pass

    # 7. MediaMarkt, PcComponentes, Next.js y JSON de compra
    m_mm = re.search(r'<span[^>]*data-test=[\'"]branded-price[\'"][^>]*>([^<]+)</span>', texto_limpio, re.IGNORECASE)
    if m_mm:
        try:
            p = convertir_numero(m_mm.group(1))
            if 0.10 <= p <= 100000: return p
        except ValueError: pass

    m_mf = re.search(r'<[^>]+class=[\'"][^\'"]*(?:\bpprice\b|\bivprice\b)[^\'"]*[\'"][^>]*>([^<]+)<', texto_limpio, re.IGNORECASE) or re.search(r'<span[^>]+id=[\'"][^\'"]*price[^\'"]*[\'"][^>]*>([^<]+)<', texto_limpio, re.IGNORECASE)
    if m_mf:
        try:
            p = convertir_numero(m_mf.group(1))
            if 0.10 <= p <= 100000: return p
        except ValueError: pass

    json_price = re.search(r'[\'"](?:priceToPay|buyingPrice|priceAmount|currentPrice|salesPrice|amountInclusive|displayPrice)[\'"]\s*:\s*\{?[^}]*?[\'"]?(?:amount|value)?[\'"]?\s*:\s*[\'"]?([\d.,]+)[\'"]?', texto_limpio, re.IGNORECASE)
    if json_price:
        try:
            p = convertir_numero(json_price.group(1))
            if 0.10 <= p <= 100000: return p
        except ValueError: pass

    m_ga4 = re.search(r'["\']ecommerce["\']\s*:\s*\{.{0,400}?["\']price["\']\s*:\s*([\d.]+)', texto_limpio, re.DOTALL | re.IGNORECASE)
    if m_ga4:
        try:
            p = float(m_ga4.group(1))
            if 0.10 <= p <= 100000: return p
        except ValueError: pass

    m_next = re.search(r"""<script[^>]*id=["']__NEXT_DATA__["'][^>]*>(.*?)</script>""", texto_limpio, re.DOTALL | re.IGNORECASE)
    if m_next:
        m_cash = re.search(r"""["'](?:cash|price|salesPrice|currentPrice)["']\s*:\s*\{?[^}]*?["'](?:amount|value)?["']?\s*:\s*([\d.]+)""", m_next.group(1)) or re.search(r"""["'](?:cash|price)["']\s*:\s*\{?[^}]*?["']amount["']\s*:\s*([\d.]+)""", m_next.group(1))
        if m_cash:
            try:
                p = float(m_cash.group(1))
                if 0.10 <= p <= 100000: return p
            except ValueError: pass

    # 8. FALLBACK GENERAL EN TEXTO VISIBLE (Eliminando scripts y estilos para no leer anuncios de JavaScript)
    texto_sin_scripts = re.sub(r'<script\b[^<]*(?:(?!</script>)<[^<]*)*</script>', '', texto_limpio, flags=re.IGNORECASE)
    texto_sin_scripts = re.sub(r'<style\b[^<]*(?:(?!</style>)<[^<]*)*</style>', '', texto_sin_scripts, flags=re.IGNORECASE)
    texto_visible = re.sub(r'<[^>]+>', ' ', texto_sin_scripts)
    # Unir decimales partidos entre etiquetas HTML (ej. <span>2</span><span>,85</span><span> €</span>)
    texto_visible = re.sub(r'(\d)\s*([.,])\s*(\d{2})\b', r'\1\2\3', texto_visible)
    texto_visible = re.sub(r'\s+', ' ', texto_visible)

    patrones = [
        r"(\d{1,3}(?:[.,]\d{3})*(?:[.,](?:\d{1,2}|-+|\u2013+))?)\s*(?:\*|\s)*€",
        r"€\s*(\d{1,3}(?:[.,]\d{3})*(?:[.,](?:\d{1,2}|-+|\u2013+))?)",
    ]
    for patron in patrones:
        for coincidencia in re.finditer(patron, texto_visible, re.IGNORECASE):
            try:
                precio = convertir_numero(coincidencia.group(1))
                if 0.10 <= precio <= 100000: return precio
            except ValueError: continue
    return None

def extraer_envio(texto, url=""):
    texto_eval = texto
    if url and "amazon." in url.lower():
        # En Amazon, aislar el bloque de envío del BuyBox para no leer banners globales de Prime/35€
        m_deliv = re.search(r'id=["\'](?:deliveryBlockMessage|mir-layout-DELIVERY_BLOCK)["\'][^>]*>(.{0,2000})', texto, re.DOTALL | re.IGNORECASE)
        if m_deliv:
            texto_eval = re.sub(r'<[^>]+>', ' ', m_deliv.group(1))
        else:
            return None

    texto_lower = texto_eval.lower()
    terminos_gratis = ["envío gratis", "envio gratis", "entrega gratis", "envío gratuito", "free shipping", "free delivery", "kostenloser versand", "gratis lieferung", "livraison gratuite", "spedizione gratuita", "gratis verzending", "darmowa dostawa"]
    for termino in terminos_gratis:
        if termino in texto_lower: return 0.0
    patrones = [
        r"(?:gastos de |coste de )?env[ií]o\s*(?:desde|de|por|:)?\s*(\d+(?:[.,]\d{1,2})?)\s*€",
        r"(?:entrega|delivery|shipping)(?:\s*to\s*spain)?\s*(?:por|from|for|:)?\s*€?\s*(\d+(?:[.,]\d{1,2})?)\s*€?",
        r"(?:versand|lieferung)(?:\s*nach\s*spanien)?\s*(?:ab|für|:)?\s*(\d+(?:[.,]\d{1,2})?)\s*€",
    ]
    for patron in patrones:
        coincidencia = re.search(patron, texto_lower)
        if coincidencia:
            try: return convertir_numero(coincidencia.group(1))
            except ValueError: pass
    return None

def extraer_capacidad(texto, unidad):
    texto = texto.lower()
    unidad = unidad.lower()
    patrones = {
        "tb": r"(\d+(?:[.,]\d+)?)\s*tb",
        "gb": r"(\d+(?:[.,]\d+)?)\s*gb",
        "kg": r"(\d+(?:[.,]\d+)?)\s*(?:kg|kilos?)",
        "g": r"(\d+(?:[.,]\d+)?)\s*(?:g|gr|grs|gramos?)\b",
        "gr": r"(\d+(?:[.,]\d+)?)\s*(?:g|gr|grs|gramos?)\b",
        "ml": r"(\d+(?:[.,]\d+)?)\s*(?:ml|cc)\b",
        "cl": r"(\d+(?:[.,]\d+)?)\s*cl\b",
        "l": r"(\d+(?:[.,]\d+)?)\s*(?:l|lt|litros?)\b",
        "ud": r"(\d+)\s*(?:ud|uds|unidades?|latas?)\b",
        "uds": r"(\d+)\s*(?:ud|uds|unidades?|latas?)\b",
    }
    patron = patrones.get(unidad)
    if not patron: return None
    coincidencia = re.search(patron, texto)
    if not coincidencia: return None
    try: return convertir_numero(coincidencia.group(1))
    except ValueError: return None

_FACTORES_MASA_A_G = {"g": 1.0, "gr": 1.0, "grs": 1.0, "gramo": 1.0, "gramos": 1.0, "kg": 1000.0, "kilo": 1000.0, "kilos": 1000.0}
_FACTORES_VOL_A_ML = {"ml": 1.0, "cc": 1.0, "cl": 10.0, "l": 1000.0, "lt": 1000.0, "litro": 1000.0, "litros": 1000.0}

def _convertir_medida(valor, u_origen, u_destino):
    u_o = str(u_origen).lower().strip()
    u_d = str(u_destino).lower().strip()
    if u_o in _FACTORES_MASA_A_G and u_d in _FACTORES_MASA_A_G:
        return valor * _FACTORES_MASA_A_G[u_o] / _FACTORES_MASA_A_G[u_d]
    if u_o in _FACTORES_VOL_A_ML and u_d in _FACTORES_VOL_A_ML:
        return valor * _FACTORES_VOL_A_ML[u_o] / _FACTORES_VOL_A_ML[u_d]
    if u_o == u_d:
        return valor
    return None

def extraer_formato_oferta(texto, unidad_objetivo):
    """Extrae el peso/volumen total real de una oferta (incluyendo multipacks como 3 x 82 g)."""
    if not texto or not unidad_objetivo:
        return None
    u_dest = str(unidad_objetivo).lower().strip()
    if u_dest not in _FACTORES_MASA_A_G and u_dest not in _FACTORES_VOL_A_ML:
        return None

    # Limpiar precios unitarios tipo '42,68 €/kg' o '/100g' para no confundirlos con el formato
    limpio = re.sub(r'(?:€|eur(?:os)?)\s*/\s*\d*\s*(?:kg|kilos?|g|gr|grs|ml|cl|l|lt|litros?)\b', ' ', texto, flags=re.IGNORECASE)
    limpio = re.sub(r'/\s*(?:100\s*g|100\s*ml|kg|g|l|ml)\b', ' ', limpio, flags=re.IGNORECASE)

    u_pat = r'(kg|kilos?|g|gr|grs|gramos?|ml|cc|cl|l|lt|litros?)'
    m_multi = re.search(rf'\b(\d{{1,2}})\s*[xX×]\s*(\d+(?:[.,]\d+)?)\s*{u_pat}\b', limpio, re.IGNORECASE)
    if m_multi:
        try:
            uds = int(m_multi.group(1))
            tam = convertir_numero(m_multi.group(2))
            u_orig = m_multi.group(3).lower()
            conv = _convertir_medida(tam, u_orig, u_dest)
            if conv and 1 <= uds <= 48 and conv > 0:
                total = uds * conv
                return {
                    "cantidad_medida": total,
                    "unidad": u_dest,
                    "descripcion_formato": f"{uds} x {tam:g} {u_orig} ({total:g} {u_dest})",
                }
        except ValueError:
            pass

    m_single = re.search(rf'\b(\d+(?:[.,]\d+)?)\s*{u_pat}\b', limpio, re.IGNORECASE)
    if m_single:
        try:
            tam = convertir_numero(m_single.group(1))
            u_orig = m_single.group(2).lower()
            conv = _convertir_medida(tam, u_orig, u_dest)
            if conv and conv > 0:
                return {
                    "cantidad_medida": conv,
                    "unidad": u_dest,
                    "descripcion_formato": f"{tam:g} {u_orig}" if u_orig == u_dest else f"{tam:g} {u_orig} ({conv:g} {u_dest})",
                }
        except ValueError:
            pass
    return None

# ============================================================
# PAISES Y TIENDAS DE LA UNION EUROPEA
# ============================================================
PAISES_UE_TLD = {"es", "de", "fr", "it", "pt", "nl", "be", "at", "pl", "se", "dk", "ie", "fi", "cz", "gr", "eu"}
DOMINIOS_FUERA_UE = (".co.uk", ".uk", ".ch", ".us", ".ca", ".au", ".cn", ".jp", ".ru", "amazon.com", "amazon.co.uk", "amazon.ca", "amazon.com.au", "ebay.com", "ebay.co.uk", "idealo.co.uk", "scan.co.uk", "ebuyer.com", "overclockers.co.uk", "box.co.uk", "vinted.co.uk")
DOMINIOS_IGNORADOS = ("bing.com", "google.com", "yahoo.com", "duckduckgo.com", "doubleclick.net", "yandex.com", "baidu.com", "msn.com")

def es_tienda_ue(url):
    domain = urlparse(url).netloc.lower().removeprefix("www.")
    if any(ign in domain for ign in DOMINIOS_IGNORADOS): return False
    if domain.endswith(DOMINIOS_FUERA_UE) or any(d in domain for d in DOMINIOS_FUERA_UE): return False
    if domain.startswith(("uk.", "us.", "ca.", "au.")): return False
    partes = domain.split(".")
    tld = partes[-1] if partes else ""
    if tld in PAISES_UE_TLD: return True
    tiendas_ue_conocidas = ["amazon.es", "amazon.de", "amazon.fr", "amazon.it", "amazon.nl", "amazon.com.be", "wallapop", "vinted", "hoteudeals", "geizhals", "idealo", "guenstiger", "cenypc", "tagdip", "priceinfo", "pccomponentes", "mediamarkt", "coolmod", "neobyte", "aussar", "senetic", "europeanpc", "informaticabarata", "shopdutyfree", "alternate", "caseking", "mindfactory", "playox", "office-partner", "galaxus", "joybuy", "megekko", "yorcom", "allegro", "proline", "komputronik", "soloperaffare", "ldlc"]
    return any(t in domain for t in tiendas_ue_conocidas)

def detectar_tienda_y_pais(url):
    domain = urlparse(url).netloc.lower().removeprefix("www.")
    if "wallapop" in domain:
        if domain.startswith("it."): return "Wallapop", "🇮🇹 Wallapop Italia (2ª mano)", True
        if domain.startswith("pt."): return "Wallapop", "🇵🇹 Wallapop Portugal (2ª mano)", True
        return "Wallapop", "🇪🇸 Wallapop (2ª mano)", False
    if "vinted" in domain: return "Vinted", "🇪🇺 Vinted (2ª mano)", True
    if "amazon.es" in domain: return "Amazon España", "🇪🇸 España", False
    if "amazon.de" in domain: return "Amazon Alemania", "🇩🇪 Alemania", True
    if "amazon.fr" in domain: return "Amazon Francia", "🇫🇷 Francia", True
    if "amazon.it" in domain: return "Amazon Italia", "🇮🇹 Italia", True
    if "amazon.nl" in domain: return "Amazon Países Bajos", "🇳🇱 Países Bajos", True
    if "amazon.com.be" in domain or "amazon.be" in domain: return "Amazon Bélgica", "🇧🇪 Bélgica", True
    if "hoteudeals" in domain: return "HotEUDeals", "🇪🇺 HotEUDeals (Europa)", True
    if "geizhals" in domain: return "Geizhals (Europa)", "🇪🇺 Europa (UE)", True
    if "guenstiger" in domain: return "Guenstiger", "🇩🇪 Alemania", True
    if "cenypc" in domain: return "CenyPC", "🇵🇱 Polonia", True
    if "idealo" in domain:
        if domain.endswith(".de"): return "Idealo Alemania", "🇩🇪 Alemania", True
        if domain.endswith(".fr"): return "Idealo Francia", "🇫🇷 Francia", True
        if domain.endswith(".it"): return "Idealo Italia", "🇮🇹 Italia", True
        return "Idealo", "🇪🇺 Europa (UE)", True
    if "mindfactory" in domain: return "Mindfactory", "🇩🇪 Alemania", True
    if "playox" in domain: return "Playox", "🇩🇪 Alemania", True
    if "galaxus" in domain: return "Galaxus", "🇩🇪 Alemania", True
    if "megekko" in domain: return "Megekko", "🇳🇱 Países Bajos", True
    if "allegro" in domain: return "Allegro", "🇵🇱 Polonia", True
    if "mediamarkt" in domain:
        if domain.endswith(".de"): return "MediaMarkt Alemania", "🇩🇪 Alemania", True
        return "MediaMarkt", "🇪🇸 España", False
    if "pccomponentes" in domain: return "PcComponentes", "🇪🇸 España", False
    if "carrefour" in domain: return "Carrefour", "🇪🇸 España", False
    if "alcampo" in domain: return "Alcampo", "🇪🇸 España", False
    if "elcorteingles" in domain: return "El Corte Inglés", "🇪🇸 España", False
    if "hipercor" in domain: return "Hipercor", "🇪🇸 España", False
    if "makro" in domain: return "Makro", "🇪🇸 España", False
    if "dia.es" in domain: return "DIA", "🇪🇸 España", False
    if "eroski" in domain: return "Eroski", "🇪🇸 España", False
    if "consum" in domain: return "Consum", "🇪🇸 España", False
    if "miravia" in domain: return "Miravia", "🇪🇸 España", False
    if "aliexpress" in domain: return "AliExpress", "🇪🇸 AliExpress (España)", False
    if "gadisline" in domain: return "Gadis", "🇪🇸 España", False
    if "condisline" in domain: return "Condis", "🇪🇸 España", False
    if domain.endswith((".co.uk", ".uk")) or "amazon.co.uk" in domain: return domain, "🇬🇧 Reino Unido (Fuera UE)", True
    if domain.endswith(".es"): return domain, "🇪🇸 España", False
    if domain.endswith(".de"): return domain, "🇩🇪 Alemania", True
    if domain.endswith(".pl"): return domain, "🇵🇱 Polonia", True
    if domain.endswith(".nl"): return domain, "🇳🇱 Países Bajos", True
    if domain.endswith(".it"): return domain, "🇮🇹 Italia", True
    if domain.endswith(".fr"): return domain, "🇫🇷 Francia", True
    return domain, "🇪🇺 Europa (UE)", True

def detectar_condicion(url, titulo="", texto_html=""):
    texto_eval = f"{titulo}".lower()
    url_lower = url.lower()
    if "wallapop" in url_lower or "vinted" in url_lower: return "Segunda mano (Wallapop/Vinted)"
    palabras_reacondicionado = ["reacondicionado", "reacondicionada", "renewed", "refurbished", "segunda mano", "2ª mano", "d'occasion", "gebraucht", "usato", "outlet", "como nuevo", "b-ware"]
    if any(p in texto_eval for p in palabras_reacondicionado) or any(p in url_lower for p in ["reacondicionado", "renewed", "warehouse", "outlet"]): return "Reacondicionado / Segunda mano"
    return "Nuevo"

def normalizar_texto(texto):
    if not texto: return ""
    t = unicodedata.normalize('NFKD', str(texto)).encode('ASCII', 'ignore').decode('utf-8').lower()
    return t.replace(",", ".")

# ============================================================
# VALIDACION Y FILTRADO DE RESULTADOS
# ============================================================
def es_resultado_valido(producto, titulo, descripcion, precio, config, url=""):
    texto = f"{titulo} {descripcion} {url}".lower()
    es_aliexpress = "aliexpress." in url.lower()
    if config.get("solo_union_europea", True):
        if not es_aliexpress and not es_tienda_ue(url): return False
        if "£" in texto or "gbp" in texto or "$" in texto or "usd" in texto: return False
    
    es_marketplace_c2c = "wallapop" in url.lower() or "vinted" in url.lower()
    if es_marketplace_c2c:
        descartes_c2c = ["vendido", "vendida", "reservado", "reservada", "no disponible", "ya no está", "sold", "sold out", "reserved", "no longer available", "verkauft", "reserviert", "nicht verfügbar", "vendu", "vendue", "réservé", "non disponible", "venduto", "venduta", "riservato", "para piezas", "averiado", "no funciona", "roto", "defectuoso", "sin probar", "bloqueado", "cable", "carcasa", "caddy", "funda", "dock", "adaptador"]
        for termino in descartes_c2c:
            if termino in texto: return False
        if config.get("ignorar_vendidos", True):
            patron_antiguo = re.search(r'\b(?:hace\s+\d+\s+(?:mes(?:es)?|año(?:s)?|sem(?:ana)?s?)|\d+\s+(?:months?|weeks?|years?)\s+ago|il y a\s+\d+\s+(?:mois|semaines?|ans?)|vor\s+\d+\s+(?:monaten?|wochen?|jahren?))\b', texto, re.IGNORECASE)
            if patron_antiguo: return False
    else:
        exclusiones = producto.get("excluir_terminos") if producto.get("excluir_terminos") is not None else config.get("excluir_terminos", TERMINOS_EXCLUSION_DEFECTO)
        for termino in exclusiones:
            term_clean = termino.lower().strip()
            # Si el término es un accesorio común, evitar descartar productos principales que lo incluyan (ej. mandos con cable incluido)
            if term_clean in ("cable", "funda", "carcasa", "caddy", "dock", "adaptador"):
                patron_accesorio_solo = rf'\b(?:solo|pack de|para|for|de)\s+{re.escape(term_clean)}\b|^\s*{re.escape(term_clean)}\b'
                if re.search(patron_accesorio_solo, titulo.lower()):
                    return False
            else:
                if re.search(r'\b' + re.escape(term_clean) + r'\b', texto):
                    return False

    texto_raw = f"{titulo} {descripcion} {url}".replace(",", ".")
    texto_titulo_url = normalizar_texto(texto_raw)
    texto_norm = re.sub(r'[^a-z0-9]', '', texto_titulo_url)

    requeridos = producto.get("terminos_requeridos")
    permitir_otros = bool(producto.get("permitir_otros_formatos", False))
    capacidad = producto.get("capacidad")
    unidad = producto.get("unidad_medida")

    tokens_a_validar = [str(r) for r in requeridos] if requeridos else producto.get("busqueda", "").split()

    # Si permite otros formatos (ej. alimentacion por €/kg), ignorar el token del formato en la validacion estricta
    cap_tokens_ignorar = set()
    if permitir_otros and capacidad and unidad:
        cap_val = float(capacidad)
        cap_fmt = str(int(cap_val)) if cap_val.is_integer() else str(cap_val).replace(",", ".")
        u_low = str(unidad).lower().strip()
        for u_v in ({u_low, "g", "gr", "grs", "gramos"} if u_low in ("g", "gr") else {u_low}):
            cap_tokens_ignorar.update({f"{cap_fmt}{u_v}", f"{cap_fmt}", u_v})

    stopwords_cortas = {"de", "del", "en", "el", "la", "los", "las", "un", "una", "al", "da", "di", "in", "of", "for", "with", "to", "at", "zu", "im", "am", "und", "y", "e", "-", "/", "&", "+"}

    for token in tokens_a_validar:
        token_clean = normalizar_texto(token).strip()
        if not token_clean or token_clean in stopwords_cortas or token_clean in cap_tokens_ignorar:
            continue
        token_norm = re.sub(r'[^a-z0-9]', '', token_clean)
        modelo_base = token_clean.split("-")[0]
        modelo_base_norm = re.sub(r'[^a-z0-9]', '', modelo_base)

        coincide = (
            token_clean in texto_titulo_url or
            (token_norm and token_norm in texto_norm) or
            (modelo_base and modelo_base in texto_titulo_url) or
            (modelo_base_norm and modelo_base_norm in texto_norm)
        )
        if not coincide:
            return False

    capacidad = producto.get("capacidad")
    unidad = producto.get("unidad_medida")
    if capacidad and unidad and not permitir_otros:
        cap_val = float(capacidad)
        cap_fmt = str(int(cap_val)) if cap_val.is_integer() else str(cap_val).replace(",", ".")
        unidad_low = str(unidad).lower().strip()
        variantes_unidad = [unidad_low]
        if unidad_low == "tb":
            variantes_unidad.append("to")
        elif unidad_low == "gb":
            variantes_unidad.append("go")
        elif unidad_low in ("g", "gr"):
            variantes_unidad.extend(["g", "gr", "grs", "gramos"])
        elif unidad_low == "l":
            variantes_unidad.extend(["lt", "litro", "litros"])
        elif unidad_low == "ml":
            variantes_unidad.append("cc")

        variantes_cap = []
        for u_var in dict.fromkeys(variantes_unidad):
            variantes_cap.extend([f"{cap_fmt}{u_var}", f"{cap_fmt} {u_var}", f"{cap_fmt}-{u_var}"])

        busqueda_modelo = str(producto.get("busqueda", "")).lower()
        modelo_en_texto = bool(busqueda_modelo and len(busqueda_modelo) >= 5 and busqueda_modelo in texto)
        coincide_cap = any(v in texto for v in variantes_cap) or modelo_en_texto
        if not coincide_cap: return False

    precio_min = producto.get("precio_minimo_unidad")
    if precio_min is None:
        max_u = producto.get("precio_maximo_unidad")
        if max_u: precio_min = float(max_u) * 0.25
    if precio_min is not None and precio < float(precio_min): return False
    return True

# ============================================================
# EXTRACCION DE PROMOCIONES (2ª UNIDAD, CHEQUE REGALO, 3x2)
# ============================================================
def extraer_promocion(texto, url=""):
    """Detecta promociones tipo '2ª unidad al X% en cheque regalo', '2ª unidad al X%', 'X% en cheque ahorro', '3x2', '2x1'."""
    if not texto:
        return None
    texto_unescaped = html.unescape(texto)
    # Limpiar scripts y estilos para analizar solo texto visible / metadatos
    texto_sin_scripts = re.sub(r'<script\b[^<]*(?:(?!</script>)<[^<]*)*</script>', ' ', texto_unescaped, flags=re.IGNORECASE)
    texto_sin_scripts = re.sub(r'<style\b[^<]*(?:(?!</style>)<[^<]*)*</style>', ' ', texto_sin_scripts, flags=re.IGNORECASE)
    texto_visible = re.sub(r'<[^>]+>', ' ', texto_sin_scripts)
    texto_visible = re.sub(r'\s+', ' ', texto_visible).strip()

    # 1. Mitad / X% de la 2ª unidad como cheque regalo / cheque ahorro / vale / bono / cashback
    patrones_2a_cheque = [
        r'(?:2[ªa.]?|segunda)\s+unidad\s+(?:al\s+)?(\d{1,2})\s*%\s*(?:en\s+|como\s+)?(?:cheque\s*(?:regalo|ahorro)|vale|bono|tarjeta\s*regalo|cashback|reembolso|acumulable)',
        r'(?:cheque\s*(?:regalo|ahorro)|vale|bono|cashback)\s*(?:de(?:l)?\s+)?(\d{1,2})\s*%\s*(?:en\s+)?(?:la\s+)?(?:2[ªa.]?|segunda)\s+unidad',
        r'(\d{1,2})\s*%\s*(?:en\s+|como\s+)?(?:cheque\s*(?:regalo|ahorro)|vale|bono|cashback)\s*(?:en\s+)?(?:la\s+)?(?:2[ªa.]?|segunda)\s+unidad',
    ]
    for p in patrones_2a_cheque:
        m = re.search(p, texto_visible, re.IGNORECASE)
        if m:
            pct = int(m.group(1))
            if 10 <= pct <= 100:
                return {
                    "tipo": "segunda_unidad_cheque",
                    "descuento_pct": pct,
                    "es_cheque_regalo": True,
                    "descripcion": f"2ª unidad {pct}% en cheque regalo",
                }

    if re.search(r'(?:mitad\s+de\s+la\s+(?:2[ªa.]?|segunda)\s+unidad|2[ªa.]?\s+unidad\s+a\s+la\s+mitad).{0,40}(?:cheque|vale|bono|regalo|ahorro)', texto_visible, re.IGNORECASE):
        return {
            "tipo": "segunda_unidad_cheque",
            "descuento_pct": 50,
            "es_cheque_regalo": True,
            "descripcion": "2ª unidad 50% en cheque regalo",
        }

    # 2. 2ª unidad al X% directo (sin cheque regalo)
    patrones_2a_directo = [
        r'(?:2[ªa.]?|segunda)\s+unidad\s+(?:al\s+|con\s+(?:un\s+)?|-?\s*)(\d{1,2})\s*%',
        r'(\d{1,2})\s*%\s*(?:de\s+)?(?:descuento|dto\.?)\s+en\s+(?:la\s+)?(?:2[ªa.]?|segunda)\s+unidad',
    ]
    for p in patrones_2a_directo:
        m = re.search(p, texto_visible, re.IGNORECASE)
        if m:
            pct = int(m.group(1))
            if 10 <= pct <= 100:
                return {
                    "tipo": "segunda_unidad_directo",
                    "descuento_pct": pct,
                    "es_cheque_regalo": False,
                    "descripcion": f"2ª unidad al {pct}%",
                }

    # 3. X% en cheque regalo / ChequeAhorro directo por unidad
    m_cheque_pct = re.search(
        r'(?:acumula\s+)?(\d{1,2})\s*%\s*(?:en\s+|de\s+)?(?:tu\s+)?(?:cheque\s*(?:regalo|ahorro)|vale\s+descuento|cashback)\b',
        texto_visible,
        re.IGNORECASE,
    )
    if m_cheque_pct:
        pct = int(m_cheque_pct.group(1))
        if 5 <= pct <= 90:
            return {
                "tipo": "cheque_porcentaje",
                "descuento_pct": pct,
                "es_cheque_regalo": True,
                "descripcion": f"{pct}% en cheque regalo",
            }

    # 4. Multipack 3x2 / 2x1
    if re.search(r'\b3\s*x\s*2\b', texto_visible, re.IGNORECASE):
        return {
            "tipo": "multipack_nxm",
            "lleva": 3,
            "paga": 2,
            "es_cheque_regalo": False,
            "descripcion": "Oferta 3x2 (lleva 3, paga 2)",
        }
    if re.search(r'\b2\s*x\s*1\b', texto_visible, re.IGNORECASE):
        return {
            "tipo": "multipack_nxm",
            "lleva": 2,
            "paga": 1,
            "es_cheque_regalo": False,
            "descripcion": "Oferta 2x1 (lleva 2, paga 1)",
        }

    return None

# ============================================================
# CALCULO DE COSTES Y EVALUACION DE CRITERIOS
# ============================================================
def calcular_costes(producto, precio, envio, config, es_internacional=False, url="", promo_info=None):
    cantidad = int(producto.get("cantidad", 1))
    incluir_envio = config.get("incluir_envio", True)
    envio_por_defecto = config.get("envio_por_defecto", 4.50)
    envio_europa_estimado = config.get("envio_europa_estimado", 6.50)
    envio_c2c_estimado = config.get("envio_wallapop_vinted_estimado", 4.50)
    es_c2c = "wallapop" in url.lower() or "vinted" in url.lower()
    envio_conocido = envio is not None
    coste_envio = 0.0
    origen_envio = "Confirmado"
    if incluir_envio:
        if envio_conocido:
            coste_envio = float(envio)
            origen_envio = "GRATIS (0.00 €)" if coste_envio == 0.0 else f"{coste_envio:.2f} € (Confirmado en tienda)"
        elif es_c2c:
            coste_envio = float(envio_c2c_estimado)
            origen_envio = f"{coste_envio:.2f} € (Envío + Protección estimado)"
        elif es_internacional:
            coste_envio = float(envio_europa_estimado)
            origen_envio = f"{coste_envio:.2f} € (Estimado envío internacional a España)"
        elif envio_por_defecto is not None:
            coste_envio = float(envio_por_defecto)
            origen_envio = f"{coste_envio:.2f} € (Estimado nacional)"
        else:
            coste_envio = 0.0
            origen_envio = "Desconocido"

    if es_c2c:
        total_pedido = precio + coste_envio
        total_unidad = total_pedido
        return {
            "precio_base": precio, "envio": envio, "envio_conocido": envio_conocido,
            "es_internacional": es_internacional, "es_c2c": True,
            "coste_envio_aplicado": coste_envio, "origen_envio": origen_envio,
            "cantidad": 1, "total_unidad": total_unidad, "total_pedido": total_pedido,
            "total_a_pagar_hoy": total_pedido, "cheque_regalo": 0.0, "promo_info": None,
        }

    cantidad_efectiva = cantidad
    subtotal = precio * cantidad_efectiva
    descuento_directo = 0.0
    cheque_regalo = 0.0
    promo_aplicada = None

    if promo_info and isinstance(promo_info, dict):
        tipo_p = promo_info.get("tipo")
        if tipo_p in ("segunda_unidad_cheque", "segunda_unidad_directo"):
            cantidad_efectiva = max(cantidad, 2)
            subtotal = precio * cantidad_efectiva
            pares = cantidad_efectiva // 2
            pct = float(promo_info.get("descuento_pct", 0))
            ahorro = pares * precio * (pct / 100.0)
            if promo_info.get("es_cheque_regalo"):
                cheque_regalo = ahorro
            else:
                descuento_directo = ahorro
            promo_aplicada = promo_info
        elif tipo_p == "cheque_porcentaje":
            pct = float(promo_info.get("descuento_pct", 0))
            cheque_regalo = subtotal * (pct / 100.0)
            promo_aplicada = promo_info
        elif tipo_p == "multipack_nxm":
            lleva = int(promo_info.get("lleva", 1))
            paga = int(promo_info.get("paga", lleva))
            if lleva > 1 and paga < lleva:
                cantidad_efectiva = max(cantidad, lleva)
                subtotal = precio * cantidad_efectiva
                packs = cantidad_efectiva // lleva
                resto = cantidad_efectiva % lleva
                unidades_pagadas = (packs * paga) + resto
                descuento_directo = (cantidad_efectiva - unidades_pagadas) * precio
                promo_aplicada = promo_info

    total_a_pagar_hoy = (subtotal - descuento_directo) + coste_envio
    aplicar_cheque = config.get("aplicar_cheque_regalo_en_objetivo", True)
    total_pedido = total_a_pagar_hoy - cheque_regalo if (aplicar_cheque and cheque_regalo > 0) else total_a_pagar_hoy
    total_unidad = total_pedido / cantidad_efectiva

    return {
        "precio_base": precio, "envio": envio, "envio_conocido": envio_conocido,
        "es_internacional": es_internacional, "es_c2c": False,
        "coste_envio_aplicado": coste_envio, "origen_envio": origen_envio,
        "cantidad": cantidad_efectiva, "total_unidad": total_unidad, "total_pedido": total_pedido,
        "total_a_pagar_hoy": total_a_pagar_hoy, "cheque_regalo": cheque_regalo,
        "descuento_directo": descuento_directo, "promo_info": promo_aplicada,
    }

def calcular_precio_medida(producto, total_unidad):
    limite = producto.get("precio_maximo_por_unidad_medida")
    if limite is None: return None
    medida = producto.get("unidad_medida")
    if not medida: return None
    capacidad = producto.get("capacidad") or producto.get("capacidad_por_unidad")
    if capacidad is None: capacidad = extraer_capacidad(f"{producto.get('busqueda', '')} {producto.get('nombre', '')}", medida)
    if not capacidad or capacidad <= 0: return None
    return total_unidad / float(capacidad)

def evaluar_oferta(producto, costes, precio_medida, config, formato_detectado=None):
    incluir_envio = config.get("incluir_envio", True)
    exigir_confirmado = config.get("exigir_envio_confirmado", False)
    if incluir_envio and exigir_confirmado and not costes["envio_conocido"]:
        return {"cumple": False, "motivo_descarte": "Gastos de envío no confirmados en el texto", "precio_medida": precio_medida, "formato_detectado": formato_detectado, "precio_equivalente_ref": None, **costes}

    permitir_otros = bool(producto.get("permitir_otros_formatos", False))
    capacidad_ref = producto.get("capacidad")
    precio_equivalente_ref = None
    if permitir_otros and capacidad_ref and formato_detectado and formato_detectado.get("cantidad_medida", 0) > 0:
        precio_equivalente_ref = (costes["total_unidad"] / float(formato_detectado["cantidad_medida"])) * float(capacidad_ref)
        if precio_medida is None:
            precio_medida = costes["total_unidad"] / float(formato_detectado["cantidad_medida"])

    criterios_definidos = 0
    criterios_cumplidos = 0
    max_unidad = producto.get("precio_maximo_unidad")
    if max_unidad is not None:
        criterios_definidos += 1
        valor_comparar = precio_equivalente_ref if precio_equivalente_ref is not None else costes["total_unidad"]
        if valor_comparar <= float(max_unidad):
            criterios_cumplidos += 1
    max_pedido = producto.get("precio_maximo_pedido")
    if max_pedido is not None:
        criterios_definidos += 1
        if costes["total_pedido"] <= float(max_pedido): criterios_cumplidos += 1
    max_medida = producto.get("precio_maximo_por_unidad_medida")
    if max_medida is not None:
        criterios_definidos += 1
        if precio_medida is not None and precio_medida <= float(max_medida): criterios_cumplidos += 1
    cumple = (criterios_definidos > 0) and (criterios_cumplidos == criterios_definidos)
    return {"cumple": cumple, "motivo_descarte": None if cumple else "No cumple los límites de precio definidos", "precio_medida": precio_medida, "formato_detectado": formato_detectado, "precio_equivalente_ref": precio_equivalente_ref, **costes}

def es_evento(producto):
    return str(producto.get("tipo") or "producto").strip().lower() == "evento"

def evaluar_evento(producto, oferta):
    ev = oferta.get("evento_info") or {}
    precio_conocido = bool(ev.get("precio_conocido", False))
    precio = float(oferta.get("precio") or 0.0)
    max_unidad = producto.get("precio_maximo_unidad")
    cumple = True
    motivo = None
    if max_unidad is not None and precio_conocido and precio > float(max_unidad):
        cumple = False
        motivo = f"Precio de entrada ({precio:.2f} €) superior al máximo ({float(max_unidad):.2f} €)"
    return {
        "cumple": cumple,
        "motivo_descarte": motivo,
        "precio_medida": None,
        "formato_detectado": None,
        "precio_equivalente_ref": None,
        "envio": 0.0,
        "origen_envio": "No aplica (evento)",
        "envio_conocido": True,
        "es_internacional": False,
        "cantidad": 1,
        "total_unidad": precio,
        "total_pedido": precio,
        "promo_info": None,
        "cheque_regalo": 0.0,
        "total_a_pagar_hoy": precio,
    }

# ============================================================
# HISTORICO CSV Y TELEGRAM
# ============================================================
def guardar_historico(producto, oferta, evaluacion):
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    existe = HISTORY_FILE.exists()
    with open(HISTORY_FILE, "a", newline="", encoding="utf-8") as f:
        escritor = csv.DictWriter(f, fieldnames=COLUMNAS_CSV)
        if not existe or HISTORY_FILE.stat().st_size == 0: escritor.writeheader()
        escritor.writerow({
            "fecha": datetime.now(timezone.utc).isoformat(), "producto_id": producto["id"], "producto": producto["nombre"],
            "tienda": oferta["tienda_nombre"], "pais": oferta["pais"], "precio_producto": f"{oferta['precio']:.2f}",
            "envio": evaluacion["origen_envio"], "envio_confirmado": "SI" if evaluacion["envio_conocido"] else "NO",
            "total_unidad_con_envio": f"{evaluacion['total_unidad']:.2f}", "cantidad": evaluacion["cantidad"],
            "total_pedido_con_envio": f"{evaluacion['total_pedido']:.2f}",
            "precio_unidad_medida": f"{evaluacion['precio_medida']:.2f}" if evaluacion["precio_medida"] is not None else "",
            "cumple_objetivo": "SI" if evaluacion["cumple"] else "NO", "url": oferta["url"],
        })

def obtener_credenciales_telegram(config=None):
    token = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or os.getenv("bot_token")
    chat_id = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or os.getenv("chat_id")
    if not token or not chat_id:
        if config is None:
            try: config = cargar_configuracion()
            except Exception: config = {}
        if config and isinstance(config, dict):
            if not token: token = config.get("telegram_bot_token") or config.get("bot_token")
            if not chat_id: chat_id = config.get("telegram_chat_id") or config.get("chat_id")
    return (str(token).strip() if token else None), (str(chat_id).strip() if chat_id else None)

def enviar_telegram(mensaje, config=None):
    token, chat_id = obtener_credenciales_telegram(config)
    if not token or not chat_id:
        print(f"  ⚠️ No se puede enviar alerta. Faltan credenciales de Telegram.")
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": mensaje, "link_preview_options": {"is_disabled": False}}
    try:
        respuesta = requests.post(url, json=payload, timeout=20)
        respuesta.raise_for_status()
        return respuesta.json().get("ok", False)
    except requests.RequestException as error:
        print(f"  ❌ Error enviando mensaje a Telegram: {error}")
        return False

def crear_mensaje(producto, oferta, evaluacion, bajada=False):
    ev = oferta.get("evento_info")
    if ev:
        precio_txt = f"{oferta['precio']:.2f} €" if ev.get("precio_conocido") else "Por confirmar / consultar enlace"
        fecha_txt = ev.get("fecha_texto") or "Próximamente / fecha en enlace"
        return (
            f"🎭 NUEVO EVENTO / CONCIERTO DETECTADO\n\n"
            f"🎤 Evento: {producto['nombre']}\n"
            f"📍 Provincia / Zona: {ev.get('provincia') or 'Sin especificar'}\n"
            f"📅 Fecha detectada: {fecha_txt}\n"
            f"🎟️ Entrada: {precio_txt}\n"
            f"🌐 Fuente: {oferta.get('tienda_nombre', oferta['tienda'])}\n"
            f"📝 Título: {oferta.get('titulo', '')[:120]}\n\n"
            f"🔗 ENLACE AL EVENTO:\n{oferta['url']}"
        )

    moneda = "€"
    titulo = "📉 BAJADA DE PRECIO" if bajada else "🛒 NUEVA OFERTA"
    tienda = oferta.get("tienda_nombre", oferta["tienda"])
    pais = oferta.get("pais", "🇪🇺 Europa")
    condicion = oferta.get("condicion", "Nuevo")
    estado_str = f"♻️ {condicion}" if any(x in condicion.lower() for x in ["reacondicionado", "segunda mano", "renewed"]) else "🆕 Nuevo"
    amz = oferta.get("amazon_info") or {}
    ali = oferta.get("aliexpress_info") or {}

    mensaje = f"{titulo}\n\n📦 {producto['nombre']}\n🏪 Tienda: {tienda} ({pais})\n🏷️ Estado: {estado_str}\n"
    if amz.get("tipo_vendedor"):
        mensaje += f"🏢 Vendedor: {amz['tipo_vendedor']}\n"
    if ali.get("metodo_label"):
        mensaje += f"🔍 Método: {ali['metodo_label']}\n"
    if ali.get("variante"):
        mensaje += f"🎯 Variante seleccionada: {ali['variante']}\n"

    mensaje += f"\n💶 Precio producto: {oferta['precio']:.2f} {moneda}"
    if amz.get("pvp_tachado") and amz.get("descuento_pct"):
        mensaje += f" (PVP: {amz['pvp_tachado']:.2f} {moneda} · -{amz['descuento_pct']}%)"
    mensaje += "\n"

    if amz.get("cupon"):
        mensaje += f"🎟️ Cupón disponible en ficha: {amz['cupon']}\n"

    mensaje += f"🚚 Gastos de envío a España: {evaluacion['origen_envio']}\n"
    promo = evaluacion.get("promo_info")
    if promo:
        mensaje += f"🎁 Promoción detectada: {promo['descripcion']}\n"
        if evaluacion.get("cheque_regalo", 0) > 0:
            mensaje += f"💳 Total a pagar en caja (con envío): {evaluacion['total_a_pagar_hoy']:.2f} {moneda}\n"
            mensaje += f"🎟️ Cheque regalo a recibir: -{evaluacion['cheque_regalo']:.2f} {moneda} (para futuras compras)\n"
    mensaje += f"💰 Total unidad (con envío): {evaluacion['total_unidad']:.2f} {moneda}\n🔢 Cantidad pedido: {evaluacion['cantidad']}\n🧾 Total pedido efectivo (con envío): {evaluacion['total_pedido']:.2f} {moneda}\n"
    fmt = evaluacion.get("formato_detectado")
    if fmt:
        mensaje += f"📐 Formato detectado: {fmt['descripcion_formato']}\n"
    if evaluacion.get("precio_equivalente_ref") is not None and producto.get("capacidad"):
        cap_r = float(producto["capacidad"])
        cap_txt = str(int(cap_r)) if cap_r.is_integer() else f"{cap_r:g}"
        mensaje += f"⚖️ Equivalente a {cap_txt}{producto.get('unidad_medida', '')}: {evaluacion['precio_equivalente_ref']:.2f} {moneda}\n"
    if evaluacion["precio_medida"] is not None:
        u_med = str(producto.get('unidad_medida', '')).lower()
        if u_med in ("g", "gr") and evaluacion["precio_medida"] < 1.0:
            mensaje += f"📊 Coste por kg: {evaluacion['precio_medida'] * 1000:.2f} {moneda}/kg\n"
        else:
            mensaje += f"📊 Coste por {producto.get('unidad_medida', '')}: {evaluacion['precio_medida']:.2f} {moneda}/{producto.get('unidad_medida', '')}\n"
    if evaluacion["es_internacional"]: mensaje += "\nℹ️ Tienda europea con envío a España. Verifica el importe final en el carrito.\n"
    elif not evaluacion["envio_conocido"]: mensaje += "\n⚠️ Gastos de envío estimados. Verifica antes de comprar.\n"
    mensaje += f"\n🔗 ENLACE A LA OFERTA:\n{oferta['url']}"
    if amz.get("keepa_url"):
        mensaje += f"\n\n📊 Histórico de precios Keepa:\n{amz['keepa_url']}"
    return mensaje

def clave_oferta(producto, oferta):
    return hashlib.sha256(f"{producto['id']}|{oferta['url']}".encode("utf-8")).hexdigest()

def procesar_oferta(producto, oferta, config, estado):
    if es_evento(producto) and oferta.get("evento_info") is not None:
        evaluacion = evaluar_evento(producto, oferta)
    else:
        costes = calcular_costes(producto, oferta["precio"], oferta["envio"], config, es_internacional=oferta["es_internacional"], url=oferta["url"], promo_info=oferta.get("promo_info"))
        precio_medida = calcular_precio_medida(producto, costes["total_unidad"])
        evaluacion = evaluar_oferta(producto, costes, precio_medida, config, formato_detectado=oferta.get("formato_detectado"))
    guardar_historico(producto, oferta, evaluacion)
    clave = clave_oferta(producto, oferta)
    ofertas_guardadas = estado.setdefault("ofertas", {})
    anterior = ofertas_guardadas.get(clave)
    precio_actual = evaluacion["total_unidad"]

    alerta_previa_activa = (anterior is not None and anterior.get("ultima_alerta") is not None)
    precio_anterior = float(anterior["precio"]) if (anterior is not None and anterior.get("precio") is not None) else None

    avisar = False
    es_bajada = False
    ha_subido = False

    if evaluacion["cumple"]:
        if not alerta_previa_activa:
            # Oferta nueva o previamente invalidada porque el precio había subido / no cumplía
            avisar = True
        else:
            # Ya fue notificada previamente y sigue en precio objetivo
            ha_bajado = precio_anterior is not None and precio_actual < precio_anterior
            ha_subido = precio_anterior is not None and precio_actual > precio_anterior

            if ha_bajado and config.get("notificar_bajadas", True):
                avisar = True
                es_bajada = True
            elif ha_subido:
                # El precio subió pero aún sigue dentro del precio deseado:
                # Actualizamos el precio registrado para detectar futuras bajadas a partir de este nuevo nivel
                ofertas_guardadas[clave]["precio"] = precio_actual
                print(f"  ℹ️ [{oferta['pais']}] {oferta['tienda_nombre']}: El precio subió de {precio_anterior:.2f} € a {precio_actual:.2f} € (sigue cumpliendo). Precio actualizado en estado.")
            elif not config.get("solo_nuevas_ofertas", True) and not ha_bajado:
                avisar = True

        if avisar:
            tipo = "Bajada de precio" if es_bajada else "Oferta en precio deseado"
            print(f"  🔔 ¡{tipo}! Enviando a Telegram: {evaluacion['total_unidad']:.2f} €/unidad ({oferta['tienda_nombre']})...")
            if enviar_telegram(crear_mensaje(producto, oferta, evaluacion, es_bajada), config=config):
                print("  ✅ Notificación de Telegram enviada con éxito.")
                ofertas_guardadas[clave] = {
                    "producto_id": producto.get("id", ""),
                    "producto": producto.get("nombre", ""),
                    "tienda": oferta.get("tienda_nombre", ""),
                    "url": oferta.get("url", ""),
                    "precio": precio_actual,
                    "ultima_alerta": datetime.now(timezone.utc).isoformat()
                }
            else:
                print("  ❌ No se pudo enviar la notificación a Telegram.")
        else:
            if not ha_subido:
                print(f"  ℹ️ [{oferta['pais']}] {oferta['tienda_nombre']} ({precio_actual:.2f} €): Ya notificada previamente sin variación a la baja.")
    else:
        # NO CUMPLE EL OBJETIVO DE PRECIO
        # Si la oferta estaba en el histórico/estado con alerta previa, queda INVALIDADA
        # ya que los precios cambian y ya no está al precio deseado.
        # Al invalidarla, cuando vuelva a estar a un precio deseado podrá notificarse nuevamente.
        if clave in ofertas_guardadas:
            ofertas_guardadas.pop(clave, None)
            if alerta_previa_activa:
                print(f"  🔄 [{oferta['pais']}] {oferta['tienda_nombre']}: El precio ({precio_actual:.2f} €) ya no cumple objetivo. Histórico/alerta previa invalidada.")

        if evaluacion.get("motivo_descarte"):
            print(f"  ℹ️ [{oferta['pais']}] {oferta['tienda_nombre']} ({oferta['precio']:.2f} €): {evaluacion['motivo_descarte']}")

# ============================================================
# GENERACION DE CONSULTAS Y BUSQUEDA
# ============================================================
def es_producto_alimentacion(producto):
    cat = str(producto.get("categoria", "")).strip().lower()
    if cat == "alimentacion":
        return True
    if cat in ("tecnologia", "electronica"):
        return False
    unidad = str(producto.get("unidad_medida") or "").strip().lower()
    return unidad in UNIDADES_ALIMENTACION

def generar_consultas(producto, config):
    if es_evento(producto):
        return generar_consultas_evento(producto)
    busqueda = producto.get("busqueda", "").strip()
    buscar_europa = config.get("solo_union_europea", True)
    consultas = []

    # Limpiar guiones o símbolos sueltos de la búsqueda para la consulta al buscador
    termino = re.sub(r'\s+-\s+', ' ', busqueda).strip()
    termino = re.sub(r'\s+', ' ', termino)
    termino_c2c = termino

    sitios_custom = producto.get("sitios_busqueda")
    if isinstance(sitios_custom, list) and sitios_custom:
        for i in range(0, len(sitios_custom), 4):
            bloque = " OR ".join(f"site:{s.strip()}" for s in sitios_custom[i:i+4] if str(s).strip())
            if bloque:
                consultas.append((f'{termino} {bloque}', "es-es"))
        consultas.append((f'{termino} precio OR oferta', "es-es"))
        vistos = set()
        return [(c, reg) for c, reg in consultas if c not in vistos and not vistos.add(c)]

    es_alim = es_producto_alimentacion(producto) and config.get("incluir_alimentacion", True)

    if es_alim:
        termino_busqueda = termino
        if producto.get("permitir_otros_formatos") and producto.get("capacidad") and producto.get("unidad_medida"):
            cap_v = float(producto["capacidad"])
            cap_s = str(int(cap_v)) if cap_v.is_integer() else str(cap_v)
            u_s = re.escape(str(producto["unidad_medida"]).strip())
            termino_busqueda = re.sub(rf'\b{re.escape(cap_s)}\s*(?:{u_s}|gr|grs|gramos?)\b', '', termino, flags=re.IGNORECASE)
            termino_busqueda = re.sub(r'\s+', ' ', termino_busqueda).strip() or termino

        termino_espaciado = re.sub(r'(\d+)\s*(g|gr|kg|ml|cl|l)\b', r'\1 \2', termino_busqueda, flags=re.IGNORECASE)
        consultas.append((f'{termino_busqueda} precio OR oferta', "es-es"))
        if termino_espaciado.lower() != termino_busqueda.lower():
            consultas.append((f'{termino_espaciado} comprar OR oferta', "es-es"))
        consultas.append((f'{termino_busqueda} site:amazon.es', "es-es"))
        tiendas_alim = config.get("tiendas_alimentacion") or TIENDAS_ALIMENTACION_DEFECTO
        for i in range(0, len(tiendas_alim), 4):
            bloque = " OR ".join(f"site:{t.strip()}" for t in tiendas_alim[i:i+4] if str(t).strip())
            if bloque:
                consultas.append((f'{termino_espaciado} {bloque}', "es-es"))
    else:
        # Consultas más simples y efectivas para DuckDuckGo
        if buscar_europa:
            consultas.append((f'{termino} site:amazon.de OR site:amazon.it OR site:amazon.es', "es-es"))
            consultas.append((f'{termino} site:idealo.de OR site:idealo.es OR site:geizhals.de OR site:guenstiger.de', "es-es"))
            consultas.append((f'{termino} site:pccomponentes.com OR site:mediamarkt.es OR site:mediamarkt.de', "es-es"))
        
        if config.get("incluir_wallapop_vinted", True):
            consultas.append((f'{termino_c2c} site:wallapop.com OR site:vinted.es -vendido -reservado', "es-es"))
        
        # Consulta general de respaldo
        consultas.append((f'{termino} precio OR price OR preis', "es-es"))

    vistos = set()
    return [(c, reg) for c, reg in consultas if c not in vistos and not vistos.add(c)]

def _parsear_timestamp(valor):
    if not valor:
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    s = str(valor).strip()
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0

class DDGCoordinator:
    """Serializa las consultas a DuckDuckGo con sesión única, pausas largas y cooldown persistente."""
    def __init__(self, delay_min=8.0, delay_max=15.0, proxy=None, backend="auto",
                 cooldown_horas=6.0, max_consultas=15, cooldown_hasta=0.0, timeout=20):
        self.lock = asyncio.Lock()
        self.delay_min = max(1.0, float(delay_min))
        self.delay_max = max(self.delay_min, float(delay_max))
        self.proxy = proxy
        self.backend = (backend or "auto").strip()
        self.cooldown_horas = max(0.5, float(cooldown_horas))
        self.max_consultas = max(0, int(max_consultas))
        self.cooldown_hasta = _parsear_timestamp(cooldown_hasta)
        self.timeout = max(5, int(timeout or 20))
        self.last_query_ts = 0.0
        self.queries_ejecutadas = 0
        self.errores_consecutivos = 0
        self.bloqueado = time.time() < self.cooldown_hasta
        self.limite_alcanzado = False
        self._buscador = None

    def _get_buscador(self):
        if self._buscador is None:
            ddgs_kwargs = {"timeout": self.timeout}
            if self.proxy:
                ddgs_kwargs["proxy"] = self.proxy
            try:
                buscador = DDGS(**ddgs_kwargs)
            except TypeError:
                ddgs_kwargs.pop("timeout", None)
                buscador = DDGS(**ddgs_kwargs)
            if hasattr(buscador, "__enter__"):
                buscador.__enter__()
            self._buscador = buscador
        return self._buscador

    def close(self):
        if self._buscador is not None:
            try:
                if hasattr(self._buscador, "__exit__"):
                    self._buscador.__exit__(None, None, None)
            except Exception:
                pass
            self._buscador = None

def _es_error_ratelimit_ddg(error):
    nombre_exc = type(error).__name__.lower()
    if "ratelimit" in nombre_exc:
        return True
    msg = str(error).lower()
    return any(tok in msg for tok in (
        "429", "202", "403", "ratelimit", "rate limit", "blocked",
        "captcha", "challenge", "too many requests", "forbidden"
    ))

def buscar_en_ddgs(buscador, consulta, region, backend="auto"):
    backends_a_probar = [backend]
    if str(backend).strip().lower() == "auto":
        backends_a_probar = ["duckduckgo", "auto"]
    ultimo_error = None
    for b in backends_a_probar:
        try:
            try:
                res = buscador.text(consulta, region=region, backend=b, max_results=10)
            except TypeError:
                res = buscador.text(consulta, region=region, max_results=10)
            if res:
                return list(res), False, False
            return [], False, False
        except Exception as e:
            msg_low = str(e).lower()
            if "no results" in msg_low or "no_results" in msg_low:
                return [], False, False
            ultimo_error = e
            if _es_error_ratelimit_ddg(e):
                break
    print(f"   ⚠️ Error en DDG ({type(ultimo_error).__name__}): {ultimo_error}")
    return [], _es_error_ratelimit_ddg(ultimo_error), True

def canonicalizar_url(url):
    if not url: return url
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower().removeprefix("www.")
        if "amazon." in domain:
            m_asin = re.search(r'/(?:dp|gp/product)/([A-Z0-9]{10})', parsed.path)
            if m_asin: return f"https://www.{domain}/dp/{m_asin.group(1)}"
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    except Exception:
        return url

def clave_deduplicacion_url(url):
    if not url: return url
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower().removeprefix("www.")
        if "amazon." in domain:
            m_asin = re.search(r'/(?:dp|gp/product)/([A-Z0-9]{10})', parsed.path)
            if m_asin: return f"amazon:{domain}:{m_asin.group(1)}"
        if "wallapop.com" in domain:
            m_w = re.search(r'/item/(?:.*-)?(\d+)', parsed.path)
            if m_w: return f"wallapop:{m_w.group(1)}"
        if "vinted." in domain:
            m_v = re.search(r'/items/(\d+)', parsed.path)
            if m_v: return f"vinted:{m_v.group(1)}"
        if "ebay." in domain:
            m_e = re.search(r'/itm/(?:.*-)?(\d+)', parsed.path)
            if m_e: return f"ebay:{m_e.group(1)}"
        return canonicalizar_url(url)
    except Exception:
        return url

def es_url_evento_valida(url, domain=None):
    if not url:
        return False
    try:
        parsed = urlparse(url)
        path = parsed.path.lower()
        domain = (domain or parsed.netloc).lower().removeprefix("www.")
        dominios_bloqueados = (
            "wikipedia.org", "youtube.com", "reddit.com", "twitter.com", "x.com",
            "facebook.com", "instagram.com", "tiktok.com", "linkedin.com",
            "pinterest.", "spotify.com", "music.apple.com"
        )
        if any(b in domain for b in dominios_bloqueados):
            return False
        patrones_no_evento = (
            "/cart", "/carrito", "/checkout", "/account", "/cuenta", "/login", "/signin",
            "/privacy", "/privacidad", "/cookies", "/terms", "/aviso-legal"
        )
        if any(p in path for p in patrones_no_evento):
            return False
        return True
    except Exception:
        return False

_MESES_ES = {
    "enero": 1, "ene": 1,
    "febrero": 2, "feb": 2,
    "marzo": 3, "mar": 3,
    "abril": 4, "abr": 4,
    "mayo": 5, "may": 5,
    "junio": 6, "jun": 6,
    "julio": 7, "jul": 7,
    "agosto": 8, "ago": 8,
    "septiembre": 9, "setiembre": 9, "sep": 9, "sept": 9,
    "octubre": 10, "oct": 10,
    "noviembre": 11, "nov": 11,
    "diciembre": 12, "dic": 12,
}

def _extraer_contenido_evento(html_raw, limite=6000):
    if not html_raw:
        return ""
    limpio = re.sub(r'<(script|style|noscript|nav|header|footer|aside)\b[^>]*>.*?</\1>', ' ', html_raw, flags=re.IGNORECASE | re.DOTALL)
    limpio = re.sub(r'<[^>]+>', ' ', limpio)
    limpio = html.unescape(re.sub(r'\s+', ' ', limpio)).strip()
    return limpio[:limite]

def _extraer_fechas_jsonld_evento(html_raw):
    if not html_raw:
        return [], []
    hoy = datetime.now().date()
    futuras = []
    pasadas = []

    def _rec(obj):
        if isinstance(obj, list):
            for it in obj:
                _rec(it)
            return
        if not isinstance(obj, dict):
            return
        tipo = str(obj.get("@type") or "").lower()
        if "event" in tipo:
            for k in ("startDate", "endDate"):
                val = str(obj.get(k) or "").strip()
                m = re.match(r'^(\d{4})-(\d{2})-(\d{2})', val)
                if m:
                    try:
                        f = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
                        if f >= hoy:
                            futuras.append((f, f"{f.day:02d}/{f.month:02d}/{f.year}"))
                        else:
                            pasadas.append(f)
                    except ValueError:
                        pass
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _rec(v)

    for m in re.finditer(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html_raw, re.IGNORECASE | re.DOTALL):
        try:
            data = json.loads(m.group(1).strip())
            _rec(data)
        except Exception:
            pass
    return futuras, pasadas

def extraer_fecha_evento_futura(texto, solo_futuros=True, html_raw=""):
    hoy = datetime.now().date()
    low = normalizar_texto(texto or "")
    frases_descarte = (
        "evento finalizado", "evento pasado", "ya celebrado", "concierto finalizado",
        "plazo cerrado", "evento caducado", "no hay eventos", "no hay entradas",
        "no hay fechas", "sin proximas fechas", "actualmente no hay",
        "no se han encontrado eventos", "no tiene proximos conciertos", "no hay proximos eventos"
    )
    if solo_futuros and any(p in low for p in frases_descarte):
        return (False, None)

    ld_fut, ld_pas = _extraer_fechas_jsonld_evento(html_raw)
    if ld_fut:
        ld_fut.sort(key=lambda x: x[0])
        return (True, ld_fut[0][1])
    if solo_futuros and ld_pas and not ld_fut:
        return (False, None)

    if not low:
        return (not solo_futuros, None)

    fechas_futuras = []
    fechas_pasadas = []

    meses_pat = "|".join(_MESES_ES.keys())
    # 1. Formato "14 de marzo de 2027" o "19 ENE 2026"
    for m in re.finditer(rf'\b(\d{{1,2}})\s+(?:de\s+)?({meses_pat})\.?\s+(?:de\s+)?(20\d{{2}})\b', low):
        dia, mes_s, anio = int(m.group(1)), m.group(2), int(m.group(3))
        mes = _MESES_ES.get(mes_s)
        if mes:
            try:
                f = datetime(anio, mes, dia).date()
                if f >= hoy:
                    fechas_futuras.append((f, f"{dia:02d}/{mes:02d}/{anio}"))
                else:
                    fechas_pasadas.append(f)
            except ValueError:
                pass

    # 2. Formato "14/03/2027" o "2027-03-14"
    for m in re.finditer(r'\b(\d{1,2})[/-](\d{1,2})[/-](20\d{2})\b', low):
        dia, mes, anio = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            f = datetime(anio, mes, dia).date()
            if f >= hoy:
                fechas_futuras.append((f, f"{dia:02d}/{mes:02d}/{anio}"))
            else:
                fechas_pasadas.append(f)
        except ValueError:
            pass

    for m in re.finditer(r'\b(20\d{2})-(\d{2})-(\d{2})\b', low):
        anio, mes, dia = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            f = datetime(anio, mes, dia).date()
            if f >= hoy:
                fechas_futuras.append((f, f"{dia:02d}/{mes:02d}/{anio}"))
            else:
                fechas_pasadas.append(f)
        except ValueError:
            pass

    if fechas_futuras:
        fechas_futuras.sort(key=lambda x: x[0])
        return (True, fechas_futuras[0][1])

    if solo_futuros:
        return (False, None)

    if fechas_pasadas:
        fechas_pasadas.sort()
        f0 = fechas_pasadas[-1]
        return (True, f"{f0.day:02d}/{f0.month:02d}/{f0.year}")
    return (True, None)

def generar_consultas_evento(producto):
    termino = re.sub(r'\s+', ' ', (producto.get("busqueda") or producto.get("nombre") or "").strip())
    provincia_raw = (producto.get("provincia") or "").strip()
    prov_principal = provincia_raw.split(",")[0].strip() if provincia_raw else ""
    anio_actual = datetime.now().year
    anio_sig = anio_actual + 1

    base = f"{termino} {prov_principal}".strip()
    consultas = [
        (f'{base} entradas OR concierto OR teatro OR gira', "es-es"),
        (f'{base} {anio_actual} OR {anio_sig}', "es-es"),
        (f'{base} site:entradas.com OR site:ticketmaster.es OR site:elcorteingles.es OR site:taquilla.com', "es-es"),
        (f'{base} site:wegow.com OR site:feverup.com OR site:eventbrite.es OR site:tomaticket.es', "es-es"),
    ]
    vistos = set()
    return [(c, reg) for c, reg in consultas if c not in vistos and not vistos.add(c)]

def es_resultado_valido_evento(producto, titulo, descripcion, url=""):
    texto_norm = normalizar_texto(f"{titulo} {descripcion} {url}")
    # 1. Validar que aparece el artista/evento
    tokens = [normalizar_texto(t) for t in (producto.get("busqueda") or producto.get("nombre") or "").split()]
    stopwords = {"de", "del", "en", "el", "la", "los", "las", "un", "una", "y", "e", "-", "/"}
    req = [t for t in tokens if len(t) >= 3 and t not in stopwords]
    if req and not all(t in texto_norm for t in req):
        return False

    # 2. Validar provincia/localidad si se especificó
    prov_raw = producto.get("provincia") or ""
    provs = [normalizar_texto(p) for p in prov_raw.split(",") if normalizar_texto(p)]
    if provs and not any(p in texto_norm for p in provs):
        return False

    return True

async def consultar_evento_async(url, producto, config, browser_mgr, semaphore, snippet_ddg=""):
    async with semaphore:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        }
        texto = None
        if CurlAsyncSession is not None:
            try:
                async with CurlAsyncSession(impersonate="chrome124", timeout=12) as c_session:
                    resp = await c_session.get(url, headers=headers)
                    if resp.status_code == 200:
                        texto = resp.text
            except Exception:
                texto = None
        if not texto:
            try:
                timeout = aiohttp.ClientTimeout(total=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(url, headers=headers, allow_redirects=True) as response:
                        if response.status == 200:
                            texto = await response.text(errors="replace")
            except Exception:
                texto = None

        if not texto and browser_mgr.disponible:
            texto, _, _ = await browser_mgr.get_page_with_json(url)

        if not texto:
            return None

        titulo = producto["nombre"]
        m_title = re.search(r'<title[^>]*>(.*?)</title>', texto, re.IGNORECASE | re.DOTALL)
        if m_title:
            titulo = html.unescape(m_title.group(1)).strip()

        resumen = _extraer_contenido_evento(texto, limite=6000)
        texto_eval = f"{titulo} {resumen} {snippet_ddg}".strip()

        if not es_resultado_valido_evento(producto, titulo, texto_eval, url):
            return None

        es_futura, fecha_txt = extraer_fecha_evento_futura(texto_eval, solo_futuros=producto.get("solo_futuros", True), html_raw=texto)
        if not es_futura:
            print(f"   🕰️ Evento pasado descartado [{producto['nombre']}]: {titulo[:60]} ({url})")
            return None

        precio_det = extraer_precio(texto, url)
        precio_conocido = precio_det is not None and precio_det > 0
        precio = float(precio_det) if precio_conocido else 0.0

        tienda_nombre, pais, _ = detectar_tienda_y_pais(url)
        return {
            "producto_id": producto["id"],
            "producto": producto["nombre"],
            "tienda": urlparse(url).netloc.lower().removeprefix("www."),
            "tienda_nombre": tienda_nombre,
            "pais": pais,
            "es_internacional": False,
            "precio": precio,
            "envio": 0.0,
            "url": url,
            "titulo": titulo,
            "descripcion": resumen[:500],
            "formato_detectado": None,
            "condicion": "Evento",
            "amazon_info": None,
            "promo_info": None,
            "evento_info": {
                "provincia": producto.get("provincia") or "",
                "fecha_texto": fecha_txt,
                "precio_conocido": precio_conocido,
            },
        }

def es_url_producto_valida(url, domain=None):
    if not url:
        return False
    try:
        parsed = urlparse(url)
        path = parsed.path.lower()
        if not domain:
            domain = parsed.netloc.lower().removeprefix("www.")
        else:
            domain = domain.lower().removeprefix("www.")

        dominios_no_tienda = [
            "support.", "techcommunity.", "answers.", "wikipedia.org",
            "youtube.com", "reddit.com", "twitter.com", "facebook.com",
            "instagram.com", "tiktok.com", "vuelos.", "fluege.", "flights.",
            "specials.", "newsletter."
        ]
        if any(no_tienda in domain for no_tienda in dominios_no_tienda):
            return False

        # Descartar páginas de búsqueda, categorías, login, carrito, etc.
        patrones_no_producto = [
            "/search", "/suche", "/buscar", "/recherche", "/zoek",
            "/category/", "/categoria/", "/kategorie/", "/categories/",
            "/cart", "/carrito", "/warenkorb", "/panier", "/basket",
            "/checkout", "/account", "/cuenta", "/login", "/signin",
            "/help", "/ayuda", "/faq", "/terms", "/privacy", "/privacidad",
            "/blog", "/news", "/noticias", "/forum", "/foro", "/community"
        ]
        if any(p in path for p in patrones_no_producto):
            return False

        # Descartar páginas raíz o sin ruta
        if path in ("", "/"):
            return False

        # Validaciones específicas por marketplace/tienda
        if "amazon." in domain:
            return bool(re.search(r'/(?:dp|gp/product)/[A-Z0-9]{10}', parsed.path, re.IGNORECASE))

        if "wallapop.com" in domain:
            return "/item/" in path and bool(re.search(r'/item/(?:.*-)?\d+', path))

        if "vinted." in domain:
            return "/items/" in path and bool(re.search(r'/items/\d+', path))

        if "ebay." in domain:
            return "/itm/" in path

        if "idealo." in domain:
            if "/preisvergleich/liste/" in path:
                return False
            return True

        return True
    except Exception:
        return False

def es_entorno_datacenter():
    modo_res = os.getenv("MODO_RESIDENCIAL", "").strip().lower()
    if modo_res in ["true", "1", "si", "yes"]: return False
    if modo_res in ["false", "0", "no"]: return True
    return (os.getenv("GITHUB_ACTIONS") == "true") or (os.getenv("CI") == "true")

def es_tienda_bloqueada_en_datacenter(domain):
    return any(d in domain for d in ("amazon.", "wallapop.", "vinted.", "aliexpress."))

# ============================================================
# MOTOR ASÍNCRONO CON PLAYWRIGHT (NUEVO)
# ============================================================
# ============================================================
# MOTOR ASÍNCRONO CON PLAYWRIGHT (TOLERANTE A FALLOS)
# ============================================================
class BrowserManager:
    def __init__(self):
        self.playwright = None
        self.browser = None
        self.disponible = False
        # Limitar concurrencia estricta a 2 páginas para no saturar CPU en GitHub Actions
        self.semaphore = asyncio.Semaphore(2)

    async def start(self):
        try:
            from playwright.async_api import async_playwright
            self.playwright = await async_playwright().start()
            launch_args = ['--no-sandbox', '--disable-setuid-sandbox', '--disable-blink-features=AutomationControlled']
            try:
                self.browser = await self.playwright.chromium.launch(headless=True, args=launch_args)
            except Exception:
                self.browser = await self.playwright.chromium.launch(channel="chrome", headless=True, args=launch_args)
            self.disponible = True
            print("✅ Motor de navegador (Playwright) iniciado correctamente.")
        except Exception as e:
            print(f"⚠️ Playwright no disponible o falló al iniciar: {e}")
            print("   ℹ️ Se usará únicamente el método de petición rápida.")
            self.disponible = False

    async def stop(self):
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()

    async def get_page_content(self, url):
        html_content, titulo, _ = await self.get_page_with_json(url)
        return html_content, titulo

    async def get_page_with_json(self, url):
        if not self.disponible or not self.browser:
            return None, None, []
        async with self.semaphore:
            context = await self.browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                locale="es-ES",
                timezone_id="Europe/Madrid",
                viewport={'width': 1920, 'height': 1080}
            )
            page = await context.new_page()
            json_payloads = []
            dominios_trackers = ("google-analytics", "googletagmanager", "doubleclick", "facebook", "sentry", "datadog", "hotjar", "clarity", "cookiebot", "onetrust")

            async def _on_response(response):
                try:
                    if response.status != 200:
                        return
                    ctype = (response.headers.get("content-type") or "").lower()
                    if "application/json" not in ctype:
                        return
                    r_url = response.url.lower()
                    if any(tr in r_url for tr in dominios_trackers):
                        return
                    body = await response.text()
                    if body and len(body) <= 250000:
                        json_payloads.append(json.loads(body))
                except Exception:
                    pass

            page.on("response", _on_response)
            try:
                # Bloquear solo recursos multimedia pesados (mantener stylesheet para SPAs como Consum/Eroski)
                await page.route(
                    "**/*",
                    lambda route: route.abort() if route.request.resource_type in ["image", "media", "font"] else route.continue_()
                )
                await page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
                await page.goto(url, wait_until='domcontentloaded', timeout=25000)
                try:
                    await page.wait_for_load_state('networkidle', timeout=5000)
                except Exception:
                    pass
                try:
                    await page.wait_for_selector(
                        '[itemprop="price"], [data-testid*="price"], [class*="price"], [class*="precio"], .a-price .a-offscreen',
                        timeout=3500
                    )
                except Exception:
                    await asyncio.sleep(1.5)
                return await page.content(), await page.title(), json_payloads
            except Exception as e:
                print(f"   ⚠️ Playwright falló en {urlparse(url).netloc}: {type(e).__name__} ({e})")
                return None, None, []
            finally:
                await context.close()

    async def get_aliexpress_search_urls(self, query, max_results=5):
        if not self.disponible or not self.browser:
            return []
        from urllib.parse import quote_plus
        search_url = f"https://es.aliexpress.com/wholesale?SearchText={quote_plus(query)}"
        async with self.semaphore:
            context = await self.browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                locale="es-ES",
                timezone_id="Europe/Madrid",
                viewport={'width': 1920, 'height': 1080}
            )
            page = await context.new_page()
            try:
                await page.route(
                    "**/*",
                    lambda route: route.abort() if route.request.resource_type in ["image", "media", "font"] else route.continue_()
                )
                await page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
                await page.goto(search_url, wait_until='domcontentloaded', timeout=28000)
                try:
                    await page.wait_for_load_state('networkidle', timeout=6000)
                except Exception:
                    pass
                await asyncio.sleep(1.5)
                if max_results > 6:
                    for _ in range(2):
                        await page.evaluate("window.scrollBy(0, 1400)")
                        await asyncio.sleep(0.8)
                final_url = page.url.lower()
                if any(k in final_url for k in ("login.", "punish", "captcha", "baxia")):
                    print(f"   🛡️ AliExpress Catálogo bloqueado por verificación/login en búsqueda: {query}")
                    return []
                items = await page.evaluate("""(limit) => {
                    const out = [];
                    const seen = new Set();
                    document.querySelectorAll('a[href*="/item/"]').forEach(a => {
                        if (out.length >= limit) return;
                        const href = a.href || '';
                        const m = href.match(/(https:\\/\\/[^\\/]+\\/item\\/\\d+\\.html)/);
                        if (m && !seen.has(m[1])) {
                            seen.add(m[1]);
                            const text = (a.innerText || '').trim().replace(/\\s+/g, ' ');
                            out.push({url: m[1], titulo: text.slice(0, 160)});
                        }
                    });
                    return out;
                }""", max_results)
                return items or []
            except Exception as e:
                print(f"   ⚠️ AliExpress Catálogo falló buscando '{query}': {type(e).__name__} ({e})")
                return []
            finally:
                await context.close()

    async def get_aliexpress_item_variants(self, url):
        if not self.disponible or not self.browser:
            return None, [], None, False
        target_url = url
        if "gatewayAdapt=" not in target_url:
            sep = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{sep}gatewayAdapt=glo2esp"
        async with self.semaphore:
            context = await self.browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                locale="es-ES",
                timezone_id="Europe/Madrid",
                viewport={'width': 1920, 'height': 1080}
            )
            page = await context.new_page()
            pdp_data = None

            async def _on_pdp_response(response):
                nonlocal pdp_data
                try:
                    if response.status == 200 and "mtop.aliexpress.pdp.pc.query" in response.url:
                        txt = await response.text()
                        start = txt.find("{")
                        end = txt.rfind("}")
                        if start != -1 and end != -1:
                            pdp_data = json.loads(txt[start:end + 1])
                except Exception:
                    pass

            page.on("response", _on_pdp_response)
            try:
                await page.route(
                    "**/*",
                    lambda route: route.abort() if route.request.resource_type in ["image", "media", "font"] else route.continue_()
                )
                await page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
                await page.goto(target_url, wait_until='domcontentloaded', timeout=28000)
                try:
                    await page.wait_for_load_state('networkidle', timeout=6000)
                except Exception:
                    pass
                await asyncio.sleep(1.5)
                if max_results > 6:
                    for _ in range(2):
                        await page.evaluate("window.scrollBy(0, 1400)")
                        await asyncio.sleep(0.8)
                final_url = page.url.lower()
                if any(k in final_url for k in ("login.", "punish", "captcha", "baxia")):
                    return None, [], None, True

                titulo_dom = await page.title()
                if not pdp_data:
                    return titulo_dom, [], None, False

                res = (pdp_data.get("data") or {}).get("result") or {}
                titulo = ((res.get("PRODUCT_TITLE") or {}).get("text") or titulo_dom or "").strip()

                # Extraer coste de envío si está disponible en SHIPPING
                envio_detectado = None
                shipping_str = json.dumps(res.get("SHIPPING") or {}, ensure_ascii=False)
                if "envío gratis" in shipping_str.lower() or "free shipping" in shipping_str.lower():
                    envio_detectado = 0.0
                else:
                    m_env = re.search(r'(\d+[.,]\d{2})\s*€', shipping_str)
                    if m_env:
                        envio_detectado = convertir_numero(m_env.group(1))

                sku_obj = res.get("SKU") or {}
                price_obj = res.get("PRICE") or {}
                sku_price_map = price_obj.get("skuIdStrPriceInfoMap") or price_obj.get("skuPriceInfoMap") or {}

                img_map = {}
                for prop in sku_obj.get("skuProperties") or []:
                    for val in prop.get("skuPropertyValues") or []:
                        vid = str(val.get("propertyValueIdLong") or val.get("propertyValueId") or "")
                        if vid:
                            img_map[vid] = val.get("skuPropertyImagePath") or ""

                variantes = []
                for sp in sku_obj.get("skuPaths") or []:
                    sid = str(sp.get("skuIdStr") or sp.get("skuId") or "")
                    pinfo = sku_price_map.get(sid) or {}
                    precio_num = convertir_numero(pinfo.get("salePriceString") or pinfo.get("salePriceLocal") or "")
                    if not precio_num:
                        continue
                    attr_raw = sp.get("skuAttr") or ""
                    partes_nombre = []
                    for seg in attr_raw.split(";"):
                        if "#" in seg:
                            partes_nombre.append(seg.split("#", 1)[1].strip())
                    nombre_var = " · ".join(p for p in partes_nombre if p) or sid
                    img_url = ""
                    for p_part in (sp.get("path") or "").split(";"):
                        if ":" in p_part:
                            cand = img_map.get(p_part.split(":", 1)[1], "")
                            if cand:
                                img_url = cand
                                break
                    variantes.append({
                        "sku_id": sid,
                        "nombre": nombre_var,
                        "precio": precio_num,
                        "stock": int(sp.get("skuStock") or 0),
                        "salable": bool(sp.get("salable", True)),
                        "imagen": img_url,
                    })
                return titulo, variantes, envio_detectado, False
            except Exception as e:
                print(f"   ⚠️ Playwright falló en detalle AliExpress ({url}): {type(e).__name__} ({e})")
                return None, [], None, False
            finally:
                await context.close()

_JSON_CLAVES_PRIORITARIAS = (
    "offerprice", "salesprice", "saleprice", "currentprice", "finalprice",
    "pricetopay", "buyingprice", "unitprice", "price", "pvp", "precio"
)
_JSON_CLAVES_IGNORAR = (
    "priceperkg", "priceperunit", "unitaryprice", "referenceprice", "perkg",
    "shipping", "delivery", "minorder", "oldprice", "crossedprice",
    "regularprice", "listprice", "basisprice", "maxprice", "threshold"
)

def extraer_precio_de_json(obj, depth=0):
    """Extrae recursivamente un precio de payloads JSON internos (SPAs)."""
    if depth > 6 or obj is None:
        return None
    if isinstance(obj, dict):
        # 1. Revisar claves prioritarias en el nivel actual
        for clave_prio in _JSON_CLAVES_PRIORITARIAS:
            for k, v in obj.items():
                k_low = str(k).lower().replace("_", "")
                if any(bad in k_low for bad in _JSON_CLAVES_IGNORAR):
                    continue
                if k_low == clave_prio or k_low.endswith(clave_prio):
                    if isinstance(v, (int, float)):
                        if 0.10 <= float(v) <= 100000:
                            return float(v)
                    elif isinstance(v, str) and re.search(r'\d', v):
                        try:
                            val = convertir_numero(v)
                            if 0.10 <= val <= 100000:
                                return val
                        except ValueError:
                            pass
                    elif isinstance(v, dict):
                        for sub_k in ("value", "amount", "centAmount", "formattedValue"):
                            if sub_k in v and v[sub_k] is not None:
                                try:
                                    val = convertir_numero(v[sub_k])
                                    if sub_k == "centAmount" and val >= 10:
                                        val = val / 100.0
                                    if 0.10 <= val <= 100000:
                                        return val
                                except ValueError:
                                    pass
        # 2. Recursión en hijos
        for k, v in obj.items():
            k_low = str(k).lower().replace("_", "")
            if any(bad in k_low for bad in _JSON_CLAVES_IGNORAR):
                continue
            if isinstance(v, (dict, list)):
                res = extraer_precio_de_json(v, depth + 1)
                if res is not None:
                    return res
    elif isinstance(obj, list):
        for item in obj[:15]:
            res = extraer_precio_de_json(item, depth + 1)
            if res is not None:
                return res
    return None

def _extraer_resumen_visible(texto_html, limite=1500):
    if not texto_html:
        return ""
    sin_js = re.sub(r'<script\b[^<]*(?:(?!</script>)<[^<]*)*</script>', ' ', texto_html, flags=re.IGNORECASE)
    sin_js = re.sub(r'<style\b[^<]*(?:(?!</style>)<[^<]*)*</style>', ' ', sin_js, flags=re.IGNORECASE)
    h1_txt = " ".join(re.findall(r'<h1[^>]*>(.*?)</h1>', sin_js, flags=re.IGNORECASE | re.DOTALL))
    h1_txt = re.sub(r'<[^>]+>', ' ', html.unescape(h1_txt))
    cuerpo = re.sub(r'<[^>]+>', ' ', html.unescape(sin_js))
    cuerpo = re.sub(r'\s+', ' ', f"{h1_txt} {cuerpo}").strip()
    return cuerpo[:limite]

def _construir_oferta(producto, url, titulo, texto_html, precio):
    tienda_nombre, pais, es_inter = detectar_tienda_y_pais(url)
    resumen = _extraer_resumen_visible(texto_html)
    u_med = producto.get("unidad_medida")
    formato_detectado = extraer_formato_oferta(titulo or "", u_med) or extraer_formato_oferta(resumen, u_med)
    return {
        "producto_id": producto["id"],
        "producto": producto["nombre"],
        "tienda": urlparse(url).netloc.lower().removeprefix("www."),
        "tienda_nombre": tienda_nombre,
        "pais": pais,
        "es_internacional": es_inter,
        "precio": precio,
        "envio": extraer_envio(texto_html, url),
        "url": url,
        "titulo": titulo or producto["nombre"],
        "descripcion": resumen,
        "formato_detectado": formato_detectado,
        "condicion": detectar_condicion(url, titulo or "", texto_html),
        "amazon_info": extraer_detalles_amazon(texto_html, url, precio),
        "promo_info": extraer_promocion(texto_html, url),
    }

async def consultar_url_async(url, producto, config, browser_mgr, semaphore):
    async with semaphore:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        }
        if "amazon." in url.lower():
            headers["Cookie"] = "i18n-prefs=EUR"
        texto = None

        # 1. Petición rápida con curl_cffi (imita huella TLS de Chrome para saltar bloqueos de Cloudflare/Amazon)
        if CurlAsyncSession is not None:
            try:
                async with CurlAsyncSession(impersonate="chrome124", timeout=12) as c_session:
                    resp = await c_session.get(url, headers=headers)
                    if resp.status_code == 200:
                        texto = resp.text
            except Exception:
                texto = None

        # Fallback de petición rápida con aiohttp si curl_cffi no estaba disponible o dio error
        if not texto:
            try:
                timeout = aiohttp.ClientTimeout(total=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(url, headers=headers, allow_redirects=True) as response:
                        if response.status == 200:
                            texto = await response.text(errors="replace")
            except Exception:
                texto = None

        if texto:
            if not es_articulo_disponible_c2c(texto, url):
                print(f"   🚫 Artículo no disponible o ya vendido en {urlparse(url).netloc}: {url}")
                return None
            precio = extraer_precio(texto, url)
            if precio:
                titulo = producto["nombre"]
                m_title = re.search(r'<title[^>]*>(.*?)</title>', texto, re.IGNORECASE | re.DOTALL)
                if m_title: titulo = html.unescape(m_title.group(1)).strip()
                return _construir_oferta(producto, url, titulo, texto, precio)

        # 2. FALLBACK Playwright si la petición HTTP directa no devolvió precio
        if browser_mgr.disponible:
            print(f"   🔄 Fallo/Price missing en {urlparse(url).netloc}. Usando navegador real (Playwright)...")
            html_content, titulo_real, json_payloads = await browser_mgr.get_page_with_json(url)
            if html_content:
                if not es_articulo_disponible_c2c(html_content, url):
                    print(f"   🚫 Artículo no disponible o ya vendido en {urlparse(url).netloc}: {url}")
                    return None
                precio_pw = extraer_precio(html_content, url)
                if not precio_pw and json_payloads:
                    for payload in json_payloads:
                        precio_json = extraer_precio_de_json(payload)
                        if precio_json:
                            precio_pw = precio_json
                            print(f"   🔌 Precio extraído desde API JSON interna en {urlparse(url).netloc}: {precio_pw:.2f} €")
                            break
                if precio_pw:
                    return _construir_oferta(producto, url, titulo_real or producto["nombre"], html_content, precio_pw)
                else:
                    low_html = html_content.lower()
                    if any(ch in low_html for ch in ("just a moment", "cf-browser-verification", "challenges.cloudflare.com", "attention required! | cloudflare")):
                        print(f"   🛡️ {urlparse(url).netloc} devolvió reto anti-bot/Cloudflare ({len(html_content)} bytes).")
                    elif "amazon." in url.lower() and any(nd in low_html for nd in ("ver todas las opciones de compra", "see all buying options", "no disponible por el momento")):
                        print(f"   ℹ️ Amazon ({urlparse(url).netloc}) sin oferta directa en BuyBox.")
                    else:
                        print(f"   ℹ️ Playwright cargó {urlparse(url).netloc} ({len(html_content)} bytes), pero no detectó precio.")
        else:
            print(f"   ⚠️ No se pudo extraer el precio en {urlparse(url).netloc} (Playwright no disponible en este entorno).")
        return None

def obtener_modo_aliexpress(producto, config):
    if not config.get("aliexpress_habilitado", True):
        return "ninguno"
    modo = str(producto.get("aliexpress_modo") or "").strip().lower()
    if modo in ("catalogo", "url_directa", "ambos", "ninguno"):
        return modo
    urls_ali = producto.get("aliexpress_urls")
    if isinstance(urls_ali, list) and any(str(u).strip() for u in urls_ali):
        return "url_directa"
    return "ninguno"

def _parsear_lista_terminos(valor):
    if not valor:
        return []
    if isinstance(valor, list):
        return [str(x).strip() for x in valor if str(x).strip()]
    return [x.strip() for x in str(valor).split(",") if x.strip()]

def _ocr_disponible():
    import shutil
    return bool(shutil.which("tesseract"))

def _ejecutar_tesseract_sync(img_bytes):
    import subprocess
    import tempfile
    import os
    data = img_bytes
    suffix = ".png"
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(img_bytes)).convert("L")
        if im.width < 800:
            scale = 2
            im = im.resize((im.width * scale, im.height * scale), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        data = buf.getvalue()
    except Exception:
        suffix = ".img"

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tf:
            tf.write(data)
            tmp_path = tf.name
        proc = subprocess.run(
            ["tesseract", tmp_path, "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=12,
        )
        return (proc.stdout or "").strip()
    except Exception:
        return ""
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

async def ocr_imagen_url_async(img_url, cache=None):
    if not img_url:
        return ""
    if cache is not None and img_url in cache:
        return cache[img_url]
    texto = ""
    try:
        img_bytes = None
        if CurlAsyncSession is not None:
            try:
                async with CurlAsyncSession(impersonate="chrome124", timeout=10) as cs:
                    r = await cs.get(img_url)
                    if r.status_code == 200:
                        img_bytes = r.content
            except Exception:
                img_bytes = None
        if img_bytes is None:
            try:
                timeout = aiohttp.ClientTimeout(total=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(img_url) as resp:
                        if resp.status == 200:
                            img_bytes = await resp.read()
            except Exception:
                img_bytes = None
        if img_bytes:
            texto = await asyncio.to_thread(_ejecutar_tesseract_sync, img_bytes)
    except Exception:
        texto = ""
    if cache is not None:
        cache[img_url] = texto
    return texto

def seleccionar_variante_aliexpress(variantes, producto):
    disponibles = [v for v in variantes if v.get("salable") and v.get("stock", 0) > 0 and v.get("precio", 0) > 0]
    if not disponibles:
        return None

    incluir_grupos = _parsear_lista_terminos(producto.get("aliexpress_variante_incluir"))
    excluir_terms = _parsear_lista_terminos(producto.get("aliexpress_variante_excluir"))

    candidatas = []
    for v in disponibles:
        texto_eval = f"{v['nombre']} {v.get('ocr_texto', '')}".strip()
        v_norm = normalizar_texto(texto_eval)
        if excluir_terms and any(normalizar_texto(ex) in v_norm for ex in excluir_terms):
            continue
        if incluir_grupos:
            coincide_grupo = False
            for grp in incluir_grupos:
                palabras = [p for p in normalizar_texto(grp).split() if p]
                if palabras and all(p in v_norm for p in palabras):
                    coincide_grupo = True
                    break
            if not coincide_grupo:
                continue
        candidatas.append(v)

    if not candidatas:
        return None
    candidatas.sort(key=lambda x: x["precio"])
    return candidatas[0]

async def consultar_aliexpress_url_async(url, producto, config, browser_mgr, semaphore, metodo="catalogo", ocr_cache=None):
    if not browser_mgr.disponible:
        return None
    async with semaphore:
        titulo, variantes, envio_detectado, bloqueado = await browser_mgr.get_aliexpress_item_variants(url)
    if bloqueado:
        print(f"   🛡️ AliExpress bloqueado por verificación/login en {url}")
        return None
    if not variantes:
        print(f"   ℹ️ AliExpress sin variantes/precios detectados en {url}")
        return None

    variante = seleccionar_variante_aliexpress(variantes, producto)
    ocr_usado = False

    if not variante and producto.get("aliexpress_variante_incluir") and producto.get("aliexpress_usar_ocr", True):
        if _ocr_disponible():
            excluir_terms = _parsear_lista_terminos(producto.get("aliexpress_variante_excluir"))
            max_u = producto.get("precio_maximo_unidad")
            tope_ocr = (float(max_u) * 1.5) if max_u else None
            # Pre-filtrar candidatas válidas con imagen para no hacer OCR innecesario
            candidatas_ocr = []
            for v in variantes:
                if not (v.get("salable") and v.get("stock", 0) > 0 and v.get("precio", 0) > 0 and v.get("imagen")):
                    continue
                v_norm = normalizar_texto(v["nombre"])
                if excluir_terms and any(normalizar_texto(ex) in v_norm for ex in excluir_terms):
                    continue
                if tope_ocr and v["precio"] > tope_ocr:
                    continue
                candidatas_ocr.append(v)

            if candidatas_ocr:
                ocr_tasks = [ocr_imagen_url_async(v["imagen"], cache=ocr_cache) for v in candidatas_ocr]
                ocr_resultados = await asyncio.gather(*ocr_tasks, return_exceptions=True)
                for v, txt_ocr in zip(candidatas_ocr, ocr_resultados):
                    if isinstance(txt_ocr, str) and txt_ocr:
                        v["ocr_texto"] = txt_ocr
                variante = seleccionar_variante_aliexpress(variantes, producto)
                if variante and variante.get("ocr_texto"):
                    ocr_usado = True
        else:
            print(f"   ℹ️ OCR (tesseract) no disponible en el sistema; solo se evaluó texto de SKU en {url}")

    if not variante:
        print(f"   🚫 AliExpress ({url}): ninguna de las {len(variantes)} variantes cumplió stock/filtros de modelo.")
        return None

    metodo_label = "Búsqueda catálogo AliExpress" if metodo == "catalogo" else "URL directa AliExpress"
    if ocr_usado:
        metodo_label += " + OCR imagen"
    var_label = variante["nombre"]
    if ocr_usado:
        var_label = f"{variante['nombre']} [OCR]"
    desc_ali = f"{metodo_label} | Variante: {var_label} (SKU {variante['sku_id']}, stock {variante['stock']})"
    oferta = _construir_oferta(producto, url, titulo or producto["nombre"], desc_ali, variante["precio"])
    if envio_detectado is not None:
        oferta["envio"] = envio_detectado
        oferta["envio_conocido"] = True
    oferta["aliexpress_info"] = {
        "metodo": metodo,
        "metodo_label": metodo_label,
        "variante": var_label,
        "sku_id": variante["sku_id"],
        "total_variantes": len(variantes),
        "ocr_usado": ocr_usado,
    }
    return oferta

async def buscar_producto_async(producto, pais_default, config, browser_mgr, ddg_coord=None):
    consultas = generar_consultas(producto, config)
    resultados = []
    vistos = set()
    semaphore = asyncio.Semaphore(3) # Máximo 3 peticiones simultáneas por producto
    ddg_coord_local = ddg_coord is None
    if ddg_coord_local:
        ddg_coord = DDGCoordinator(
            delay_min=config.get("ddg_delay_min_segundos", 8.0),
            delay_max=config.get("ddg_delay_max_segundos", 15.0),
            proxy=config.get("ddg_proxy"),
            backend=config.get("ddg_backend", "auto"),
            cooldown_horas=config.get("ddg_cooldown_horas", 6.0),
            max_consultas=config.get("ddg_max_consultas_por_ciclo", 15),
        )

    # 1. Procesar URLs fijas en paralelo
    urls_fijas = []
    if producto.get("url"): urls_fijas.append(producto["url"])
    if producto.get("urls") and isinstance(producto["urls"], list): urls_fijas.extend(producto["urls"])

    if urls_fijas:
        tasks = [
            consultar_aliexpress_url_async(u, producto, config, browser_mgr, semaphore, metodo="url_directa")
            if "aliexpress." in u.lower()
            else consultar_url_async(u, producto, config, browser_mgr, semaphore)
            for u in urls_fijas
        ]
        resultados_fijos = await asyncio.gather(*tasks, return_exceptions=True)
        for res in resultados_fijos:
            if isinstance(res, dict) and res:
                if es_resultado_valido(producto, res["titulo"], res.get("descripcion", ""), res["precio"], config, res["url"]):
                    print(f"   🎯 Oferta fija válida [{producto['nombre']}]: {res['precio']:.2f} € en {res['tienda_nombre']} -> {res['titulo'][:60]}")
                    resultados.append(res)
                    vistos.add(res["url"])
                else:
                    print(f"   🚫 Descartada URL fija [{producto['nombre']}]: '{res['titulo'][:50]}' ({res['precio']:.2f} € en {res['tienda_nombre']})")

    # 1b. Flujo dedicado de AliExpress (diferenciando URL directa vs búsqueda automática en catálogo)
    modo_ali = obtener_modo_aliexpress(producto, config)
    if modo_ali != "ninguno":
        if es_entorno_datacenter():
            print(f"   🛡️ AliExpress omitido en entorno datacenter/CI para [{producto['nombre']}] (usa MODO_RESIDENCIAL=true).")
        elif not browser_mgr.disponible:
            print(f"   ⚠️ AliExpress requiere Playwright activo para [{producto['nombre']}].")
        else:
            ocr_cache = {}
            if modo_ali in ("url_directa", "ambos"):
                urls_ali = [str(u).strip() for u in (producto.get("aliexpress_urls") or []) if str(u).strip()]
                urls_ali = [u for u in urls_ali if u not in vistos]
                if urls_ali:
                    print(f"   🔗 [AliExpress URL Directa] Comprobando {len(urls_ali)} enlace(s) para [{producto['nombre']}]...")
                    tasks_ali_dir = [
                        consultar_aliexpress_url_async(u, producto, config, browser_mgr, semaphore, metodo="url_directa", ocr_cache=ocr_cache)
                        for u in urls_ali
                    ]
                    res_ali_dir = await asyncio.gather(*tasks_ali_dir, return_exceptions=True)
                    for res in res_ali_dir:
                        if isinstance(res, dict) and res:
                            if es_resultado_valido(producto, res["titulo"], res.get("descripcion", ""), res["precio"], config, res["url"]):
                                var_txt = (res.get("aliexpress_info") or {}).get("variante", "")
                                print(f"   🎯 [AliExpress URL Directa] Válida [{producto['nombre']}]: {res['precio']:.2f} € | Variante: {var_txt} -> {res['titulo'][:50]}")
                                resultados.append(res)
                                vistos.add(res["url"])
                            else:
                                print(f"   🚫 [AliExpress URL Directa] Descartada [{producto['nombre']}]: '{res['titulo'][:50]}' ({res['precio']:.2f} €)")

            if modo_ali in ("catalogo", "ambos"):
                max_res_ali = int(producto.get("aliexpress_max_resultados") or 8)
                termino_ali = (producto.get("busqueda") or producto.get("nombre") or "").strip()
                print(f"   🛍️ [AliExpress Catálogo] Buscando '{termino_ali}' en es.aliexpress.com (máx {max_res_ali})...")
                items_cat = await browser_mgr.get_aliexpress_search_urls(termino_ali, max_results=max_res_ali)
                urls_cat = [it["url"] for it in items_cat if it.get("url") and it["url"] not in vistos]
                if urls_cat:
                    tasks_ali_cat = [
                        consultar_aliexpress_url_async(u, producto, config, browser_mgr, semaphore, metodo="catalogo", ocr_cache=ocr_cache)
                        for u in urls_cat
                    ]
                    res_ali_cat = await asyncio.gather(*tasks_ali_cat, return_exceptions=True)
                    for res in res_ali_cat:
                        if isinstance(res, dict) and res:
                            if es_resultado_valido(producto, res["titulo"], res.get("descripcion", ""), res["precio"], config, res["url"]):
                                var_txt = (res.get("aliexpress_info") or {}).get("variante", "")
                                print(f"   🎯 [AliExpress Catálogo] Válida [{producto['nombre']}]: {res['precio']:.2f} € | Variante: {var_txt} -> {res['titulo'][:50]}")
                                resultados.append(res)
                                vistos.add(res["url"])
                            else:
                                print(f"   🚫 [AliExpress Catálogo] Descartada [{producto['nombre']}]: '{res['titulo'][:50]}' ({res['precio']:.2f} €)")
                else:
                    print(f"   ℹ️ [AliExpress Catálogo] Sin resultados nuevos para '{termino_ali}'.")

    # 2. Búsqueda DuckDuckGo serializada, con sesión única y pausa anti-bloqueo
    try:
        for i, (consulta, region) in enumerate(consultas):
            async with ddg_coord.lock:
                if ddg_coord.bloqueado or ddg_coord.limite_alcanzado:
                    break
                if ddg_coord.max_consultas > 0 and ddg_coord.queries_ejecutadas >= ddg_coord.max_consultas:
                    ddg_coord.limite_alcanzado = True
                    print(f"   ⏸️ Alcanzado límite de {ddg_coord.max_consultas} consultas DDG en este ciclo para proteger la IP. El resto rotará en el próximo ciclo.")
                    break
                transcurrido = time.monotonic() - ddg_coord.last_query_ts
                espera = random.uniform(ddg_coord.delay_min, ddg_coord.delay_max) - transcurrido
                if ddg_coord.queries_ejecutadas > 0 and ddg_coord.queries_ejecutadas % 5 == 0:
                    espera = max(espera, 0.0) + random.uniform(5.0, 10.0)
                if espera > 0 and ddg_coord.last_query_ts > 0:
                    await asyncio.sleep(espera)
                try:
                    buscador = ddg_coord._get_buscador()
                    encontrados, rate_limited, hubo_error = await asyncio.to_thread(
                        buscar_en_ddgs, buscador, consulta, region, ddg_coord.backend
                    )
                except Exception as e_ddg:
                    encontrados, rate_limited, hubo_error = [], _es_error_ratelimit_ddg(e_ddg), True
                finally:
                    ddg_coord.last_query_ts = time.monotonic()
                    ddg_coord.queries_ejecutadas += 1

                if hubo_error:
                    ddg_coord.errores_consecutivos += 1
                    ddg_coord.close()
                else:
                    ddg_coord.errores_consecutivos = 0

                if rate_limited or ddg_coord.errores_consecutivos >= 3:
                    ddg_coord.bloqueado = True
                    ddg_coord.cooldown_hasta = time.time() + (ddg_coord.cooldown_horas * 3600)
                    motivo = "rate-limit" if rate_limited else f"{ddg_coord.errores_consecutivos} errores consecutivos"
                    print(f"   🛑 DuckDuckGo devolvió {motivo}. Se pausan las búsquedas en DDG durante {ddg_coord.cooldown_horas:.1f}h para evitar bloquear tu IP.")
                    break

            tasks_ddg = []
            for res in encontrados:
                raw_url = res.get("href", "")
                if not raw_url.startswith(("http://", "https://")): continue
                
                url = canonicalizar_url(raw_url)
                domain = urlparse(url).netloc.lower().removeprefix("www.")
                
                # FILTRO 1: Dominios ignorados (buscadores, publicidad)
                if any(ign in domain for ign in DOMINIOS_IGNORADOS): continue
                
                # FILTRO 2: Dominios que NO son tiendas (evita support, wikipedia, foros, vuelos, promociones, etc.)
                dominios_no_tienda = [
                    "support.", "techcommunity.", "answers.", "wikipedia.org",
                    "youtube.com", "reddit.com", "twitter.com", "facebook.com",
                    "instagram.com", "tiktok.com", "vuelos.", "fluege.", "flights.",
                    "specials.", "newsletter."
                ]
                if any(no_tienda in domain for no_tienda in dominios_no_tienda): continue
                
                # FILTRO 3: URLs ya vistas/consultadas (evita consultar el mismo producto varias veces por búsqueda)
                dedup_key = clave_deduplicacion_url(url)
                if url in vistos or dedup_key in vistos: continue
                
                # FILTRO 4: Validación estricta de URL
                if es_evento(producto):
                    if not es_url_evento_valida(url, domain): continue
                else:
                    if not es_url_producto_valida(url, domain): continue

                # FILTRO 5: Solo permitir dominios de la UE si la opción está activa (no aplica a eventos)
                if not es_evento(producto):
                    if config.get("solo_union_europea", True):
                        if not es_tienda_ue(url): continue
                    elif not es_tienda_ue(url) and not any(x in domain for x in ["amazon.", "wallapop", "vinted", "ebay"]):
                        continue

                # FILTRO 6: Pre-descarte si el resultado de DDG no contiene ninguna palabra clave del producto
                ddg_texto = normalizar_texto(f"{res.get('title', '')} {res.get('body', '')} {url}")
                tokens_busqueda = [normalizar_texto(t).strip() for t in producto.get("busqueda", "").split()]
                stopwords_pre = {"de", "del", "en", "el", "la", "los", "las", "un", "una", "al", "da", "di", "in", "of", "for", "with", "to", "at", "zu", "im", "am", "und", "y", "e", "-", "/", "&", "+"}
                tokens_relevantes = [t for t in tokens_busqueda if t and t not in stopwords_pre and len(t) >= 3]
                if tokens_relevantes and not any(t in ddg_texto for t in tokens_relevantes):
                    continue

                vistos.add(url)
                vistos.add(dedup_key)
                if es_evento(producto):
                    tasks_ddg.append(consultar_evento_async(url, producto, config, browser_mgr, semaphore, snippet_ddg=f"{res.get('title', '')} {res.get('body', '')}"))
                else:
                    tasks_ddg.append(consultar_url_async(url, producto, config, browser_mgr, semaphore))

            if tasks_ddg:
                resultados_ddg = await asyncio.gather(*tasks_ddg, return_exceptions=True)
                for res in resultados_ddg:
                    if isinstance(res, dict) and res:
                        if es_evento(producto):
                            ev_info = res.get("evento_info") or {}
                            fecha_s = ev_info.get("fecha_texto") or "próximamente"
                            print(f"   🎭 Evento válido [{producto['nombre']}]: {fecha_s} en {res['tienda_nombre']} -> {res['titulo'][:60]}")
                            resultados.append(res)
                        elif es_resultado_valido(producto, res["titulo"], res.get("descripcion", ""), res["precio"], config, res["url"]):
                            print(f"   🎯 Oferta válida [{producto['nombre']}]: {res['precio']:.2f} € en {res['tienda_nombre']} -> {res['titulo'][:60]}")
                            resultados.append(res)
                        else:
                            print(f"   🚫 Descartado por filtro [{producto['nombre']}]: '{res['titulo'][:50]}' ({res['precio']:.2f} € en {res['tienda_nombre']})")
                                
    except Exception as error:
        print(f"Error general en buscador para '{producto['nombre']}': {error}")
    finally:
        if ddg_coord_local:
            ddg_coord.close()
        
    return resultados
    
# ============================================================
# PROGRAMA PRINCIPAL ACTUALIZADO (ASYNC)
# ============================================================
async def main_async():
    print("=" * 60)
    print("MONITOR UNIVERSAL DE PRECIOS (OPTIMIZADO ASYNC)")
    print("=" * 60)
    try:
        import github_sync
        if github_sync.esta_activo():
            github_sync.pull_todos()
    except Exception as e_gh:
        print(f"⚠️ [GitHub Sync] Error al sincronizar al inicio: {e_gh}")
    config = cargar_configuracion()
    estado = cargar_estado()
    productos_activos = [p for p in config.get("productos", []) if p.get("activo", True)]
    if not productos_activos:
        print("No hay productos activos configurados.")
        return
    print(f"Productos activos a monitorizar: {len(productos_activos)}")
    print("🌐 Iniciando motor de navegador (Playwright) para webs complejas...")
    browser_mgr = BrowserManager()
    await browser_mgr.start()
    cooldown_hasta = _parsear_timestamp(estado.get("ddg_cooldown_hasta"))
    ddg_coord = DDGCoordinator(
        delay_min=config.get("ddg_delay_min_segundos", 8.0),
        delay_max=config.get("ddg_delay_max_segundos", 15.0),
        proxy=config.get("ddg_proxy"),
        backend=config.get("ddg_backend", "auto"),
        cooldown_horas=config.get("ddg_cooldown_horas", 6.0),
        max_consultas=config.get("ddg_max_consultas_por_ciclo", 15),
        cooldown_hasta=cooldown_hasta,
        timeout=config.get("ddg_timeout_segundos", 20),
    )
    if ddg_coord.bloqueado:
        fin_cd = datetime.fromtimestamp(cooldown_hasta).strftime("%d/%m %H:%M")
        print(f"⏸️ DuckDuckGo en enfriamiento hasta {fin_cd} para evitar bloqueos de IP (solo se comprobarán URLs fijas).")

    # Rotar orden de productos en cada ciclo para repartir el presupuesto de consultas DDG
    offset = int(estado.get("ddg_product_offset", 0) or 0) % len(productos_activos)
    productos_ordenados = productos_activos[offset:] + productos_activos[:offset]

    try:
        tasks = [buscar_producto_async(p, config.get("pais", "España"), config, browser_mgr, ddg_coord=ddg_coord) for p in productos_ordenados]
        resultados_por_producto = await asyncio.gather(*tasks, return_exceptions=True)
        for producto, ofertas in zip(productos_ordenados, resultados_por_producto):
            if isinstance(ofertas, Exception):
                print(f"❌ Error al buscar '{producto.get('nombre')}': {ofertas}")
                continue
            print(f"\n🔎 {producto['nombre']}: {len(ofertas)} resultados válidos encontrados.")
            for oferta in ofertas:
                try:
                    procesar_oferta(producto, oferta, config, estado)
                except Exception as err_oferta:
                    print(f"   ⚠️ Error al procesar oferta: {err_oferta}")
    finally:
        print("\n💾 Guardando estado y cerrando navegador...")
        ddg_coord.close()
        if ddg_coord.bloqueado and ddg_coord.cooldown_hasta > time.time():
            estado["ddg_cooldown_hasta"] = datetime.fromtimestamp(ddg_coord.cooldown_hasta, tz=timezone.utc).isoformat()
        elif "ddg_cooldown_hasta" in estado and time.time() >= _parsear_timestamp(estado.get("ddg_cooldown_hasta")):
            estado.pop("ddg_cooldown_hasta", None)
        if ddg_coord.limite_alcanzado:
            estado["ddg_product_offset"] = (offset + 1) % len(productos_activos)
        await browser_mgr.stop()
        guardar_estado(estado)
        try:
            import github_sync
            if github_sync.esta_activo():
                github_sync.subir_archivo_github("historico.csv", HISTORY_FILE, "Monitor: Actualizar historico.csv [skip ci]")
                github_sync.subir_archivo_github("monitor_state.json", STATE_FILE, "Monitor: Actualizar monitor_state.json [skip ci]")
        except Exception as e_gh:
            print(f"⚠️ [GitHub Sync] Error al subir archivos tras finalizar: {e_gh}")
        print("✅ Monitor finalizado correctamente.")

if __name__ == "__main__":
    asyncio.run(main_async())