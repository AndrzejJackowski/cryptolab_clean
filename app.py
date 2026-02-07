from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from flask import Flask, render_template, request, url_for

BASE_DIR = Path(__file__).resolve().parent

app = Flask(__name__)
app.secret_key = "DEV_ONLY_SECRET"

SUPPORTED_ASSETS = ["BTC", "ETH"]
DEFAULT_ASSET = "BTC"


# =========================
# Helpers
# =========================
def normalize_asset(asset: Optional[str]) -> str:
    if not asset:
        return DEFAULT_ASSET
    a = asset.strip().upper()
    return a if a in SUPPORTED_ASSETS else DEFAULT_ASSET


def read_json(path: Path) -> Dict[str, Any]:
    """
    Windows często zapisuje JSON z BOM -> używamy utf-8-sig.
    """
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def short_dt_utc(s: str) -> str:
    """
    Skrót dla dat z Binance/CSV:
    "2026-02-03 00:00:00+00:00" -> "2026-02-03 00:00"
    "—" -> "—"
    """
    if not s or s == "—":
        return "—"
    parts = s.split(" ")
    if len(parts) >= 2:
        date = parts[0]
        hhmm = parts[1][:5]
        return f"{date} {hhmm}"
    return s


def short_date(s: str) -> str:
    if not s or s == "—":
        return "—"
    return s.split(" ")[0]


def fmt_pct(x: Optional[float]) -> str:
    if x is None:
        return "—"
    return f"{x * 100:.1f}%"


def fmt_num(x: Optional[float]) -> str:
    if x is None:
        return "—"
    return f"{x:.2f}"


# =========================
# Strategy helpers
# =========================
def strategy_id_for_asset(asset: str) -> str:
    return f"{asset.lower()}_ltf"


def load_strategy_meta(sid: str) -> Dict[str, Any]:
    path = BASE_DIR / "static" / "content" / "strategies" / f"{sid}.meta.json"
    return read_json(path)


def load_metrics_descriptions(sid: str) -> Dict[str, str]:
    path = BASE_DIR / "static" / "content" / "strategies" / f"{sid}.metrics_descriptions.json"
    data = read_json(path)
    # upewnijmy się, że to dict[str,str]
    out: Dict[str, str] = {}
    for k, v in (data or {}).items():
        out[str(k)] = str(v)
    return out


# =========================
# KPI CONFIG (kanoniczna lista, bez Calmar)
# =========================
KPI_ORDER = [
    "cagr",
    "total_return",
    "max_drawdown",
    "volatility_ann",
    "sharpe_rf0",
]

KPI_LABELS = {
    "cagr": "CAGR",
    "total_return": "Total Return",
    "max_drawdown": "Max Drawdown",
    "volatility_ann": "Volatility (ann.)",
    "sharpe_rf0": "Sharpe (rf=0)",
}

KPI_FORMAT = {
    "cagr": "pct",
    "total_return": "pct",
    "max_drawdown": "pct",
    "volatility_ann": "pct",
    "sharpe_rf0": "num",
}


def _to_float_or_none(v: Any) -> Optional[float]:
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v)
    except Exception:
        return None


def prepare_kpi_ui(raw_metrics: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """
    UI-ready KPI:
    - Strategy: z payload.metrics
    - Buy&Hold i Delta: placeholder (dojdą z inwestbtc_live)
    """
    out: Dict[str, Dict[str, Any]] = {}

    for key in KPI_ORDER:
        strat_val = _to_float_or_none(raw_metrics.get(key))

        # Placeholdery - dojdą z inwestbtc_live:
        bh_val: Optional[float] = None
        delta_val: Optional[float] = None

        fmt = KPI_FORMAT.get(key, "num")
        fmt_fn = fmt_pct if fmt == "pct" else fmt_num

        out[key] = {
            "label": KPI_LABELS.get(key, key),
            "strategy": strat_val,
            "bh": bh_val,
            "delta": delta_val,
            "display_strategy": fmt_fn(strat_val),
            "display_bh": "—",
            "display_delta": "—",
        }

    return out


# =========================
# ROUTES
# =========================
@app.route("/")
def home():
    asset = normalize_asset(request.args.get("asset"))
    sid = strategy_id_for_asset(asset)

    meta = load_strategy_meta(sid)
    layer1 = meta.get("layer1", {}) if isinstance(meta, dict) else {}

    return render_template(
        "strategy_home.html",
        asset=asset,
        supported_assets=SUPPORTED_ASSETS,
        headline=str(layer1.get("headline", "")),
        body=str(layer1.get("body", "")),
        image_url=url_for("static", filename=f"strategies/{sid}/layer1_static.png"),
        next_url=url_for("strategy_live", asset=asset),
    )


@app.route("/strategy-live")
def strategy_live():
    asset = normalize_asset(request.args.get("asset"))
    sid = strategy_id_for_asset(asset)

    meta = load_strategy_meta(sid)
    layer2 = meta.get("layer2", {}) if isinstance(meta, dict) else {}

    metrics_path = BASE_DIR / "static" / "strategies" / sid / "metrics_layer2.json"
    payload = read_json(metrics_path)

    raw_metrics = payload.get("metrics", {}) if isinstance(payload, dict) else {}
    kpi_ui = prepare_kpi_ui(raw_metrics if isinstance(raw_metrics, dict) else {})

    window_raw = payload.get("window", "—")
    if isinstance(window_raw, str) and "→" in window_raw:
        a, b = [x.strip() for x in window_raw.split("→", 1)]
        window_short = f"{short_date(a)} → {short_date(b)}"
    else:
        window_short = short_date(str(window_raw)) if window_raw else "—"

    meta_info = {
        "updated_utc": short_dt_utc(str(payload.get("updated_utc", "—"))),
        "timeframe": str(payload.get("timeframe", "—")),
        "window": window_short,
    }

    metric_desc = load_metrics_descriptions(sid)

    return render_template(
        "strategy_live.html",
        asset=asset,
        supported_assets=SUPPORTED_ASSETS,
        headline=str(layer2.get("headline", "")),
        body=str(layer2.get("body", "")),
        layer2_img=url_for("static", filename=f"strategies/{sid}/layer2_live_1d.png"),
        back_home_url=url_for("home", asset=asset),
        next_url=url_for("strategy_pythia", asset=asset),
        metrics=kpi_ui,
        metric_desc=metric_desc,
        meta_info=meta_info,
    )


@app.route("/strategy-pythia")
def strategy_pythia():
    asset = normalize_asset(request.args.get("asset"))
    sid = strategy_id_for_asset(asset)

    meta = load_strategy_meta(sid)
    layer3 = meta.get("layer3", {}) if isinstance(meta, dict) else {}

    sig_path = BASE_DIR / "static" / "strategies" / sid / "signal_layer3.json"
    sig = read_json(sig_path)

    signal = str(sig.get("signal", "—")).strip().upper()
    updated = short_dt_utc(str(sig.get("updated_utc", "—")))
    window = str(sig.get("window_days", "—"))

    if signal == "LONG":
        signal_text = f"Być na rynku — long ({asset})"
        signal_color = "#16a34a"
    elif signal == "FLAT":
        signal_text = "Wyjść z rynku — FLAT"
        signal_color = "#dc2626"
    else:
        signal_text = "—"
        signal_color = "rgba(0,0,0,0.60)"

    return render_template(
        "strategy_pythia.html",
        asset=asset,
        supported_assets=SUPPORTED_ASSETS,
        headline=str(layer3.get("headline", "")),
        body=str(layer3.get("body", "")),
        layer3_img=url_for("static", filename=f"strategies/{sid}/layer3_live_short.png"),
        signal_text=signal_text,
        signal_color=signal_color,
        meta_info={"updated": updated, "window": window},
        back_url=url_for("strategy_live", asset=asset),
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
