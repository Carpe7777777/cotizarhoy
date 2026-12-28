#!/usr/bin/env python3
"""Actualiza data/cotizaciones.json desde fuentes oficiales y públicas de Argentina.

Fuentes consultadas (sin claves ni dependencias externas):
- BCRA Estadísticas Cambiarias v1.0 (https://api.bcra.gob.ar)
- Banco de la Nación Argentina (https://www.bna.com.ar/Personas) — Billetes y Divisas
- DolarApi (https://dolarapi.com/v1/...) — dólares, monedas y Ámbito
- ArgentinaDatos (https://api.argentinadatos.com/v1/cotizaciones/dolares) — histórico

Reglas de control de calidad:
- Descarta valores nulos, no numéricos o <= 0.
- Valida compra <= venta.
- Normaliza monedas publicadas cada 100 unidades en BNA ("Real *", etc.) dividiendo por 100.
- Bloquea variaciones diarias > 15% respecto al último dato válido guardado y registra alerta.
- Cruza USD venta de BNA Divisas contra la referencia oficial del BCRA.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "cotizaciones.json"

ART_TZ = timezone(timedelta(hours=-3))
HEADERS = {"User-Agent": "CotizarHoy-Updater/1.0 (+https://github.com)"}
MAX_JUMP_PCT = 15.0
TARJETA_MULTIPLIER = 1.30  # Percepción RG 5617 (30%)


def http_get(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_json(url: str) -> Any:
    return json.loads(http_get(url))


def parse_ar_number(raw: str) -> float | None:
    """Convierte '1.605,00', '1605,00' o '1621.0000' a float."""
    s = raw.strip()
    if not s:
        return None
    if "," in s and "." in s:
        # Formato 1.605,00
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        val = float(s)
        return val if val > 0 else None
    except ValueError:
        return None


def parse_bna_table(html: str, section_id: str) -> dict[str, Any]:
    """Extrae fecha y filas de la tabla id='billetes' o id='divisas' de bna.com.ar/Personas."""
    m = re.search(rf'id="{section_id}".*?</table>', html, re.S)
    if not m:
        raise ValueError(f"No se encontró la tabla '{section_id}' en BNA")
    chunk = m.group(0)
    date_m = re.search(r'class="fechaCot">([^<]+)', chunk)
    fecha = date_m.group(1).strip() if date_m else None

    rows: dict[str, dict[str, Any]] = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", chunk, re.S):
        cols = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c)).strip()
            for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        ]
        if len(cols) < 3:
            continue
        nombre, raw_c, raw_v = cols[0], cols[1], cols[2]
        compra = parse_ar_number(raw_c)
        venta = parse_ar_number(raw_v)
        if compra is None or venta is None:
            continue
        per_100 = "*" in nombre
        if per_100:
            compra /= 100.0
            venta /= 100.0
        key = nombre.lower().replace("*", "").strip()
        rows[key] = {
            "nombreOriginal": nombre,
            "compra": round(compra, 4),
            "venta": round(venta, 4),
            "normalizado100": per_100,
        }
    return {"fecha": fecha, "items": rows}


def iso_to_art_label(iso_str: str | None) -> str:
    if not iso_str:
        return "Sin fecha"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(ART_TZ)
        return dt.strftime("%d/%m/%Y · %H:%M ART")
    except ValueError:
        return iso_str


def validate_pair(compra: Any, venta: Any) -> bool:
    try:
        c = float(compra)
        v = float(venta)
        return c > 0 and v > 0 and c <= v
    except (TypeError, ValueError):
        return False


def filter_outlier_series(raw_points: list[tuple[str, float]]) -> tuple[list[float], list[dict[str, Any]]]:
    """Filtra saltos > MAX_JUMP_PCT respecto al último valor válido."""
    clean: list[float] = []
    outliers: list[dict[str, Any]] = []
    last_valid: float | None = None
    for fecha, val in raw_points:
        if val <= 0:
            continue
        if last_valid is not None:
            jump_pct = ((val - last_valid) / last_valid) * 100.0
            if abs(jump_pct) > MAX_JUMP_PCT:
                outliers.append({
                    "fecha": fecha,
                    "valorReportado": round(val, 2),
                    "valorPrevio": round(last_valid, 2),
                    "variacionPct": round(jump_pct, 2),
                })
                clean.append(round(last_valid, 2))
                continue
        last_valid = val
        clean.append(round(val, 2))
    return clean, outliers


def load_previous() -> dict[str, Any]:
    if DATA_PATH.exists():
        try:
            return json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def main() -> int:
    now_art = datetime.now(ART_TZ)
    prev = load_previous()
    checks: list[dict[str, str]] = []
    sources_status: dict[str, str] = {}

    # 1. Fetch DolarApi dolares
    dolarapi_dolares: list[dict[str, Any]] = []
    try:
        dolarapi_dolares = fetch_json("https://dolarapi.com/v1/dolares")
        sources_status["dolarapi_dolares"] = "ok"
    except Exception as exc:
        sources_status["dolarapi_dolares"] = f"error: {exc}"

    # 2. Fetch DolarApi cotizaciones (EUR, BRL, CLP, UYU)
    dolarapi_monedas: dict[str, dict[str, Any]] = {}
    try:
        for row in fetch_json("https://dolarapi.com/v1/cotizaciones"):
            if row.get("moneda"):
                dolarapi_monedas[row["moneda"]] = row
        sources_status["dolarapi_cotizaciones"] = "ok"
    except Exception as exc:
        sources_status["dolarapi_cotizaciones"] = f"error: {exc}"

    # 3. Fetch DolarApi Ámbito (para cruce adicional)
    ambito_map: dict[str, dict[str, Any]] = {}
    try:
        for row in fetch_json("https://dolarapi.com/v1/ambito/dolares"):
            if row.get("casa"):
                ambito_map[row["casa"]] = row
        sources_status["ambito"] = "ok"
    except Exception as exc:
        sources_status["ambito"] = f"error: {exc}"

    # 4. Fetch BCRA official API
    bcra_fecha: str | None = None
    bcra_items: dict[str, dict[str, Any]] = {}
    try:
        bcra_raw = fetch_json("https://api.bcra.gob.ar/estadisticascambiarias/v1.0/Cotizaciones")
        results = bcra_raw.get("results", {})
        bcra_fecha = results.get("fecha")
        for row in results.get("detalle", []):
            code = row.get("codigoMoneda")
            if code in ("USD", "EUR", "BRL"):
                bcra_items[code] = {
                    "tipoCotizacion": float(row.get("tipoCotizacion") or 0),
                    "tipoPase": float(row.get("tipoPase") or 0),
                }
        sources_status["bcra"] = "ok"
    except Exception as exc:
        sources_status["bcra"] = f"error: {exc}"

    # 5. Fetch BNA HTML (billetes & divisas)
    bna_billetes: dict[str, Any] = {"fecha": None, "items": {}}
    bna_divisas: dict[str, Any] = {"fecha": None, "items": {}}
    try:
        html_bna = http_get("https://www.bna.com.ar/Personas")
        bna_billetes = parse_bna_table(html_bna, "billetes")
        bna_divisas = parse_bna_table(html_bna, "divisas")
        sources_status["bna"] = "ok"
    except Exception as exc:
        sources_status["bna"] = f"error: {exc}"

    # 6. Fetch ArgentinaDatos history (last 30 days, show last 10 days)
    cutoff = (now_art - timedelta(days=35)).strftime("%Y-%m-%d")
    hist_by_casa: dict[str, list[tuple[str, float]]] = {}
    try:
        all_hist = fetch_json("https://api.argentinadatos.com/v1/cotizaciones/dolares")
        for row in all_hist:
            fecha = row.get("fecha", "")
            casa = row.get("casa", "")
            venta = row.get("venta")
            if fecha >= cutoff and casa in (
                "oficial",
                "blue",
                "bolsa",
                "contadoconliqui",
                "mayorista",
                "cripto",
                "tarjeta",
            ):
                if isinstance(venta, (int, float)) and venta > 0:
                    hist_by_casa.setdefault(casa, []).append((fecha, float(venta)))
        for casa in hist_by_casa:
            hist_by_casa[casa].sort(key=lambda x: x[0])
            hist_by_casa[casa] = hist_by_casa[casa][-10:]
        sources_status["argentinadatos"] = "ok"
    except Exception as exc:
        sources_status["argentinadatos"] = f"error: {exc}"

    # 7. Fetch BCRA history (last 10 business days)
    bcra_hist: dict[str, list[tuple[str, float]]] = {"USD": [], "EUR": [], "BRL": []}
    fecha_desde = (now_art - timedelta(days=30)).strftime("%Y-%m-%d")
    fecha_hasta = now_art.strftime("%Y-%m-%d")
    for mon in ("USD", "EUR", "BRL"):
        try:
            url = (
                f"https://api.bcra.gob.ar/estadisticascambiarias/v1.0/Cotizaciones/{mon}"
                f"?fechadesde={fecha_desde}&fechahasta={fecha_hasta}"
            )
            res = fetch_json(url).get("results", [])
            pts = [
                (r["fecha"], float(r["detalle"][0]["tipoCotizacion"]))
                for r in res
                if r.get("detalle") and float(r["detalle"][0].get("tipoCotizacion") or 0) > 0
            ]
            pts.sort(key=lambda x: x[0])
            bcra_hist[mon] = pts[-10:]
        except Exception:
            pass

    # --- Source availability check ---
    ok_sources = sum(1 for v in sources_status.values() if v == "ok")
    total_sources = len(sources_status)
    checks.append({
        "status": "ok" if ok_sources == total_sources else "warn",
        "title": f"Disponibilidad de fuentes ({ok_sources}/{total_sources})",
        "detail": ", ".join(
            f"{k.upper()}: {'OK' if v == 'ok' else 'ERROR'}"
            for k, v in sources_status.items()
        ),
    })

    # --- Build dolares with validation & fallback ---
    prev_dolares_map = {d["id"]: d for d in prev.get("dolares", [])}
    meta_dolares = {
        "oficial": ("Dólar Oficial", "oficial", "BNA Billetes · Minorista", "BNA + DolarApi",
                    "Valor de pizarra minorista del Banco de la Nación Argentina. Base para dólar tarjeta y brecha."),
        "blue": ("Dólar Blue", "mercado", "Mercado informal", "DolarApi / Ámbito",
                 "Cotización de referencia del mercado paralelo, cruzada con Ámbito Financiero."),
        "bolsa": ("Dólar Bolsa (MEP)", "mercado", "Mercado bursátil", "DolarApi / Ámbito",
                  "Precio implícito por compra y venta de bonos locales."),
        "contadoconliqui": ("Contado con Liqui (CCL)", "mercado", "Dólar cable / exterior", "DolarApi",
                            "Cotización bursátil utilizada para girar divisas al exterior."),
        "mayorista": ("Dólar Mayorista", "oficial", "Comercio exterior / BCRA", "DolarApi / BCRA",
                      "Tipo de cambio entre bancos y empresas."),
        "tarjeta": ("Dólar Tarjeta", "oficial", "Oficial + 30% recargo", "Calculado sobre Oficial",
                    "Se calcula aplicando el 30% de percepción RG 5617 sobre el oficial venta."),
        "cripto": ("Dólar Cripto", "mercado", "Stablecoins (USDT/USDC)", "DolarApi",
                   "Referencia basada en stablecoins dolarizadas; opera 24/7."),
    }

    dolares_out: list[dict[str, Any]] = []
    invalid_pairs = 0
    all_outliers: list[dict[str, Any]] = []
    mep_outlier_info: dict[str, Any] | None = None

    dolarapi_map = {r["casa"]: r for r in dolarapi_dolares if r.get("casa")}
    ordered_ids = ["oficial", "blue", "bolsa", "contadoconliqui", "mayorista", "tarjeta", "cripto"]

    for cid in ordered_ids:
        nombre, cat, tag, fuente, nota = meta_dolares[cid]
        raw = dolarapi_map.get(cid)
        prev_item = prev_dolares_map.get(cid)

        # Prefer BNA billetes directly for oficial if available
        bna_usd = bna_billetes["items"].get("dolar u.s.a")
        compra = None
        venta = None
        fecha_label = None
        if cid == "oficial" and bna_usd and validate_pair(bna_usd["compra"], bna_usd["venta"]):
            compra = round(bna_usd["compra"], 2)
            venta = round(bna_usd["venta"], 2)
            fecha_label = bna_billetes["fecha"] or iso_to_art_label(raw.get("fechaActualizacion") if raw else None)
        elif raw and validate_pair(raw.get("compra"), raw.get("venta")):
            compra = round(float(raw["compra"]), 2)
            venta = round(float(raw["venta"]), 2)
            fecha_label = iso_to_art_label(raw.get("fechaActualizacion"))
        else:
            invalid_pairs += 1
            if prev_item:
                compra = prev_item["compra"]
                venta = prev_item["venta"]
                fecha_label = f"{prev_item['fecha']} (retenido)"

        if compra is None or venta is None:
            continue

        # Sanity jump check vs previous saved value
        status = "ok"
        status_text = "Verificado"
        if prev_item and prev_item.get("venta", 0) > 0:
            jump = ((venta - prev_item["venta"]) / prev_item["venta"]) * 100.0
            if abs(jump) > MAX_JUMP_PCT:
                status = "warn"
                status_text = f"Salto {jump:+.1f}% retenido"
                compra = prev_item["compra"]
                venta = prev_item["venta"]
                fecha_label = f"{prev_item['fecha']} (retenido)"

        # Clean series from ArgentinaDatos
        raw_pts = hist_by_casa.get(cid, [])
        clean_vals, outliers = filter_outlier_series(raw_pts)
        if outliers:
            for o in outliers:
                o["casa"] = cid
                all_outliers.append(o)
            if cid == "bolsa":
                status = "warn"
                mep_outlier_info = outliers[0]
                status_text = f"Pico filtrado el {outliers[0]['fecha'][-2:]}/{outliers[0]['fecha'][5:7]}"

        if cid == "oficial" and status == "ok" and bna_usd:
            status_text = "Verificado con BNA"
        elif cid == "mayorista" and "USD" in bcra_items:
            status_text = f"Ref. BCRA: $ {bcra_items['USD']['tipoCotizacion']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        elif cid == "tarjeta":
            status_text = "Fórmula Oficial × 1,30"
        elif cid == "contadoconliqui" and cid in ambito_map:
            amb_v = ambito_map[cid].get("venta")
            if amb_v:
                nota += f" Ámbito último cierre: $ {amb_v:,.2f}."

        dolares_out.append({
            "id": cid,
            "nombre": nombre,
            "categoria": cat,
            "tag": tag,
            "compra": compra,
            "venta": venta,
            "fecha": fecha_label or now_art.strftime("%d/%m/%Y · %H:%M ART"),
            "fuente": fuente,
            "status": status,
            "statusText": status_text,
            "nota": nota,
            "serie": clean_vals if clean_vals else [venta],
            "serieRaw": [round(v, 2) for _, v in raw_pts] if raw_pts else [venta],
            "serieFechas": [f"{d[-2:]}/{d[5:7]}" for d, _ in raw_pts] if raw_pts else [now_art.strftime("%d/%m")],
        })

    checks.append({
        "status": "ok" if invalid_pairs == 0 else "warn",
        "title": "Integridad Compra ≤ Venta",
        "detail": "Todas las cotizaciones cumplen compra <= venta y > 0."
        if invalid_pairs == 0
        else f"Se detectaron {invalid_pairs} respuestas inválidas; se conservó el último valor confiable.",
    })

    # --- Build monedas (Billetes y Divisas) ---
    bna_b_items = bna_billetes["items"]
    bna_d_items = bna_divisas["items"]
    bna_b_fecha = bna_billetes["fecha"] or now_art.strftime("%d/%m/%Y")
    bna_d_fecha = bna_divisas["fecha"] or now_art.strftime("%d/%m/%Y")

    bcra_usd_serie = [round(v, 2) for _, v in bcra_hist["USD"]]
    bcra_eur_serie = [round(v, 2) for _, v in bcra_hist["EUR"]]
    bcra_brl_serie = [round(v, 2) for _, v in bcra_hist["BRL"]]

    monedas_billetes: list[dict[str, Any]] = []
    for key, code, nombre, serie, extra in [
        ("euro", "EUR", "Euro", bcra_eur_serie, "Ventanilla minorista Banco Nación. Difiere del valor de divisas."),
        ("real", "BRL", "Real Brasileño", bcra_brl_serie, "Publicado por BNA cada 100 unidades ('Real *') y normalizado automáticamente ÷ 100."),
        ("dolar u.s.a", "USD", "Dólar Estadounidense", bcra_usd_serie, "Referencia minorista billete del Banco Nación."),
    ]:
        row = bna_b_items.get(key)
        if row:
            monedas_billetes.append({
                "id": f"{code.lower()}-billete",
                "codigo": code,
                "nombre": nombre,
                "tag": "BNA Billetes · Normalizado ÷ 100" if row["normalizado100"] else "BNA Billetes · Minorista",
                "compra": round(row["compra"], 2),
                "venta": round(row["venta"], 2),
                "fecha": bna_b_fecha,
                "fuente": "bna.com.ar/Personas",
                "status": "ok",
                "statusText": "Factor ×100 corregido" if row["normalizado100"] else "Pizarra oficial directa",
                "nota": extra,
                "serie": serie or None,
            })

    if "real" in bna_b_items and bna_b_items["real"]["normalizado100"]:
        r = bna_b_items["real"]
        checks.append({
            "status": "ok",
            "title": "Normalización de Real en BNA",
            "detail": f"Detectado 'Real *' cada 100 unidades → normalizado a $ {r['compra']:.2f} / $ {r['venta']:.2f}.",
        })

    # Divisas
    monedas_divisas: list[dict[str, Any]] = []
    eur_d = bna_d_items.get("euro") or dolarapi_monedas.get("EUR")
    if eur_d:
        monedas_divisas.append({
            "id": "eur-divisa",
            "codigo": "EUR",
            "nombre": "Euro",
            "tag": "Divisas · Transferencias / BCRA",
            "compra": round(float(eur_d["compra"]), 2),
            "venta": round(float(eur_d["venta"]), 2),
            "fecha": bna_d_fecha,
            "fuente": "BNA Divisas + DolarApi",
            "status": "ok",
            "statusText": f"BCRA ref.: $ {bcra_items.get('EUR', {}).get('tipoCotizacion', 0):.2f}".replace(".", ","),
            "nota": "Cotización divisa de BNA / DolarApi.",
            "serie": bcra_eur_serie or None,
        })

    brl_d = dolarapi_monedas.get("BRL")
    if brl_d:
        monedas_divisas.append({
            "id": "brl-divisa",
            "codigo": "BRL",
            "nombre": "Real Brasileño",
            "tag": "Divisas · Oficial / BCRA",
            "compra": round(float(brl_d["compra"]), 2),
            "venta": round(float(brl_d["venta"]), 2),
            "fecha": iso_to_art_label(brl_d.get("fechaActualizacion")),
            "fuente": "DolarApi / BCRA",
            "status": "ok",
            "statusText": f"BCRA ref.: $ {bcra_items.get('BRL', {}).get('tipoCotizacion', 0):.2f}".replace(".", ","),
            "nota": "Cotización oficial de referencia en DolarApi.",
            "serie": bcra_brl_serie or None,
        })

    gbp_d = bna_d_items.get("libra esterlina")
    if gbp_d:
        monedas_divisas.append({
            "id": "gbp-divisa",
            "codigo": "GBP",
            "nombre": "Libra Esterlina",
            "tag": "BNA Divisas",
            "compra": round(float(gbp_d["compra"]), 2),
            "venta": round(float(gbp_d["venta"]), 2),
            "fecha": bna_d_fecha,
            "fuente": "bna.com.ar/Personas",
            "status": "ok",
            "statusText": "Pizarra divisas directa",
            "nota": "Publicada directamente en la tabla Divisas de Banco Nación.",
            "serie": None,
        })

    for code, nombre in [("CLP", "Peso Chileno"), ("UYU", "Peso Uruguayo")]:
        m = dolarapi_monedas.get(code)
        if m:
            monedas_divisas.append({
                "id": f"{code.lower()}-divisa",
                "codigo": code,
                "nombre": nombre,
                "tag": "Oficial regional",
                "compra": round(float(m["compra"]), 4),
                "venta": round(float(m["venta"]), 4),
                "fecha": iso_to_art_label(m.get("fechaActualizacion")),
                "fuente": "DolarApi",
                "status": "ok",
                "statusText": f"Por 1 {code}",
                "nota": f"Valor expresado por unidad (1 {code} en pesos argentinos).",
                "serie": None,
            })

    usd_d = bna_d_items.get("dolar u.s.a")
    if usd_d:
        bcra_usd = bcra_items.get("USD", {}).get("tipoCotizacion")
        diff_msg = "Verificado"
        if bcra_usd:
            diff = abs(usd_d["venta"] - bcra_usd)
            diff_msg = "Match exacto con BCRA" if diff < 0.05 else f"Dif. vs BCRA: $ {diff:.2f}"
            checks.append({
                "status": "ok" if diff < 5 else "warn",
                "title": "Cruce BNA Divisas vs. BCRA",
                "detail": f"BNA Divisas venta: $ {usd_d['venta']:.2f} vs BCRA oficial: $ {bcra_usd:.2f}.",
            })
        monedas_divisas.append({
            "id": "usd-divisa",
            "codigo": "USD",
            "nombre": "Dólar Divisa",
            "tag": "BNA Divisas · BCRA",
            "compra": round(float(usd_d["compra"]), 2),
            "venta": round(float(usd_d["venta"]), 2),
            "fecha": bna_d_fecha,
            "fuente": "BNA Divisas + BCRA",
            "status": "ok",
            "statusText": diff_msg,
            "nota": "Cotización mayorista/divisa de Banco Nación cruzada contra el BCRA.",
            "serie": bcra_usd_serie or None,
        })

    # --- Comparativa table ---
    comparativa: list[dict[str, Any]] = []
    def add_comp(moneda: str, fuente: str, mod: str, compra: float | None, venta: float | None, fecha: str | None) -> None:
        if venta is not None:
            comparativa.append({
                "moneda": moneda,
                "fuente": fuente,
                "mod": mod,
                "compra": round(compra, 2) if compra is not None else None,
                "venta": round(venta, 2),
                "fecha": fecha or now_art.strftime("%d/%m/%Y"),
            })

    if "dolar u.s.a" in bna_b_items:
        r = bna_b_items["dolar u.s.a"]
        add_comp("Dólar (USD)", "BNA (bna.com.ar)", "Billetes", r["compra"], r["venta"], bna_b_fecha)
    if "oficial" in dolarapi_map:
        r = dolarapi_map["oficial"]
        add_comp("Dólar (USD)", "DolarApi (/v1/dolares)", "Oficial", float(r["compra"]), float(r["venta"]), iso_to_art_label(r.get("fechaActualizacion")))
    if "oficial" in ambito_map:
        r = ambito_map["oficial"]
        add_comp("Dólar (USD)", "Ámbito (vía DolarApi)", "Oficial", float(r["compra"]), float(r["venta"]), iso_to_art_label(r.get("fechaActualizacion")))
    if "dolar u.s.a" in bna_d_items:
        r = bna_d_items["dolar u.s.a"]
        add_comp("Dólar (USD)", "BNA (bna.com.ar)", "Divisas", r["compra"], r["venta"], bna_d_fecha)
    if "USD" in bcra_items:
        add_comp("Dólar (USD)", "BCRA (API oficial)", "Referencia", None, bcra_items["USD"]["tipoCotizacion"], bcra_fecha)

    if "euro" in bna_b_items:
        r = bna_b_items["euro"]
        add_comp("Euro (EUR)", "BNA (bna.com.ar)", "Billetes", r["compra"], r["venta"], bna_b_fecha)
    if "euro" in bna_d_items:
        r = bna_d_items["euro"]
        add_comp("Euro (EUR)", "BNA (bna.com.ar)", "Divisas", r["compra"], r["venta"], bna_d_fecha)
    if "EUR" in dolarapi_monedas:
        r = dolarapi_monedas["EUR"]
        add_comp("Euro (EUR)", "DolarApi (/v1/cotizaciones)", "Divisas", float(r["compra"]), float(r["venta"]), iso_to_art_label(r.get("fechaActualizacion")))
    if "EUR" in bcra_items:
        add_comp("Euro (EUR)", "BCRA (API oficial)", "Referencia", None, bcra_items["EUR"]["tipoCotizacion"], bcra_fecha)

    if "real" in bna_b_items:
        r = bna_b_items["real"]
        add_comp("Real (BRL)", "BNA (÷ 100)", "Billetes", r["compra"], r["venta"], bna_b_fecha)
    if "BRL" in dolarapi_monedas:
        r = dolarapi_monedas["BRL"]
        add_comp("Real (BRL)", "DolarApi (/v1/cotizaciones)", "Divisas", float(r["compra"]), float(r["venta"]), iso_to_art_label(r.get("fechaActualizacion")))
    if "BRL" in bcra_items:
        add_comp("Real (BRL)", "BCRA (API oficial)", "Referencia", None, bcra_items["BRL"]["tipoCotizacion"], bcra_fecha)

    # Check Tarjeta formula
    of_item = next((d for d in dolares_out if d["id"] == "oficial"), None)
    tj_item = next((d for d in dolares_out if d["id"] == "tarjeta"), None)
    if of_item and tj_item:
        expected = round(of_item["venta"] * TARJETA_MULTIPLIER, 2)
        diff = abs(tj_item["venta"] - expected)
        checks.append({
            "status": "ok" if diff < 1.0 else "warn",
            "title": "Fórmula Dólar Tarjeta",
            "detail": f"Oficial venta ($ {of_item['venta']:.2f}) × 1,30 = $ {expected:.2f} (informado: $ {tj_item['venta']:.2f}).",
        })

    if all_outliers:
        first = all_outliers[0]
        checks.append({
            "status": "warn",
            "title": f"Outlier histórico filtrado ({len(all_outliers)} registro/s)",
            "detail": (
                f"En '{first['casa']}' el {first['fecha']} se informó $ {first['valorReportado']:.2f} "
                f"({first['variacionPct']:+.2f}% vs $ {first['valorPrevio']:.2f}). La regla ±{MAX_JUMP_PCT:.0f}% lo filtra."
            ),
        })

    # History payloads
    ref_labels = [f"{d[-2:]}/{d[5:7]}" for d, _ in hist_by_casa.get("oficial", [])]
    history_dolares = {
        "labels": ref_labels,
        "note": f"Fuente: ArgentinaDatos · {ref_labels[0]} al {ref_labels[-1]}" if ref_labels else "Sin histórico",
        "series": [],
    }
    for cid, label, cvar in [
        ("oficial", "Oficial", "--chart-1"),
        ("blue", "Blue", "--chart-2"),
        ("bolsa", "MEP (Bolsa)", "--chart-3"),
        ("contadoconliqui", "CCL", "--chart-4"),
    ]:
        raw_pts = hist_by_casa.get(cid, [])
        clean_vals, outs = filter_outlier_series(raw_pts)
        entry: dict[str, Any] = {"name": label, "colorVar": cvar, "values": clean_vals}
        if outs:
            entry["rawValues"] = [round(v, 2) for _, v in raw_pts]
        history_dolares["series"].append(entry)

    bcra_labels = [f"{d[-2:]}/{d[5:7]}" for d, _ in bcra_hist["USD"]]
    history_bcra = {
        "labels": bcra_labels,
        "note": f"Fuente: API Oficial BCRA · {bcra_labels[0]} al {bcra_labels[-1]}" if bcra_labels else "Sin histórico BCRA",
        "series": [
            {"name": "USD Oficial", "colorVar": "--chart-1", "values": bcra_usd_serie},
            {"name": "EUR Oficial", "colorVar": "--chart-2", "values": bcra_eur_serie},
            {"name": "BRL Oficial", "hidden": True, "colorVar": "--chart-3", "values": bcra_brl_serie},
        ],
    }

    # Paridades para conversor y Cómo pagar
    bcra_usd_val = bcra_items.get("USD", {}).get("tipoCotizacion") or (of_item["venta"] if of_item else 1630.0)
    clp_ars = float(dolarapi_monedas.get("CLP", {}).get("venta") or 1.6058)
    uyu_ars = float(dolarapi_monedas.get("UYU", {}).get("venta") or 39.2396)
    eur_pase = bcra_items.get("EUR", {}).get("tipoPase") or 1.0712
    brl_pase = bcra_items.get("BRL", {}).get("tipoPase") or 0.177057

    payload = {
        "updatedAt": now_art.isoformat(),
        "updatedLabel": now_art.strftime("%d/%m/%Y · %H:%M hs ART"),
        "cierreOficial": bcra_fecha or bna_b_fecha,
        "sourcesStatus": sources_status,
        "paridades": {
            "usdPerUnit": {
                "USD": 1.0,
                "EUR": round(eur_pase, 6),
                "BRL": round(brl_pase, 6),
            },
            "unitsPerUsd": {
                "USD": 1.0,
                "BRL": round(1.0 / brl_pase, 4) if brl_pase > 0 else 5.65,
                "EUR": round(1.0 / eur_pase, 4) if eur_pase > 0 else 0.93,
                "CLP": round(bcra_usd_val / clp_ars, 2) if clp_ars > 0 else 1015.0,
                "UYU": round(bcra_usd_val / uyu_ars, 2) if uyu_ars > 0 else 41.5,
            },
        },
        "dolares": dolares_out,
        "monedasBilletes": monedas_billetes,
        "monedasDivisas": monedas_divisas,
        "comparativa": comparativa,
        "historyDolares": history_dolares,
        "historyBcra": history_bcra,
        "outliers": all_outliers,
        "mepOutlier": mep_outlier_info,
        "checks": checks,
    }

    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Write atomically
    tmp_path = DATA_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, DATA_PATH)

    print(f"OK: {DATA_PATH} actualizado ({payload['updatedLabel']}) — {ok_sources}/{total_sources} fuentes OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
