# Monitor Universal de Precios (España y Europa) con Alertas por Telegram

Monitor automático de precios configurable mediante `config.json` para rastrear ofertas en tiendas online de **España y de toda Europa que envíen a España** (Amazon España, Amazon Alemania, Amazon Francia, Amazon Italia, Geizhals, Idealo, PcComponentes, etc.), recibiendo alertas en Telegram cuando el precio final (**incluyendo gastos de envío a España**) cumpla tus objetivos.

---

## 🚀 Características principales

* **Rastreo en España y la Unión Europea (Sin aduanas):** Consulta automáticamente tiendas del mercado único de la UE (Amazon España, Alemania, Francia, Italia, Países Bajos, Geizhals, Idealo UE, PcComponentes, etc.). **Excluye Reino Unido (UK)**, EE.UU., Suiza y terceros países para evitar aranceles, DUA y costes de importación.
* **Soporte para Wallapop y Vinted:** Rastrea anuncios de particulares en Wallapop y Vinted, calculando el importe final sumando el envío y el seguro de protección al comprador (4.50 €). Descarta automáticamente artículos rotos, averiados o para piezas.
* **Soporte para AliExpress (Catálogo y URLs directas con verificación de variantes):** Permite buscar automáticamente en `es.aliexpress.com` o vigilar fichas concretas entrando al detalle del producto para leer los precios reales por SKU/variante (evitando precios gancho de accesorios o piezas sueltas). Diferencia explícitamente el método usado tanto en logs como en Telegram y en el panel web.
* **Soporte para Conciertos y Eventos por Provincia (`tipo: "evento"`):** Permite vigilar si un artista o espectáculo llega próximamente a una provincia concreta (ej. `Manu Sánchez` en `Málaga`), filtrando eventos pasados y alertando en Telegram con la fecha detectada y el enlace.
* **Gastos de envío a España incluidos:** 
  * Detecta envíos gratis en España e internacionales.
  * Si compras en una tienda europea (ej. Amazon Alemania), aplica el coste estimado de envío internacional a España (por defecto 6.50 €) si no viene desglosado en el texto, evitando que te sorprendan portes caros al pagar.
  * Reparte los portes entre las unidades del pedido (`(precio × cantidad + envío) / cantidad`).
* **Universal y configurable:** Define cualquier producto en `config.json` (discos duros, móviles, componentes, etc.).
* **Cálculo por unidad de medida:** Soporta cálculo y alertas por €/TB, €/GB, €/kg, etc.
* **Valores opcionales (`null`):** Puedes poner `null` en cualquiera de los límites (`precio_maximo_unidad`, `precio_maximo_pedido`, `precio_maximo_por_unidad_medida`) si no deseas aplicarlo.
* **Filtro antifalsos positivos:** Descarta accesorios (cables, carcasas, fundas) y productos de segunda mano o reacondicionados.
* **Histórico y control de duplicados:** Registra cada observación en `historico.csv` (indicando tienda y bandera del país) y guarda el estado en `monitor_state.json` para no repetir alertas a menos que el precio baje.
* **Automatización en GitHub Actions:** Programado para ejecutarse periódicamente en la nube sin agotar minutos.

---

## ⚙️ Configuración (`config.json`)

El comportamiento del monitor se controla desde `config.json`:

```json
{
  "intervalo_minutos": 60,
  "pais": "España",
  "moneda": "EUR",
  "buscar_en_europa": true,
  "solo_union_europea": true,
  "incluir_wallapop_vinted": true,
  "envio_wallapop_vinted_estimado": 4.50,
  "envio_europa_estimado": 6.50,
  "incluir_envio": true,
  "exigir_envio_confirmado": false,
  "envio_por_defecto": 4.50,
  "notificar_bajadas": true,
  "solo_nuevas_ofertas": true,
  "productos": [
    {
      "id": "wd-red-8tb",
      "nombre": "WD Red Plus 8TB",
      "busqueda": "WD80EFPX",
      "capacidad": 8,
      "unidad_medida": "TB",
      "precio_maximo_unidad": 160,
      "precio_maximo_pedido": null,
      "precio_maximo_por_unidad_medida": 20,
      "cantidad": 2,
      "activo": true
    },
    {
      "id": "wd-red-6tb",
      "nombre": "WD Red Plus 6TB",
      "busqueda": "WD60EFPX",
      "capacidad": 6,
      "unidad_medida": "TB",
      "precio_maximo_unidad": 287,
      "precio_maximo_pedido": null,
      "precio_maximo_por_unidad_medida": 48,
      "cantidad": 2,
      "activo": true
    }
  ]
}
```

### Opciones globales:
* `buscar_en_europa` (bool): Si es `true`, rastrea tiendas europeas (Amazon DE, FR, IT, Geizhals, etc.) además de España.
* `envio_europa_estimado` (float): Coste estimado de envío a España para tiendas europeas (ej: `6.50` €) cuando no aparezca expresamente en el texto.
* `incluir_envio` (bool): Si es `true`, suma siempre los gastos de envío al coste final.
* `envio_por_defecto` (float): Coste de envío nacional estimado si la tienda española no lo especifica ni es gratis (ej: `4.50` €).
* `intervalo_minutos` (int): Tiempo mínimo entre ejecuciones locales. En GitHub Actions se sincroniza con el cron del workflow.
* `aliexpress_habilitado` (bool): Activa o desactiva globalmente las búsquedas en AliExpress (por defecto `true`). En entornos de datacenter/CI se omite automáticamente salvo que `MODO_RESIDENCIAL=true`.

### Opciones por producto:
* `busqueda`: Código de modelo exacto (ej. `WD60EFPX`) o términos clave.
* `precio_maximo_unidad`: Límite máximo por unidad (con envío incluido). Pon `null` si no quieres usarlo.
* `precio_maximo_pedido`: Límite máximo para el pedido completo (`precio × cantidad + envío`). Pon `null` si no te interesa.
* `precio_maximo_por_unidad_medida`: Límite en la unidad de medida (ej. `20` para 20 €/TB). Pon `null` si no lo necesitas.
* `unidad_medida`: Medida (`TB`, `GB`, `kg`, etc.).
* `capacidad`: Capacidad unitaria (ej. `8` para 8TB).
* `cantidad`: Número de unidades para el pedido (el coste de envío se suma una sola vez al total del lote).
* `activo`: `true` para monitorizar, `false` para pausar.
* `aliexpress_modo`: Método de búsqueda en AliExpress para ese producto:
  * `"ninguno"` *(por defecto)*: No busca en AliExpress.
  * `"catalogo"`: Búsqueda automática en el catálogo de `es.aliexpress.com`, entrando al detalle de los primeros resultados para verificar variantes y precio real.
  * `"url_directa"`: Vigila únicamente las fichas indicadas en `aliexpress_urls` *(si `aliexpress_urls` tiene enlaces y no se define `aliexpress_modo`, se asume `"url_directa"`)*.
  * `"ambos"`: Combina búsqueda automática en catálogo y vigilancia de URLs directas.
* `aliexpress_max_resultados`: Número máximo de fichas del catálogo de AliExpress a inspeccionar por producto (por defecto `8`, hasta `20` para búsquedas intensivas).
* `aliexpress_variante_incluir`: Texto o lista de palabras clave (separadas por comas) que debe contener el nombre de la variante/SKU seleccionada o el texto leído de su imagen (ej. `"240 400 1000 1500"`, `"C Set"`, `"2.4G, Black"`).
* `aliexpress_variante_excluir`: Texto o lista de palabras clave a descartar en la variante para evitar precios gancho de accesorios (ej. `"case, cable, cover, whetstone"`).
* `aliexpress_usar_ocr`: `true` *(por defecto)* para leer mediante OCR (`tesseract`) el texto impreso en las miniaturas de las variantes cuando el nombre del SKU es genérico (ej. `A Set`, `B Set`, `C Set`). La imagen Docker ya incluye `tesseract-ocr`; en ejecución local requiere tener `tesseract` instalado.
* `aliexpress_urls`: Lista de URLs directas de AliExpress (`https://es.aliexpress.com/item/....html`) para el modo `"url_directa"` o `"ambos"`.

#### Ejemplo de configuración para AliExpress
```json
{
  "id": "8bitdo-64",
  "nombre": "8BitDo 64 2.4G Wireless Controller",
  "busqueda": "8BitDo 64 2.4G Wireless Controller",
  "precio_maximo_unidad": 45,
  "aliexpress_modo": "catalogo",
  "aliexpress_max_resultados": 5,
  "aliexpress_variante_excluir": "case, cable, bag, cover",
  "activo": true
},
{
  "id": "afilador-cuchillos",
  "nombre": "Afilador enrollable diamante 15/20",
  "busqueda": "Afilador de cuchillos enrollable",
  "precio_maximo_unidad": 25,
  "aliexpress_modo": "url_directa",
  "aliexpress_variante_incluir": "C Set",
  "aliexpress_urls": [
    "https://es.aliexpress.com/item/1005008845882086.html"
  ],
  "activo": true
}
```

> [!NOTE]
> AliExpress bloquea habitualmente IPs de datacenter (como GitHub Actions), por lo que este flujo está pensado para ejecutarse en entorno residencial (`MODO_RESIDENCIAL=true`) con Playwright activo. Cuando cada vendedor nombra sus packs con códigos genéricos (`A Set`, `B Set`, `C Set`) y pone los detalles en la foto, `aliexpress_usar_ocr: true` permite buscar de forma intensiva entre múltiples vendedores usando las palabras clave del modelo real (ej. `"240 400 1000 1500"`).

### 🎭 Conciertos y Eventos por Provincia (`tipo: "evento"`)
También puedes configurar entradas para detectar **próximos conciertos, obras o eventos** en una provincia concreta (sin requerir precio máximo ni gastos de envío):
* `tipo`: `"evento"` (por defecto `"producto"`).
* `busqueda`: Nombre del artista, gira o evento (ej. `"Manu Sánchez"`).
* `provincia`: Provincia o lista de localidades separadas por comas (ej. `"Málaga"` o `"Málaga, Marbella, Fuengirola"`).
* `solo_futuros`: `true` *(por defecto)* para descartar automáticamente noticias o fechas ya celebradas.
* `precio_maximo_unidad`: Opcional (`null` para recibir cualquier evento detectado, o un importe máximo de entrada en €).

```json
{
  "id": "manu-sanchez-malaga",
  "nombre": "Manu Sánchez en Málaga",
  "tipo": "evento",
  "busqueda": "Manu Sánchez",
  "provincia": "Málaga",
  "precio_maximo_unidad": null,
  "solo_futuros": true,
  "activo": true
}
```

---

## 🤖 Configuración del Bot de Telegram

### 1. Crear el bot
1. Abre Telegram, busca [@BotFather](https://t.me/botfather) y pulsa **/start**.
2. Envía el comando `/newbot` y sigue los pasos para asignarle un nombre y un usuario.
3. Al finalizar, BotFather te entregará el **Bot Token** (guárdalo).

### 2. Obtener el Chat ID o Group ID
Puedes recibir las alertas por mensaje privado o en un grupo:

* **Opción A: En un grupo de Telegram (Recomendado)**
  1. Crea un nuevo grupo en Telegram y añade a tu bot recién creado.
  2. Añade también al bot [@getidsbot](https://t.me/getidsbot) dentro del grupo.
  3. En cuanto entre, `@getidsbot` enviará un mensaje mostrando la información del grupo, incluyendo el **`groupId`** (suele ser un número negativo que empieza por un guion, ej: `-100xxxxxxxxxx`).
  4. Copia ese ID (incluyendo el guion `-`) y elimina a `@getidsbot` del grupo.

* **Opción B: En un chat privado con el bot**
  1. Abre una conversación privada con tu bot y pulsa **/start** (o envíale cualquier mensaje).
  2. Habla con [@userinfobot](https://t.me/userinfobot) o reenvíale un mensaje a [@getidsbot](https://t.me/getidsbot) para obtener tu `Id` numérico personal.

> [!IMPORTANT]
> **Imprescindible:** Si usas un chat privado, debes haberle enviado al menos un mensaje al bot (o pulsado `/start`). Si usas un grupo, el bot debe ser miembro del grupo. De lo contrario, Telegram rechazará el envío con un error `403 Forbidden`.

### 3. Configurar en GitHub
1. En tu repositorio de GitHub, dirígete a:
   `Settings > Secrets and variables > Actions`
2. Configura las siguientes credenciales:
   * **En Secrets (`New repository secret`):**
     * Nombre: `TELEGRAM_BOT_TOKEN` (o `BOT_TOKEN`)
     * Valor: El token que te dio BotFather.
   * **En Variables (`New repository variable`) o en Secrets:**
     * Nombre: `TELEGRAM_CHAT_ID` (o `CHAT_ID`)
     * Valor: El `groupId` (o chat id numérico) obtenido con `@getidsbot`.

---

## 💻 Ejecución local (opcional)

1. Instalar dependencias del sistema y de Python:
   ```bash
   pip install -r requirements.txt
   playwright install chromium
   ```

2. Definir variables y ejecutar:
   ```bash
   export TELEGRAM_BOT_TOKEN="tu_token_aqui"
   export TELEGRAM_CHAT_ID="tu_chat_id_aqui"
   python monitor.py
   ```

3. (Opcional) Iniciar el panel web de control:
   ```bash
   python web_app.py
   ```

---

## 🌐 Panel Web de Control

El monitor incluye un servidor web ultraligero integrado (desarrollado con la librería estándar de Python, consumo ~10 MB RAM) accesible en el puerto `9999` (o el puerto configurado):

* **📦 Gestión visual de productos:** Añade, edita, pausa o elimina productos en `config.json` directamente desde tu navegador o móvil sin tocar ficheros, incluyendo el selector de método de AliExpress (`Catálogo`, `URL directa`, `Ambos` o `Desactivado`), filtros de variante/modelo y distintivos visuales en cada tarjeta.
* **📊 Visor de histórico (`historico.csv`):** Consulta todas las observaciones registradas, con buscador en tiempo real, filtros y botones con enlace directo a la oferta.
* **🧠 Visor de estado (`monitor_state.json`):** Revisa qué ofertas están registradas para evitar alertas repetidas, con opción de eliminar alertas individuales o resetear el estado.
* **▶️ Comprobación bajo demanda:** Botón para ejecutar el rastreo manualmente en cualquier momento.
* **💻 Consola de logs en vivo:** Visualiza la salida del monitor en tiempo real.
* **🔒 Autenticación opcional (HTTP Basic Auth):** Protege el acceso al panel configurando `AUTH_USER` y `AUTH_PASSWORD`. Si no se definen, el panel permanece abierto para acceso directo en tu red local.

---

## 🐳 Despliegue con Docker (NAS / Synology / Servidor Local)

El proyecto cuenta con una imagen Docker oficial y precompilada en GitHub Container Registry para arquitecturas **amd64** y **arm64**:
`ghcr.io/antonio-bravo/telegram-price:latest`

### Despliegue con Docker Compose

1. Crea una carpeta en tu servidor o NAS y coloca este archivo `docker-compose.yml`:

```yaml
version: "3.8"

services:
  price-monitor:
    image: ghcr.io/antonio-bravo/telegram-price:latest
    container_name: price-monitor
    restart: unless-stopped
    pull_policy: always
    ports:
      - "9999:9999"
    environment:
      - TELEGRAM_BOT_TOKEN=tu_bot_token_aqui
      - TELEGRAM_CHAT_ID=tu_chat_id_aqui
      - CHECK_INTERVAL_MINUTES=60
      - RUN_ON_STARTUP=true
      - MODO_RESIDENCIAL=true
      - WEB_PORT=9999
      - WEB_ENABLED=true
      - TZ=Europe/Madrid
      # Autenticación opcional para el panel web:
      # - AUTH_USER=admin
      # - AUTH_PASSWORD=tu_password_secreta
    volumes:
      - ./data:/app/data

  # Actualizaciones automáticas del contenedor
  watchtower:
    image: containrrr/watchtower:latest
    container_name: price-monitor-watchtower
    restart: unless-stopped
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    environment:
      - TZ=Europe/Madrid
      - WATCHTOWER_CLEANUP=true
      - WATCHTOWER_SCHEDULE=0 30 6 * * *
```

2. Arranca el servicio:
   ```bash
   docker compose up -d
   ```

3. Accede al panel web desde tu navegador: `http://<IP_DE_TU_NAS>:9999`.

---

## ☁️ Despliegue en la Nube (Render.com / Fly.io / Railway)

En plataformas cloud con almacenamiento efímero (donde los discos se reinician en cada despliegue o reinicio), el monitor cuenta con **sincronización bidireccional automática con GitHub** usando la API REST oficial.

### ¿Cómo funciona la sincronización?
1. **Descarga al iniciar (Pull):** Al encender el contenedor, descarga automáticamente `config.json`, `monitor_state.json` e `historico.csv` desde tu repositorio.
2. **Push tras rastreo:** Al terminar cada comprobación, sube las nuevas ofertas registradas a GitHub con un commit automático (`[skip ci]`).
3. **Push tras cambios web:** Si editas productos o ajustas parámetros desde el panel web, el cambio se sube inmediatamente a GitHub.
4. **Sincronización con tu PC:** Solo necesitas ejecutar `git pull` en tu ordenador para tener todo tu historial y estado actualizados localmente.

### 🔑 Cómo generar el Token en GitHub (Fine-Grained PAT para este repositorio)

Para que el contenedor tenga permisos de lectura y escritura exclusivamente en este repositorio sin comprometer el resto de tu cuenta de GitHub:

1. Entra directamente en: 👉 **[Tokens de GitHub (Fine-grained)](https://github.com/settings/tokens?type=beta)**
   *(O desde GitHub: pulsa en tu foto de perfil → **Settings** → **Developer Settings** → **Personal access tokens** → **Fine-grained tokens**)*.
2. Haz clic en **Generate new token**.
3. Rellena los datos básicos:
   * **Token name:** Ej. `telegram-price-sync`
   * **Expiration:** Selecciona la caducidad deseada (ej. `90 days` o `1 year`).
   * **Resource owner:** Tu usuario de GitHub (`antonio-bravo`).
4. **Acceso al repositorio (Seguridad):**
   * En la sección **Repository access**, selecciona **"Only select repositories"**.
   * En el selector desplegable, busca y marca únicamente: `telegram-price`.
5. **Permisos necesarios:**
   * Despliega la sección **Repository permissions**.
   * Busca la fila **Contents** y cambia el desplegable a **Read and write** (permite leer y hacer commits/push de `config.json`, `historico.csv` y `monitor_state.json`).
   * *(No necesitas activar ningún otro permiso adicional)*.
6. Pulsa el botón verde **Generate token** al final de la página y copia el token generado (empieza por `github_pat_...`).

---

### Despliegue en Render.com (Paso a Paso)

1. **Token de GitHub listo:** Asegúrate de haber generado el token del paso anterior.

2. **Crear Web Service en Render:**
   * Entra en [Render.com](https://render.com) y crea un nuevo **Web Service**.
   * Conecta tu repositorio `antonio-bravo/telegram-price`.
   * Render detectará el `Dockerfile` automáticamente.
   * En la sección **Environment Variables**, añade:

| Variable | Descripción | Ejemplo |
| :--- | :--- | :--- |
| `TELEGRAM_BOT_TOKEN` | Token de tu bot de Telegram | `123456789:ABC...` |
| `TELEGRAM_CHAT_ID` | ID de tu chat o grupo | `-100xxxxxxxxxx` |
| `AUTH_USER` | Usuario para el panel web (opcional) | `admin` |
| `AUTH_PASSWORD` | Contraseña para el panel web (opcional) | `tu_password_segura` |
| `GITHUB_TOKEN` | Token personal de GitHub generado en el paso 1 | `github_pat_...` |
| `GITHUB_REPO` | Tu repositorio en formato `usuario/repo` | `antonio-bravo/telegram-price` |
| `GITHUB_BRANCH` | Rama de trabajo (opcional, por defecto `main`) | `main` |
| `CHECK_INTERVAL_MINUTES` | Frecuencia de rastreo en minutos | `60` |
| `RUN_ON_STARTUP` | Ejecutar al arrancar el contenedor | `true` |

> [!TIP]
> **Compatibilidad total con Render:** El contenedor detecta automáticamente la variable `$PORT` asignada dinámicamente por Render (habitualmente el puerto 10000), garantizando que las comprobaciones de salud (*Health Checks*) pasen inmediatamente.

---

## 📋 Resumen de Variables de Entorno

| Variable | Por defecto | Descripción |
| :--- | :--- | :--- |
| `TELEGRAM_BOT_TOKEN` | *(Vacío)* | Token del bot de Telegram entregado por @BotFather. |
| `TELEGRAM_CHAT_ID` | *(Vacío)* | ID numérico del chat o grupo donde enviar alertas. |
| `AUTH_USER` | *(Vacío)* | Usuario para HTTP Basic Auth en el panel web (dejar vacío para desactivar auth). |
| `AUTH_PASSWORD` | *(Vacío)* | Contraseña para HTTP Basic Auth en el panel web. |
| `GITHUB_TOKEN` | *(Vacío)* | Token de GitHub para sincronización automática en la nube. |
| `GITHUB_REPO` | *(Vacío)* | Repositorio remoto (`usuario/proyecto`) para persistencia. |
| `GITHUB_BRANCH` | `main` | Rama de Git donde se sincronizan los commits. |
| `CHECK_INTERVAL_MINUTES`| `60` | Minutos de espera entre cada rastreo automático. |
| `RUN_ON_STARTUP` | `true` | Si es `true`, ejecuta un rastreo inmediato al iniciar el contenedor. |
| `WEB_ENABLED` | `true` | Habilita o deshabilita el servidor del panel web. |
| `WEB_PORT` / `PORT` | `9999` | Puerto de escucha del panel web (en Render toma `$PORT`). |
| `DATA_DIR` | `/app/data` | Carpeta de persistencia para `config.json`, `historico.csv` y estado. |
| `MODO_RESIDENCIAL` | `true` | Optimiza las peticiones para IPs residenciales/locales. |
| `TZ` | `Europe/Madrid` | Zona horaria del sistema para los logs y registros temporales. |

---

## 🔌 Descubrir APIs internas (`descubrir_api.py`)

El repositorio incluye la utilidad interactiva [`descubrir_api.py`](descubrir_api.py) para inspeccionar qué peticiones **XHR / Fetch (JSON)** realiza por debajo una tienda online al buscar o abrir un producto (especialmente útil en supermercados y tiendas modernas tipo SPA como Consum, Carrefour, Eroski o El Corte Inglés).

### 1. Preparar entorno local (solo la primera vez)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install playwright
playwright install chromium
```

*(Si tienes Google Chrome instalado en el equipo, el script también lo detectará automáticamente como respaldo aunque no descargues Chromium).*

### 2. Ejecutar el analizador

```bash
python3 descubrir_api.py <URL> [palabra_filtro] [archivo_salida.json]
```

**Ejemplos:**
```bash
# Analizar supermercado Eroski filtrando por "bonito"
python3 descubrir_api.py https://supermercado.eroski.es/ bonito eroski_api.json

# Analizar Consum
python3 descubrir_api.py https://tienda.consum.es/ bonito consum_api.json
```

### 3. Qué hace paso a paso
1. Abre una ventana visible de Chrome/Chromium.
2. Navega normalmente por la tienda, busca el producto y entra en su ficha.
3. En la terminal se irán mostrando en tiempo real los endpoints JSON relevantes (los que contienen claves de precio como `price`, `precio`, `pvp`, `offer`, `amount` o tu `palabra_filtro`).
4. Al cerrar la ventana del navegador (o pulsar `Ctrl+C`), guarda el listado y una muestra de cada respuesta en el archivo `.json` indicado (`api_descubierta.json` por defecto).

> [!NOTE]
> Tiendas clásicas con renderizado en servidor (como **Amazon** o **Geizhals**) suelen devolver solo el autocompletado de la barra de búsqueda por XHR y renderizar los precios directamente en el HTML; en esos casos `monitor.py` ya utiliza sus extractores dedicados sobre el HTML. En cambio, en SPAs modernas `monitor.py` intercepta automáticamente las respuestas JSON durante la carga con Playwright.


