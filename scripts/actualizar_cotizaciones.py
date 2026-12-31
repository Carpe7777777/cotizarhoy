#!/usr/bin/env python3
"""Actualiza data/cotizaciones.json desde fuentes oficiales y públicas de Argentina.

Fuentes consultadas (sin claves ni dependencias externas):
- BCRA Estadísticas Cambiarias v1.0 (https://api.bcra.gob.ar)
- Banco de la Nación Argentina (https://www.bna.com.ar/Personas) — Billetes y Divisas
- DolarApi (https://dolarapi.com/v1/...) — dólares, monedas y Ámbito
- ArgentinaDatos (https://api.argentinadatos.com) — histórico dólares, riesgo país, inflación, plazo fijo
- CriptoYa (https://criptoya.com/api/...) — stablecoins (USDT, USDC, DAI) en ARS
- Data912 (https://data912.com/live/...) — bonos soberanos y acciones líderes BYMA
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

socket.setdefaulttimeout(15)

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "cotizaciones.json"

ART_TZ = timezone(timedelta(hours=-3))
HEADERS = {"User-Agent": "CotizarHoy-Updater/1.0 (+https://github.com/Carpe7777777/cotizarhoy)"}
MAX_JUMP_PCT = 15.0
TARJETA_MULTIPLIER = 1.30  # Percepción RG 5617 (30%)

EXCHANGE_NAMES = {
    "fiwind": "Fiwind",
    "lemoncash": "Lemon Cash",
    "belo": "Belo",
    "letsbit": "Let'sBit",
    "ripio": "Ripio",
    "ripioexchange": "Ripio Trade",
    "satoshitango": "SatoshiTango",
    "decrypto": "Decrypto",
    "binance": "Binance",
    "binancep2p": "Binance P2P",
    "bitsoalpha": "Bitso Alpha",
    "tiendacrypto": "TiendaCrypto",
    "cocoscrypto": "Cocos Crypto",
    "cryptomkt": "CryptoMKT",
    "cryptomktpro": "CryptoMKT Pro",
    "bybitp2p": "Bybit P2P",
    "okexp2p": "OKX P2P",
    "nexo": "Nexo",
}

BOND_PAIRS = [
    ("AL30", "AL30D", "Bonar 2030", "Argentina"),
    ("GD30", "GD30D", "Global 2030", "Nueva York"),
    ("AL35", "AL35D", "Bonar 2035", "Argentina"),
    ("GD35", "GD35D", "Global 2035", "Nueva York"),
    ("AE38", "AE38D", "Bonar 2038", "Argentina"),
    ("GD38", "GD38D", "Global 2038", "Nueva York"),
    ("AL41", "AL41D", "Bonar 2041", "Argentina"),
    ("GD41", "GD41D", "Global 2041", "Nueva York"),
]

STOCK_META = {
    "YPFD": ("YPF", "Energía"),
    "GGAL": ("Grupo Financiero Galicia", "Bancos"),
    "PAMP": ("Pampa Energía", "Energía"),
    "BMA": ("Banco Macro", "Bancos"),
    "BBAR": ("BBVA Argentina", "Bancos"),
    "SUPV": ("Grupo Supervielle", "Bancos"),
    "CEPU": ("Central Puerto", "Energía"),
    "TGSU2": ("TGS", "Energía"),
    "TGNO4": ("TGN", "Energía"),
    "EDN": ("Edenor", "Servicios"),
    "TRAN": ("Transener", "Servicios"),
    "TXAR": ("Ternium Argentina", "Industria"),
    "ALUA": ("Aluar", "Industria"),
    "LOMA": ("Loma Negra", "Construcción"),
    "CRES": ("Cresud", "Agro / Real Estate"),
    "BYMA": ("BYMA", "Finanzas"),
    "VALO": ("Grupo Valores", "Finanzas"),
    "COME": ("Soc. Comercial del Plata", "Holding"),
}


def http_get(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_json(url: str, timeout: int = 12) -> Any:
    return json.loads(http_get(url, timeout=timeout))


def parse_ar_number(raw: str) -> float | None:
    s = raw.strip()
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        val = float(s)
        return val if val > 0 else None
    except ValueError:
        return None


def parse_bna_table(html: str, section_id: str) -> dict[str, Any]:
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


def fmt_ar(val: float, dec: int = 2) -> str:
    s = f"{val:,.{dec}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def load_previous() -> dict[str, Any]:
    if DATA_PATH.exists():
        try:
            return json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def fetch_stablecoins() -> tuple[dict[str, list[dict[str, Any]]], bool]:
    out: dict[str, list[dict[str, Any]]] = {}
    any_ok = False
    for coin in ("USDT", "USDC", "DAI"):
        try:
            raw = fetch_json(f"https://criptoya.com/api/{coin.lower()}/ars/100")
            rows: list[dict[str, Any]] = []
            for key, label in EXCHANGE_NAMES.items():
                info = raw.get(key)
                if not isinstance(info, dict):
                    continue
                bid = info.get("totalBid") or info.get("bid")
                ask = info.get("totalAsk") or info.get("ask")
                if not validate_pair(bid, ask):
                    continue
                b = float(bid)
                a = float(ask)
                # Filtrar spreads extremos irreales (>12%)
                if b < 500 or ((a - b) / b) > 0.12:
                    continue
                spread_pct = ((a - b) / b) * 100.0
                rows.append({
                    "exchange": key,
                    "nombre": label,
                    "compra": round(b, 2),
                    "venta": round(a, 2),
                    "spreadPct": round(spread_pct, 2),
                })
            rows.sort(key=lambda r: r["venta"])
            if rows:
                out[coin] = rows
                any_ok = True
        except Exception:
            continue
    return out, any_ok


def main() -> int:
    now_art = datetime.now(ART_TZ)
    prev = load_previous()
    prev_inv = prev.get("inversores", {})
    checks: list[dict[str, str]] = []
    sources_status: dict[str, str] = {}

    # 1. DolarApi dolares
    dolarapi_dolares: list[dict[str, Any]] = []
    try:
        dolarapi_dolares = fetch_json("https://dolarapi.com/v1/dolares")
        sources_status["dolarapi_dolares"] = "ok"
    except Exception as exc:
        sources_status["dolarapi_dolares"] = f"error: {exc}"

    # 2. DolarApi cotizaciones (EUR, BRL, CLP, UYU)
    dolarapi_monedas: dict[str, dict[str, Any]] = {}
    try:
        for row in fetch_json("https://dolarapi.com/v1/cotizaciones"):
            if row.get("moneda"):
                dolarapi_monedas[row["moneda"]] = row
        sources_status["dolarapi_cotizaciones"] = "ok"
    except Exception as exc:
        sources_status["dolarapi_cotizaciones"] = f"error: {exc}"

    # 3. DolarApi Ámbito
    ambito_map: dict[str, dict[str, Any]] = {}
    try:
        for row in fetch_json("https://dolarapi.com/v1/ambito/dolares"):
            if row.get("casa"):
                ambito_map[row["casa"]] = row
        sources_status["ambito"] = "ok"
    except Exception as exc:
        sources_status["ambito"] = f"error: {exc}"

    # 4. BCRA official API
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

    # 5. BNA HTML (billetes & divisas)
    bna_billetes: dict[str, Any] = {"fecha": None, "items": {}}
    bna_divisas: dict[str, Any] = {"fecha": None, "items": {}}
    try:
        html_bna = http_get("https://www.bna.com.ar/Personas")
        bna_billetes = parse_bna_table(html_bna, "billetes")
        bna_divisas = parse_bna_table(html_bna, "divisas")
        sources_status["bna"] = "ok"
    except Exception as exc:
        sources_status["bna"] = f"error: {exc}"

    # 6. ArgentinaDatos history (últimos 90 días)
    cutoff_90 = (now_art - timedelta(days=95)).strftime("%Y-%m-%d")
    hist_by_casa: dict[str, list[tuple[str, float]]] = {}
    try:
        all_hist = fetch_json("https://api.argentinadatos.com/v1/cotizaciones/dolares")
        for row in all_hist:
            fecha = row.get("fecha", "")
            casa = row.get("casa", "")
            venta = row.get("venta")
            if fecha >= cutoff_90 and casa in (
                "oficial", "blue", "bolsa", "contadoconliqui", "mayorista", "cripto", "tarjeta"
            ):
                if isinstance(venta, (int, float)) and venta > 0:
                    hist_by_casa.setdefault(casa, []).append((fecha, float(venta)))
        for casa in hist_by_casa:
            hist_by_casa[casa].sort(key=lambda x: x[0])
            hist_by_casa[casa] = hist_by_casa[casa][-90:]
        sources_status["argentinadatos"] = "ok"
    except Exception as exc:
        sources_status["argentinadatos"] = f"error: {exc}"

    # 7. BCRA history (últimos 90 días)
    bcra_hist: dict[str, list[tuple[str, float]]] = {"USD": [], "EUR": [], "BRL": []}
    fecha_desde = (now_art - timedelta(days=130)).strftime("%Y-%m-%d")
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
            bcra_hist[mon] = pts[-90:]
        except Exception:
            pass

    # 8. CriptoYa stablecoins
    stablecoins, criptoya_ok = fetch_stablecoins()
    if criptoya_ok:
        sources_status["criptoya"] = "ok"
    else:
        stablecoins = prev_inv.get("stablecoins", {})
        sources_status["criptoya"] = "fallback (error al consultar)"

    # 9. Data912 bonos & acciones
    bonos_out: list[dict[str, Any]] = []
    acciones_out: list[dict[str, Any]] = []
    data912_ok = False
    try:
        bonds_raw = fetch_json("https://data912.com/live/arg_bonds")
        bmap = {x["symbol"]: x for x in bonds_raw if x.get("symbol")}
        for sym_ars, sym_usd, nombre, ley in BOND_PAIRS:
            ba = bmap.get(sym_ars)
            bd = bmap.get(sym_usd)
            if not ba or not bd:
                continue
            p_ars = float(ba.get("c") or 0)
            p_usd = float(bd.get("c") or 0)
            if p_ars <= 0 or p_usd <= 0:
                continue
            bonos_out.append({
                "tickerArs": sym_ars,
                "tickerUsd": sym_usd,
                "nombre": nombre,
                "ley": ley,
                "precioArs": round(p_ars, 2),
                "precioUsd": round(p_usd, 2),
                "mepImplicito": round(p_ars / p_usd, 2),
                "varArsPct": round(float(ba.get("pct_change") or 0), 2),
                "varUsdPct": round(float(bd.get("pct_change") or 0), 2),
                "operaciones": int((ba.get("q_op") or 0) + (bd.get("q_op") or 0)),
            })
        data912_ok = len(bonos_out) > 0
    except Exception:
        bonos_out = prev_inv.get("bonos", [])

    try:
        stocks_raw = fetch_json("https://data912.com/live/arg_stocks")
        smap = {x["symbol"]: x for x in stocks_raw if x.get("symbol")}
        for sym, (nombre, sector) in STOCK_META.items():
            s = smap.get(sym)
            if not s:
                continue
            price = float(s.get("c") or 0)
            if price <= 0:
                continue
            acciones_out.append({
                "symbol": sym,
                "nombre": nombre,
                "sector": sector,
                "precioArs": round(price, 2),
                "varPct": round(float(s.get("pct_change") or 0), 2),
                "operaciones": int(s.get("q_op") or 0),
            })
        acciones_out.sort(key=lambda x: x["operaciones"], reverse=True)
        if acciones_out:
            data912_ok = True
    except Exception:
        acciones_out = prev_inv.get("acciones", [])

    sources_status["data912"] = "ok" if data912_ok else "fallback (error al consultar)"

    # 10. Indicadores macro (Riesgo País, Inflación, Plazo Fijo)
    riesgo_pais_hist: list[tuple[str, float]] = []
    riesgo_pais_actual: dict[str, Any] = prev_inv.get("riesgoPais", {})
    inflacion_reciente: list[dict[str, Any]] = prev_inv.get("inflacion", [])
    plazo_fijo_top: list[dict[str, Any]] = prev_inv.get("plazoFijo", [])

    try:
        rp_raw = fetch_json("https://api.argentinadatos.com/v1/finanzas/indices/riesgo-pais")
        rp_raw = [r for r in rp_raw if r.get("fecha") and isinstance(r.get("valor"), (int, float)) and r["valor"] > 0]
        rp_raw.sort(key=lambda r: r["fecha"])
        if rp_raw:
            last_rp = rp_raw[-1]
            prev_rp = rp_raw[-2] if len(rp_raw) >= 2 else last_rp
            riesgo_pais_actual = {
                "valor": round(float(last_rp["valor"]), 0),
                "valorPrevio": round(float(prev_rp["valor"]), 0),
                "diff": round(float(last_rp["valor"]) - float(prev_rp["valor"]), 0),
                "fecha": last_rp["fecha"],
            }
            riesgo_pais_hist = [(r["fecha"], float(r["valor"])) for r in rp_raw[-90:]]
    except Exception:
        pass

    try:
        inf_raw = fetch_json("https://api.argentinadatos.com/v1/finanzas/indices/inflacion")
        inf_raw = [r for r in inf_raw if r.get("fecha") and isinstance(r.get("valor"), (int, float))]
        inf_raw.sort(key=lambda r: r["fecha"])
        inflacion_reciente = [
            {"fecha": r["fecha"], "valor": round(float(r["valor"]), 2)}
            for r in inf_raw[-6:]
        ]
    except Exception:
        pass

    try:
        pf_raw = fetch_json("https://api.argentinadatos.com/v1/finanzas/tasas/plazoFijo")
        pf_items: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for row in pf_raw:
            ent = (row.get("entidad") or "").strip()
            tna = row.get("tnaClientes")
            if not ent or ent.lower() in seen_names or not isinstance(tna, (int, float)) or tna <= 0:
                continue
            seen_names.add(ent.lower())
            tna_pct = tna * 100.0 if tna < 2 else tna
            pf_items.append({
                "entidad": ent.title() if ent.isupper() and len(ent) > 5 else ent,
                "tnaPct": round(tna_pct, 2),
                "mensualPct": round(tna_pct / 12.0, 2),
            })
        pf_items.sort(key=lambda x: x["tnaPct"], reverse=True)
        plazo_fijo_top = pf_items[:8]
    except Exception:
        pass

    # --- Source availability check ---
    ok_sources = sum(1 for v in sources_status.values() if v == "ok")
    total_sources = len(sources_status)
    checks.append({
        "status": "ok" if ok_sources == total_sources else "warn",
        "title": f"Disponibilidad de fuentes ({ok_sources}/{total_sources})",
        "detail": ", ".join(
            f"{k.upper()}: {'OK' if v == 'ok' else 'ALERTA'}"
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
            status_text = f"Ref. BCRA: $ {fmt_ar(bcra_items['USD']['tipoCotizacion'])}"
        elif cid == "tarjeta":
            status_text = "Fórmula Oficial × 1,30"
        elif cid == "contadoconliqui" and cid in ambito_map:
            amb_v = ambito_map[cid].get("venta")
            if amb_v:
                nota += f" Ámbito último cierre: $ {fmt_ar(float(amb_v))}."

        spark_pts = clean_vals[-12:] if clean_vals else [venta]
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
            "serie": spark_pts,
        })

    checks.append({
        "status": "ok" if invalid_pairs == 0 else "warn",
        "title": "Integridad Compra ≤ Venta",
        "detail": "Todas las cotizaciones cumplen compra <= venta y > 0."
        if invalid_pairs == 0
        else f"Se detectaron {invalid_pairs} respuestas inválidas; se conservó el último valor confiable.",
    })

    # --- Monedas (Billetes y Divisas) ---
    bna_b_items = bna_billetes["items"]
    bna_d_items = bna_divisas["items"]
    bna_b_fecha = bna_billetes["fecha"] or now_art.strftime("%d/%m/%Y")
    bna_d_fecha = bna_divisas["fecha"] or now_art.strftime("%d/%m/%Y")

    bcra_usd_serie = [round(v, 2) for _, v in bcra_hist["USD"]]
    bcra_eur_serie = [round(v, 2) for _, v in bcra_hist["EUR"]]
    bcra_brl_serie = [round(v, 2) for _, v in bcra_hist["BRL"]]

    monedas_billetes: list[dict[str, Any]] = []
    for key, code, nombre, serie, extra in [
        ("euro", "EUR", "Euro", bcra_eur_serie[-12:], "Ventanilla minorista Banco Nación. Difiere del valor de divisas."),
        ("real", "BRL", "Real Brasileño", bcra_brl_serie[-12:], "Publicado por BNA cada 100 unidades ('Real *') y normalizado automáticamente ÷ 100."),
        ("dolar u.s.a", "USD", "Dólar Estadounidense", bcra_usd_serie[-12:], "Referencia minorista billete del Banco Nación."),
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
            "detail": f"Detectado 'Real *' cada 100 unidades → normalizado a $ {fmt_ar(r['compra'])} / $ {fmt_ar(r['venta'])}.",
        })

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
            "statusText": f"BCRA ref.: $ {fmt_ar(bcra_items.get('EUR', {}).get('tipoCotizacion', 0))}",
            "nota": "Cotización divisa de BNA / DolarApi.",
            "serie": bcra_eur_serie[-12:] or None,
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
            "statusText": f"BCRA ref.: $ {fmt_ar(bcra_items.get('BRL', {}).get('tipoCotizacion', 0))}",
            "nota": "Cotización oficial de referencia en DolarApi.",
            "serie": bcra_brl_serie[-12:] or None,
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
            diff_msg = "Match exacto con BCRA" if diff < 0.05 else f"Dif. vs BCRA: $ {fmt_ar(diff)}"
            checks.append({
                "status": "ok" if diff < 5 else "warn",
                "title": "Cruce BNA Divisas vs. BCRA",
                "detail": f"BNA Divisas venta: $ {fmt_ar(usd_d['venta'])} vs BCRA oficial: $ {fmt_ar(bcra_usd)}.",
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
            "serie": bcra_usd_serie[-12:] or None,
        })

    # --- Comparativa ---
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

    of_item = next((d for d in dolares_out if d["id"] == "oficial"), None)
    tj_item = next((d for d in dolares_out if d["id"] == "tarjeta"), None)
    if of_item and tj_item:
        expected = round(of_item["venta"] * TARJETA_MULTIPLIER, 2)
        diff = abs(tj_item["venta"] - expected)
        checks.append({
            "status": "ok" if diff < 1.0 else "warn",
            "title": "Fórmula Dólar Tarjeta",
            "detail": f"Oficial venta ($ {fmt_ar(of_item['venta'])}) × 1,30 = $ {fmt_ar(expected)} (informado: $ {fmt_ar(tj_item['venta'])}).",
        })

    if all_outliers:
        first = all_outliers[0]
        checks.append({
            "status": "warn",
            "title": f"Outlier histórico filtrado ({len(all_outliers)} registro/s)",
            "detail": (
                f"En '{first['casa']}' el {first['fecha']} se informó $ {fmt_ar(first['valorReportado'])} "
                f"({first['variacionPct']:+.2f}% vs $ {fmt_ar(first['valorPrevio'])}). La regla ±{MAX_JUMP_PCT:.0f}% lo filtra."
            ),
        })

    if criptoya_ok:
        checks.append({
            "status": "ok",
            "title": "Crypto estables (CriptoYa)",
            "detail": f"USDT ({len(stablecoins.get('USDT', []))} exchanges), USDC ({len(stablecoins.get('USDC', []))}), DAI ({len(stablecoins.get('DAI', []))}) validados con bid ≤ ask.",
        })
    if data912_ok:
        checks.append({
            "status": "ok",
            "title": "Bonos y acciones (Data912)",
            "detail": f"{len(bonos_out)} pares de bonos soberanos y {len(acciones_out)} acciones líderes BYMA actualizados.",
        })

    # --- History payloads (hasta 90 registros alineados por fecha) ---
    ref_dates = [d for d, _ in hist_by_casa.get("oficial", [])]
    ref_labels = [f"{d[-2:]}/{d[5:7]}" for d in ref_dates]
    history_dolares = {
        "labels": ref_labels,
        "dates": ref_dates,
        "unit": "ARS",
        "note": f"Fuente: ArgentinaDatos · {ref_labels[0]} al {ref_labels[-1]}" if ref_labels else "Sin histórico",
        "series": [],
    }
    for cid, label, cvar in [
        ("oficial", "Oficial", "--chart-1"),
        ("blue", "Blue", "--chart-2"),
        ("bolsa", "MEP (Bolsa)", "--chart-3"),
        ("contadoconliqui", "CCL", "--chart-4"),
    ]:
        raw_map = dict(hist_by_casa.get(cid, []))
        aligned_raw = [(d, raw_map.get(d, 0.0)) for d in ref_dates]
        # Rellenar faltantes con el último válido
        last_v = 0.0
        filled_pts: list[tuple[str, float]] = []
        for d, v in aligned_raw:
            if v > 0:
                last_v = v
                filled_pts.append((d, v))
            elif last_v > 0:
                filled_pts.append((d, last_v))
            else:
                filled_pts.append((d, 0.0))
        clean_vals, outs = filter_outlier_series([(d, v) for d, v in filled_pts if v > 0])
        if len(clean_vals) != len(ref_dates):
            clean_vals = [round(v, 2) for _, v in filled_pts]
        entry: dict[str, Any] = {"name": label, "colorVar": cvar, "values": clean_vals}
        if outs:
            entry["rawValues"] = [round(v, 2) for _, v in filled_pts]
        history_dolares["series"].append(entry)

    bcra_dates = [d for d, _ in bcra_hist["USD"]]
    bcra_labels = [f"{d[-2:]}/{d[5:7]}" for d in bcra_dates]
    history_bcra = {
        "labels": bcra_labels,
        "dates": bcra_dates,
        "unit": "ARS",
        "note": f"Fuente: API Oficial BCRA · {bcra_labels[0]} al {bcra_labels[-1]}" if bcra_labels else "Sin histórico BCRA",
        "series": [
            {"name": "USD Oficial", "colorVar": "--chart-1", "values": bcra_usd_serie},
            {"name": "EUR Oficial", "colorVar": "--chart-2", "values": bcra_eur_serie},
        ],
    }

    rp_dates = [d for d, _ in riesgo_pais_hist]
    rp_labels = [f"{d[-2:]}/{d[5:7]}" for d in rp_dates]
    history_riesgo = {
        "labels": rp_labels,
        "dates": rp_dates,
        "unit": "PTS",
        "note": f"Fuente: ArgentinaDatos (EMBI+ JP Morgan) · {rp_labels[0]} al {rp_labels[-1]}" if rp_labels else "Sin histórico Riesgo País",
        "series": [
            {"name": "Riesgo País (pts)", "colorVar": "--chart-3", "values": [round(v, 0) for _, v in riesgo_pais_hist]},
        ],
    }

    # --- Análisis automático de bonos ---
    analisis_bonos: dict[str, Any] = {}
    al30 = next((b for b in bonos_out if b["tickerArs"] == "AL30"), None)
    gd30 = next((b for b in bonos_out if b["tickerArs"] == "GD30"), None)
    if al30 and gd30 and al30["precioUsd"] > 0:
        spread_ny = ((gd30["precioUsd"] / al30["precioUsd"]) - 1.0) * 100.0
        avg_mep = round((al30["mepImplicito"] + gd30["mepImplicito"]) / 2.0, 2)
        most_liquid = max(bonos_out, key=lambda b: b["operaciones"])
        analisis_bonos = {
            "mepAl30": al30["mepImplicito"],
            "mepGd30": gd30["mepImplicito"],
            "mepPromedio": avg_mep,
            "spreadLeyNyPct": round(spread_ny, 2),
            "masLiquido": most_liquid["tickerArs"],
            "masLiquidoOps": most_liquid["operaciones"],
        }

    # Paridades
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
        "historyRiesgo": history_riesgo,
        "inversores": {
            "stablecoins": stablecoins,
            "bonos": bonos_out,
            "analisisBonos": analisis_bonos,
            "acciones": acciones_out,
            "riesgoPais": riesgo_pais_actual,
            "inflacion": inflacion_reciente,
            "plazoFijo": plazo_fijo_top,
        },
        "outliers": all_outliers,
        "mepOutlier": mep_outlier_info,
        "checks": checks,
    }

    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = DATA_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, DATA_PATH)

    print(f"OK: {DATA_PATH} actualizado ({payload['updatedLabel']}) — {ok_sources}/{total_sources} fuentes OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
