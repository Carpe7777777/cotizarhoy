# CotizarHoy

Tablero público de cotizaciones de monedas en Argentina con actualización automática **3 veces por día hábil**, validaciones de calidad y comparador de medios de pago por país.

## Horarios de actualización automática (ART · UTC−3)

Ejecutados gratis mediante **GitHub Actions** (`.github/workflows/actualizar.yml`) de lunes a viernes:

- **10:30 hs ART** (`13:30 UTC`) — Apertura de mercado
- **14:00 hs ART** (`17:00 UTC`) — Mediodía
- **17:30 hs ART** (`20:30 UTC`) — Cierre de mercado

También puede ejecutarse manualmente desde la pestaña **Actions → Actualizar cotizaciones → Run workflow**.

## Fuentes consultadas (sin claves ni registro)

1. **BCRA** — API pública de Estadísticas Cambiarias v1.0 (`api.bcra.gob.ar`)
2. **Banco Nación** — Pizarra Billetes y Divisas (`bna.com.ar/Personas`)
3. **DolarApi** — Dólares, monedas y referencia Ámbito (`dolarapi.com`)
4. **ArgentinaDatos** — Series históricas, Riesgo País, inflación y plazos fijos (`api.argentinadatos.com`)
5. **CriptoYa** — Crypto estables `USDT`, `USDC` y `DAI` netas en ARS (`criptoya.com`)
6. **Data912** — Bonos soberanos y acciones líderes BYMA (`data912.com`)

## Controles de calidad incluidos

- Normalización automática de monedas expresadas cada 100 unidades en Banco Nación (`Real * ÷ 100`).
- Separación explícita entre **Billetes** (minorista) y **Divisas** (mayorista / transferencias).
- Verificación `compra <= venta` y valores positivos.
- Cruce de `USD Divisa (BNA)` contra la referencia oficial del `BCRA`.
- Filtro de saltos mayores a **±15%** (retiene el último valor válido y genera alerta).

## Publicación gratis con GitHub Pages

1. Subí este proyecto a un repositorio en GitHub.
2. En el repositorio, ir a **Settings → Pages**.
3. En **Source**, elegir **Deploy from a branch**, rama `main` y carpeta `/ (root)`.
4. En 1 minuto queda online en `https://<tu-usuario>.github.io/<repo>/`.

*(Si más adelante registrás `cotizarhoy.com`, podés conectarlo gratis en **Custom domain** dentro de GitHub Pages).*

## Estructura

- `index.html` — Web responsive (Vanilla HTML/CSS/JS, modo claro/oscuro, sin dependencias externas).
- `data/cotizaciones.json` — Datos publicados que consume la web.
- `scripts/actualizar_cotizaciones.py` — Script actualizador en Python (solo librería estándar).
- `.github/workflows/actualizar.yml` — Programación automática en GitHub Actions.

---

> Valores informativos y de referencia. No constituyen asesoramiento financiero.
