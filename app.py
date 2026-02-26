from flask_login import current_user
from flask_wtf.csrf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix
from services.stats import log_page_view
from auth.models import db, User
from flask_login import LoginManager

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from flask import Flask, abort, render_template, request, url_for, redirect


BASE_DIR = Path(__file__).resolve().parent

app = Flask(__name__)





# --- cookies: bezpieczeństwo sesji (essential) ---
app.config.update(
    SESSION_COOKIE_SECURE=True,      # tylko HTTPS
    SESSION_COOKIE_HTTPONLY=True,    # JS nie czyta
    SESSION_COOKIE_SAMESITE="Lax",   # dobre domyślne
)
# --- /cookies ---

app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
def get_client_ip():
    # real IP (Nginx) zwykle w X-Forwarded-For (pierwszy adres)
    xff = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return xff or (request.remote_addr or "")

# --- Security: CSRF + Rate limiting ---
csrf = CSRFProtect()
csrf.init_app(app)

limiter = Limiter(
    key_func=get_client_ip,
    app=app,
    default_limits=["200 per day", "50 per hour"],
    storage_uri=os.getenv("RATELIMIT_STORAGE_URI", "memory://"),
)
# --------------------------------------
# === AUTH + DB ===
import os

# Ładuj konfigurację (DATABASE_URL -> SQLALCHEMY_DATABASE_URI)
try:
    from config import Config
    app.config.from_object(Config)
except Exception:
    # Fallback jeśli config.py nie zadziała
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "CHANGE_ME")
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("SQLALCHEMY_DATABASE_URI") or os.environ.get("DATABASE_URL") or (_raise_missing_db())
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["VISITOR_SALT"] = os.environ.get("VISITOR_SALT", "CHANGE_ME_SALT")

# Twardy fallback: jeśli URI nadal puste, ustaw z env lub sqlite
if not app.config.get("SQLALCHEMY_DATABASE_URI"):
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("SQLALCHEMY_DATABASE_URI") or os.environ.get("DATABASE_URL") or (_raise_missing_db())

db.init_app(app)

login_manager = LoginManager()
login_manager.login_view = "auth.login_get"
login_manager.init_app(app)

# --- register auth blueprint (login/register/account) ---
from auth.routes import bp as auth_bp
app.register_blueprint(auth_bp)
# --- end register auth blueprint ---

# --- auto-logout for inactive/deleted accounts ---
from flask import request, redirect, url_for, flash, session
from flask_login import current_user, logout_user

@app.before_request
def kick_inactive_users():
    # pozwól wejść na auth endpoints i statyczne
    path = request.path or ""
    if path.startswith("/static/") or path.startswith("/health"):
        return None
    if path.startswith("/login") or path.startswith("/register") or path.startswith("/forgot-password") or path.startswith("/reset-password"):
        return None

    if current_user.is_authenticated and (not current_user.is_active):
        # HARD KICK: wyloguj + wyczyść sesję + wyczyść cookies
        logout_user()
        session.clear()
        flash("Twoje konto jest nieaktywne lub zostało usunięte. Zaloguj się ponownie.", "error")
        resp = redirect(url_for("auth.login_get", next=""))
        resp.delete_cookie("remember_token")
        resp.delete_cookie("session")
        return resp
# --- end auto-logout ---

@login_manager.user_loader
def load_user(user_id: str):
    try:
        u = User.query.get(int(user_id))
        # HARD BLOCK: nie ładuj nieaktywnych/usuniętych
        if not u or (getattr(u, "is_active", True) is False):
            return None
        return u
    except Exception:
        return None
app.secret_key = "DEV_ONLY_SECRET"


# =========================
# Helpers
# =========================
SUPPORTED_ASSETS = ["BTC", "ETH"]
DEFAULT_ASSET = "BTC"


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
# Strategy meta (stare widoki /strategy-home, /strategy-live, /strategy-pythia)
# =========================
def strategy_id_for_asset(asset: str) -> str:
    return f"{asset.lower()}_ltf"


def load_strategy_meta(sid: str) -> Dict[str, Any]:
    path = BASE_DIR / "static" / "content" / "strategies" / f"{sid}.meta.json"
    return read_json(path)


def load_metrics_descriptions(sid: str) -> Dict[str, str]:
    path = BASE_DIR / "static" / "content" / "strategies" / f"{sid}.metrics_descriptions.json"
    data = read_json(path)
    out: Dict[str, str] = {}
    for k, v in (data or {}).items():
        out[str(k)] = str(v)
    return out

ADMIN_TOKEN = os.environ.get("CRYPTOLAB_ADMIN_TOKEN", "")

@app.route("/admin/publish", methods=["POST"])
def admin_publish():
    if not ADMIN_TOKEN or request.form.get("token") != ADMIN_TOKEN:
        abort(403)

    subprocess.run(
        ["/bin/bash", str(BASE_DIR / "scripts" / "publish_strategies_current.sh")],
        cwd=str(BASE_DIR),
        check=True,
    )
    return redirect(url_for("strategy"))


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
    UI-ready KPI.

    Obsługiwane formaty wejścia (payload.metrics):

    1) Flat (stary):
       {"cagr": 0.18, "total_return": 0.20, ...}

    2) Full (nowy):
       {"cagr": {"strategy":0.18, "bh":0.05, "delta":0.13}, ...}

    Zwraca UI-ready dict z:
      - label
      - strategy / bh / delta (float lub None)
      - display_* (string)
    """
    out: Dict[str, Dict[str, Any]] = {}

    def _extract_triplet(v: Any) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        # flat number -> tylko strategy
        if isinstance(v, (int, float, str)):
            return (_to_float_or_none(v), None, None)

        # dict -> strategy/bh/delta
        if isinstance(v, dict):
            s = _to_float_or_none(v.get("strategy"))
            b = _to_float_or_none(v.get("bh"))
            d = _to_float_or_none(v.get("delta"))
            return (s, b, d)

        return (None, None, None)

    for key in KPI_ORDER:
        v = (raw_metrics or {}).get(key)
        strat_val, bh_val, delta_val = _extract_triplet(v)

        fmt = KPI_FORMAT.get(key, "num")
        fmt_fn = fmt_pct if fmt == "pct" else fmt_num

        out[key] = {
            "label": KPI_LABELS.get(key, key),
            "strategy": strat_val,
            "bh": bh_val,
            "delta": delta_val,
            "display_strategy": fmt_fn(strat_val),
            "display_bh": "—" if bh_val is None else fmt_fn(bh_val),
            "display_delta": "—" if delta_val is None else fmt_fn(delta_val),
        }

    return out

# =========================
# Old-style pages (home/live/pythia) – zostawiamy jak były
# =========================
@app.route("/")
def home():
    # Start: Strona 1 (BTC-LTF) -> view=live
    return redirect(url_for("strategy", asset="BTC", strategy="ltf", view="live"))

@app.route("/strategy-pythia")
def strategy_pythia_legacy():
    asset = (request.args.get("asset") or "BTC").upper()
    # stara Pythia -> nowy /strategy view=signal (strona 3)
    return redirect(url_for("strategy", asset=asset, strategy="ltf", view="signal"))


@app.route("/strategy-live")
def strategy_live_legacy():
    asset = (request.args.get("asset") or "BTC").upper()
    return redirect(url_for("strategy", asset=asset, strategy="ltf", view="live"))






# =========================
# Catalog (assets -> strategies)
# =========================
ALLOWED_VIEWS = {"drawdown", "live", "pro", "pythia", "signal", "static"}

def _load_catalog() -> dict:
    """
    Minimalny katalog na start.
    Docelowo możesz to podmienić na odczyt z JSON, ale to działa od razu.
    """
    return {
        "BTC": [
            {"id": "ltf", "label": "LTF"},
        ],
        "ETH": [
            {"id": "ltf", "label": "LTF"},
        ],
    }

def _pick_default_strategy(catalog: dict, asset: str) -> str:
    items = (catalog or {}).get(asset) or []
    if not items:
        return ""
    first = items[0]
    sid = first.get("id") if isinstance(first, dict) else ""
    return str(sid or "").lower()
@app.route("/strategy")
def strategy():
    # --- AUTH GATE (disabled): view=pythia now uses overlay (premium UX) ---
    # (kept for reference)
    # --- /AUTH GATE ---
    catalog = _load_catalog()

    asset = (request.args.get("asset") or "BTC").upper()
    strategy_id = (request.args.get("strategy") or "").lower()
    view = (request.args.get("view") or "live").strip().lower()
    # --- PRO OVERLAY (premium UX) ---
    show_pro_overlay = False
    blocked_view = None
    if (view in ("pythia", "pro")) and (not current_user.is_authenticated):
        blocked_view = view
        show_pro_overlay = True
        view = "live"
    # --- /PRO OVERLAY ---


    # aliasy (stare linki)
    if view == "static":
        view = "live"
    if view == "signal":
        view = "pythia"

    allowed = {"live", "drawdown", "pythia", "pro"}
    if view not in allowed:
        abort(404)

    if asset not in catalog:
        all_assets = list(catalog.keys())
        if not all_assets:
            abort(500)
        asset = all_assets[0]

    valid_strategy_ids = {s.get("id") for s in (catalog.get(asset) or []) if isinstance(s, dict)}
    if strategy_id not in valid_strategy_ids:
        strategy_id = _pick_default_strategy(catalog, asset)
        if not strategy_id:
            abort(404)

    folder = f"{asset.lower()}_{strategy_id}"

    # --- remember last context (for /account "Dalej" + "Pythia") ---
    try:
        session["last_asset"] = asset
        session["last_strategy"] = strategy_id
    except Exception:
        pass

    base_url = f"/static/strategies_current/{folder}"

    # obrazy
    img_live_url = f"{base_url}/layer2_live_1d.png"        # strona 1: strategia vs B&H
    img_drawdown_url = f"{base_url}/drawdown.png"          # strona 2: drawdown
    img_signal_url = f"{base_url}/layer3_live_short.png"   # strona 3: obraz sygnału (opcjonalnie)
    img_static_url = img_live_url

    # ---- META: zawsze z static/content/strategies/<folder>.meta.json ----
    meta_path = BASE_DIR / "static" / "content" / "strategies" / f"{folder}.meta.json"
    meta = read_json(meta_path)
    if not isinstance(meta, dict):
        meta = {}

    # mapowanie widoku na warstwę opisu
    layer_key = {
        "live": "layer1",       # strona 1: opis ogólny
        "drawdown": "layer2",   # strona 2: opis KPI
        "pythia": "layer3",     # strona 3: opis Pythia
    }.get(view, "layer1")

    layer = meta.get(layer_key) if isinstance(meta.get(layer_key), dict) else {}
    layer_headline = (layer.get("headline") or meta.get("title") or "").strip()
    layer_body = (layer.get("body") or "").strip()

    # PRO (placeholder)
    if view == "pro" and (not show_pro_overlay):
        next_url = url_for("strategy", asset=asset, strategy=strategy_id, view="pro")
        return render_template(
            "strategy_pro_placeholder.html",
            catalog=catalog,
            asset=asset,
            strategy=strategy_id,
            view=view,

            show_pro_overlay=show_pro_overlay,

            blocked_view=blocked_view,
            next_url=next_url,
        )

    # KPI tylko na stronie 2 (drawdown)
    metrics = None
    meta_info = None
    if view == "drawdown":
        metrics_path = BASE_DIR / "static" / "strategies_current" / folder / "metrics_layer2.json"
        payload = read_json(metrics_path)

        raw_metrics = payload.get("metrics", {}) if isinstance(payload, dict) else {}
        metrics = prepare_kpi_ui(raw_metrics if isinstance(raw_metrics, dict) else {})

        meta_info = {"updated_utc": "—", "timeframe": "—", "window": "—"}
        try:
            window_raw = payload.get("window", "—") if isinstance(payload, dict) else "—"
            if isinstance(window_raw, str) and "→" in window_raw:
                a, b = [x.strip() for x in window_raw.split("→", 1)]
                window_short = f"{short_date(a)} → {short_date(b)}"
            else:
                window_short = short_date(str(window_raw)) if window_raw else "—"

            meta_info = {
                "updated_utc": short_dt_utc(str(payload.get("updated_utc", "—"))) if isinstance(payload, dict) else "—",
                "timeframe": str(payload.get("timeframe", "—")) if isinstance(payload, dict) else "—",
                "window": window_short,
            }
        except Exception:
            pass

    # SYGNAŁ tylko na stronie 3 (pythia)
    signal = None
    if view == "pythia":
        sig_path = BASE_DIR / "static" / "strategies_current" / folder / "signal_layer3.json"
        sig_payload = read_json(sig_path)
        signal = sig_payload if isinstance(sig_payload, dict) else None

    return render_template(
        "strategy_public.html",
        catalog=catalog,
        asset=asset,
        strategy=strategy_id,
        view=view,
        show_pro_overlay=show_pro_overlay,
        blocked_view=blocked_view,
        layer_headline=layer_headline,
        layer_body=layer_body,
        img_static_url=img_static_url,
        img_live_url=img_live_url,
        img_drawdown_url=img_drawdown_url,
        img_signal_url=img_signal_url,
        metrics=metrics,
        meta_info=meta_info,
        signal=signal,
    )

# =========================
# AdminTxt — prosty edytor tekstów do meta.json
#   zapis: static/content/strategies/<asset>_<strategy>.meta.json
#   mapowanie: live->layer1, drawdown->layer2, pythia->layer3
# =========================
from flask import Response

def _admin_layer_key(view: str) -> str:
    v = (view or "").strip().lower()
    if v == "live":
        return "layer1"
    if v == "drawdown":
        return "layer2"
    if v == "pythia":
        return "layer3"
    return "layer1"

def _ensure_meta_schema(meta: dict) -> dict:
    if not isinstance(meta, dict):
        meta = {}
    if "title" not in meta:
        meta["title"] = ""
    for k in ("layer1", "layer2", "layer3"):
        if not isinstance(meta.get(k), dict):
            meta[k] = {"headline": "", "body": ""}
        else:
            meta[k].setdefault("headline", "")
            meta[k].setdefault("body", "")
    return meta

@app.route("/admin-txt", methods=["GET"])
def admin_txt():
    # parametry
    asset = (request.args.get("asset") or "BTC").upper()
    strategy_id = (request.args.get("strategy") or "ltf").lower()
    view = (request.args.get("view") or "live").strip().lower()
    if view == "static":
        view = "live"
    if view == "signal":
        view = "pythia"
    if view not in {"live", "drawdown", "pythia"}:
        view = "live"

    folder = f"{asset.lower()}_{strategy_id}"
    meta_path = BASE_DIR / "static" / "content" / "strategies" / f"{folder}.meta.json"
    meta = _ensure_meta_schema(read_json(meta_path))

    layer_key = _admin_layer_key(view)
    layer = meta.get(layer_key) or {}

    # debug mtime
    mtime_utc = "—"
    try:
        if meta_path.exists():
            import datetime as _dt
            ts = meta_path.stat().st_mtime
            mtime_utc = _dt.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d")
    except Exception:
        pass

    # katalog taki sam jak w /strategy (żeby selecty były spójne)
    catalog = _load_catalog()

    return render_template(
        "admin_txt.html",
        catalog=catalog,
        asset=asset,
        strategy=strategy_id,
        view=view,
        headline=(layer.get("headline") or ""),
        body=(layer.get("body") or ""),
        meta_path=str(meta_path),
        meta_mtime_utc=mtime_utc,
        layer_key=layer_key,
        about_data=load_page_content("about"),
        legal_data=load_page_content("legal"),
    )

@app.route("/admin-txt/save", methods=["POST"])
def admin_txt_save():
    # jeśli zapis strony statycznej
    page_id = request.form.get("page_id")
    if page_id in {"about", "legal"}:
        title = (request.form.get("title") or "").strip()
        body = (request.form.get("body") or "").strip()
        save_page_content(page_id, title, body)
        return redirect(url_for("admin_txt"))

    asset = (request.form.get("asset") or "BTC").upper()
    strategy_id = (request.form.get("strategy") or "ltf").lower()
    view = (request.form.get("view") or "live").strip().lower()
    if view == "static":
        view = "live"
    if view == "signal":
        view = "pythia"
    if view not in {"live", "drawdown", "pythia"}:
        view = "live"

    headline = (request.form.get("headline") or "").strip()
    body = (request.form.get("body") or "").strip()

    folder = f"{asset.lower()}_{strategy_id}"
    meta_path = BASE_DIR / "static" / "content" / "strategies" / f"{folder}.meta.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)

    meta = _ensure_meta_schema(read_json(meta_path))
    layer_key = _admin_layer_key(view)
    meta[layer_key]["headline"] = headline
    meta[layer_key]["body"] = body

    # zapis atomowy
    import json as _json
    tmp = meta_path.with_suffix(meta_path.suffix + ".tmp")
    tmp.write_text(_json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(meta_path)

    # wróć do edytora, pokaż aktualny stan
    return redirect(url_for("admin_txt", asset=asset, strategy=strategy_id, view=view))


# =========================
# Static pages (About / Legal)
#   zapis: static/content/pages/<page_id>.json
# =========================

def _page_path(page_id: str) -> Path:
    return BASE_DIR / "static" / "content" / "pages" / f"{page_id}.json"


def load_page_content(page_id: str) -> dict:
    p = _page_path(page_id)
    data = read_json(p)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("title", "")
    data.setdefault("body", "")
    return data


def save_page_content(page_id: str, title: str, body: str) -> None:
    p = _page_path(page_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "title": title.strip(),
        "body": body.strip(),
    }
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


@app.route("/o-projekcie")
def page_about():
    data = load_page_content("about")
    return render_template("page_public.html", page=data)


@app.route("/nota-prawna")
def page_legal():
    data = load_page_content("legal")
    return render_template("page_public.html", page=data)

# --- healthcheck (liveness) ---
@app.get("/health")
def health():
    return "ok", 200

