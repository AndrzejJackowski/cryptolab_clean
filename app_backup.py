from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from flask import Flask, render_template, request, url_for

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

app = Flask(__name__)
app.secret_key = "DEV_ONLY_SECRET"

SUPPORTED_ASSETS = ["BTC", "ETH"]
DEFAULT_ASSET = "BTC"


def normalize_asset(asset: Optional[str]) -> str:
    if not asset:
        return DEFAULT_ASSET
    a = asset.strip().upper()
    return a if a in SUPPORTED_ASSETS else DEFAULT_ASSET


def read_json_if_exists(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# =========================
# STRATEGY helpers
# =========================
def strategy_id_for_asset(asset: str) -> str:
    # BTC -> btc_ltf, ETH -> eth_ltf
    a = normalize_asset(asset).lower()
    return f"{a}_ltf"


def load_strategy_content(strategy_id: str) -> Dict[str, Any]:
    """
    Ładuje STAŁE treści strategii z AdminTeksty:
    cryptolab_clean/static/content/strategies/<sid>.meta.json
    """
    path = BASE_DIR / "static" / "content" / "strategies" / f"{strategy_id}.meta.json"
    if not path.exists():
        print("❌ META NOT FOUND:", path)
        return {"strategy_id": strategy_id, "layer1": {}, "layer2": {}, "layer3": {}}

    print("✅ META LOADED:", path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("strategy_id", strategy_id)
        data.setdefault("layer1", {})
        data.setdefault("layer2", {})
        data.setdefault("layer3", {})
        return data
    except Exception as e:
        print("❌ META READ ERROR:", e)
        return {"strategy_id": strategy_id, "layer1": {}, "layer2": {}, "layer3": {}}


def pick_strategy_image(strategy_id: str, filename: str) -> str:
    rel = f"strategies/{strategy_id}/{filename}"
    return url_for("static", filename=rel)


# =========================
# HOME (Warstwa 1)
# =========================
@app.route("/")
def home():
    asset = normalize_asset(request.args.get("asset"))
    sid = strategy_id_for_asset(asset)

    strategy = load_strategy_content(sid)
    layer1_img = pick_strategy_image(sid, "layer1_static.png")

    layer1 = strategy.get("layer1") or {}
    layer1_headline = (layer1.get("headline") or "").strip() or f"Strategia {asset}-LTF"
    layer1_body = (layer1.get("body") or "").strip() or "—"

    return render_template(
        "strategy_home.html",
        asset=asset,
        supported_assets=SUPPORTED_ASSETS,
        strategy_id=sid,
        layer1_img=layer1_img,
        layer1_headline=layer1_headline,
        layer1_body=layer1_body,
        live_url=url_for("strategy_live", asset=asset),
    )


# =========================
# WARSTWA 2 — Strategy Live
# =========================
@app.route("/strategy-live")
def strategy_live():
    asset = normalize_asset(request.args.get("asset"))
    sid = strategy_id_for_asset(asset)

    strategy = load_strategy_content(sid)
    layer2_img = pick_strategy_image(sid, "layer2_live_1d.png")

    layer2 = strategy.get("layer2") or {}
    headline = (layer2.get("headline") or "").strip() or "Warstwa 2 — Live (1D)"
    body = (layer2.get("body") or "").strip() or "—"

    # Metryki (ZMIENNE) z inwestbtc_live:
    # payload: {updated_utc,timeframe,window,metrics:{...}}
    metrics_path = BASE_DIR / "static" / "strategies" / sid / "metrics_layer2.json"
    payload = read_json_if_exists(metrics_path) or {}

    meta_info = {
        "updated_utc": str(payload.get("updated_utc", "—")),
        "timeframe": str(payload.get("timeframe", "—")),
        "window": str(payload.get("window", "—")),
    }

    raw_metrics = payload.get("metrics")
    if not isinstance(raw_metrics, dict):
        raw_metrics = {}

    # Opisy metryk (STAŁE) z AdminTeksty
    desc_path = BASE_DIR / "static" / "content" / "strategies" / f"{sid}.metrics_descriptions.json"
    metric_desc = read_json_if_exists(desc_path) or {}
    if not isinstance(metric_desc, dict):
        metric_desc = {}

    def fmt(key: str, v: Any) -> str:
        try:
            x = float(v)
        except Exception:
            return str(v)

        k = (key or "").lower()
        if k in {"total_return", "cagr", "volatility_ann"}:
            return f"{x * 100:.1f}%"
        if k in {"max_drawdown"}:
            return f"{x * 100:.1f}%"
        return f"{x:.2f}"

    preferred_order = [
        "total_return",
        "cagr",
        "max_drawdown",
        "volatility_ann",
        "sharpe_rf0",
        "calmar",
    ]
    ordered_keys = [k for k in preferred_order if k in raw_metrics] + [
        k for k in raw_metrics.keys() if k not in preferred_order
    ]

    metrics = {k: {"raw": raw_metrics.get(k), "display": fmt(k, raw_metrics.get(k))} for k in ordered_keys}

    back_home_url = url_for("home", asset=asset)
    next_url = url_for("strategy_pythia", asset=asset)

    return render_template(
        "strategy_live.html",
        asset=asset,
        supported_assets=SUPPORTED_ASSETS,
        strategy_id=sid,
        layer2_img=layer2_img,
        headline=headline,
        body=body,
        meta_info=meta_info,
        metrics=metrics,
        metric_desc=metric_desc,
        back_home_url=back_home_url,
        next_url=next_url,
        back_url=back_home_url,
        hide_page_title=True,
    )


# =========================
# WARSTWA 3 — Strategy Pythia
# =========================
@app.route("/strategy-pythia")
def strategy_pythia():
    asset = normalize_asset(request.args.get("asset"))
    sid = strategy_id_for_asset(asset)

    strategy = load_strategy_content(sid)
    layer3_img = pick_strategy_image(sid, "layer3_live_short.png")

    layer3 = strategy.get("layer3") or {}
    headline = (layer3.get("headline") or "").strip() or "Warstwa 3 — Short-term"
    body = (layer3.get("body") or "").strip() or "—"

    sig_path = BASE_DIR / "static" / "strategies" / sid / "signal_layer3.json"
    sig = read_json_if_exists(sig_path) or {}

    signal = str(sig.get("signal", "")).strip().upper()
    if signal == "LONG":
        signal_text = f"Być na rynku — long ({asset})"
        signal_color = "#16a34a"
    elif signal == "FLAT":
        signal_text = "Wyjść z rynku — USDT (FLAT)"
        signal_color = "#dc2626"
    else:
        signal_text = "—"
        signal_color = "rgba(0,0,0,0.70)"

    updated_utc = str(sig.get("updated_utc", "—"))
    window_days = sig.get("window_days", "—")

    extra = (
        f"\n\nAktualny sygnał:\n"
        f"{signal_text}\n"
        f"Updated (UTC): {updated_utc} • Window: {window_days}d\n"
    )
    body = (body or "—") + extra

    back_prev_url = url_for("strategy_live", asset=asset)

    return render_template(
        "strategy_pythia.html",
        asset=asset,
        supported_assets=SUPPORTED_ASSETS,
        strategy_id=sid,
        layer3_img=layer3_img,
        headline=headline,
        body=body,
        back_prev_url=back_prev_url,
        back_url=back_prev_url,
        hide_page_title=True,
        signal_text=signal_text,
        signal_color=signal_color,
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
