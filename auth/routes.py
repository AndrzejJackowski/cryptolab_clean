from __future__ import annotations

import os
import time
import hashlib
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import requests
from sqlalchemy import text
from flask import Blueprint, request, redirect, url_for, render_template, flash, current_app, abort, session
from flask_login import login_user, logout_user, login_required, current_user

from app import limiter
from auth.models import db, User, LoginEvent, PageView, AdminAudit


def _verify_turnstile(response_token: str, remoteip: str) -> bool:

    secret = os.getenv("TURNSTILE_SECRET_KEY", "").strip()
    if not secret:
        return True  # brak konfiguracji -> nie blokujemy przez captcha
    if not response_token:
        return False
    try:
        r = requests.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": secret, "response": response_token, "remoteip": remoteip},
            timeout=5,
        )
        j = r.json()
        return bool(j.get("success"))
    except Exception:
        return False


def is_safe_next(next_url: str) -> bool:
    """Allow only local paths like /strategy?... (no scheme, no domain)."""
    if not next_url:
        return False
    next_url = str(next_url).strip()
    if not next_url.startswith("/"):
        return False
    if next_url.startswith("//") or "\\" in next_url:
        return False
    if "://" in next_url:
        return False
    return True


def send_email(to_addr: str, subject: str, body: str) -> bool:
    """Send a plain-text email via SMTP if configured. Returns True if sent."""
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        print("[mail] SMTP_HOST not set -> skipping email")
        return False

    port = int(os.environ.get("SMTP_PORT", "587") or "587")
    user = os.environ.get("SMTP_USER", "").strip()
    pwd  = os.environ.get("SMTP_PASS", "").strip()
    mail_from = os.environ.get("SMTP_FROM", "noreply@inwestlab.pl").strip()
    use_tls = (os.environ.get("SMTP_TLS", "1").strip() != "0")

    msg = EmailMessage()
    msg["From"] = mail_from
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.ehlo()
            if use_tls:
                smtp.starttls()
                smtp.ehlo()
            if user and pwd:
                smtp.login(user, pwd)
            smtp.send_message(msg)
        print(f"[mail] sent to={to_addr} subject={subject!r}")
        return True
    except Exception as e:
        print(f"[mail] ERROR sending to={to_addr}: {e}")
        return False



def _tombstone_email(uid: int) -> str:
    return f"deleted+{uid}+{int(time.time())}@inwestlab.local"

bp = Blueprint("auth", __name__)
@bp.get("/account")
@login_required
def account_panel():
    return render_template("account.html", user=current_user)



def _ip_hash():
    xff = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    ip = xff or request.remote_addr or ""
    salt = current_app.config.get("VISITOR_SALT", "")
    raw = (salt + "|" + ip).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

# === ACTIVATION_HELPERS_BEGIN ===
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

def _activation_link(token: str) -> str:
    # preferuj jawny base URL z env (dla nginx/proxy)
    base = (os.getenv("APP_BASE_URL") or "").strip().rstrip("/")
    if base:
        return f"{base}/activate/{token}"
    # fallback: buduj z request.url_root
    try:
        root = (request.url_root or "").rstrip("/")
        return f"{root}/activate/{token}"
    except Exception:
        return f"/activate/{token}"
# === ACTIVATION_HELPERS_END ===


# --- REG_EMAIL_LIMIT_BEGIN ---
_REG_TABLE_READY = False

def _ensure_reg_attempts_table():
    global _REG_TABLE_READY
    if _REG_TABLE_READY:
        return
    ext = current_app.extensions.get("sqlalchemy")
    if ext is None:
        # bez SQLAlchemy nie robimy limitu (fail-open)
        _REG_TABLE_READY = True
        return
    sql = [
        """CREATE TABLE IF NOT EXISTS reg_attempts (
            id BIGSERIAL PRIMARY KEY,
            email TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""",
        """CREATE INDEX IF NOT EXISTS idx_reg_attempts_email_time
            ON reg_attempts (email, created_at DESC)""",
        """CREATE INDEX IF NOT EXISTS idx_reg_attempts_ip_time
            ON reg_attempts (ip_hash, created_at DESC)""",
    ]
    try:
        for q in sql:
            ext.session.execute(text(q))
        ext.session.commit()
    except Exception:
        ext.session.rollback()
    _REG_TABLE_READY = True

def _reg_limit_check_and_log(email: str, ip_hash: str) -> bool:
    """Zwraca True jeśli wolno kontynuować. False = blokuj."""
    _ensure_reg_attempts_table()
    ext = current_app.extensions.get("sqlalchemy")
    if ext is None:
        return True  # fail-open

    # progi z ENV (możesz zmienić bez deployu)
    email_h = int(os.getenv("REG_EMAIL_MAX_PER_HOUR", "3"))
    email_d = int(os.getenv("REG_EMAIL_MAX_PER_DAY", "6"))
    ip_h    = int(os.getenv("REG_IP_MAX_PER_HOUR", "20"))

    try:
        q_email_h = text("SELECT count(*) FROM reg_attempts WHERE email=:e AND created_at > now() - interval '1 hour'")
        q_email_d = text("SELECT count(*) FROM reg_attempts WHERE email=:e AND created_at > now() - interval '24 hours'")
        q_ip_h    = text("SELECT count(*) FROM reg_attempts WHERE ip_hash=:ip AND created_at > now() - interval '1 hour'")

        c_eh = int(ext.session.execute(q_email_h, {"e": email}).scalar() or 0)
        c_ed = int(ext.session.execute(q_email_d, {"e": email}).scalar() or 0)
        c_ih = int(ext.session.execute(q_ip_h,    {"ip": ip_hash}).scalar() or 0)

        if c_eh >= email_h or c_ed >= email_d or c_ih >= ip_h:
            return False

        ext.session.execute(
            text("INSERT INTO reg_attempts(email, ip_hash) VALUES (:e, :ip)"),
            {"e": email, "ip": ip_hash},
        )
        ext.session.commit()
        return True
    except Exception:
        ext.session.rollback()
        return True  # fail-open (nie blokuj jeśli DB się wysypie)

# --- REG_EMAIL_LIMIT_END ---


def _throttle_db(key: str, penalty: int = 10):
    """Return (ok, retry_after_seconds). Uses DB so it works across gunicorn workers."""
    now = int(time.time())
    row = db.session.execute(
        text("SELECT ts FROM auth_throttle WHERE k = :k"),
        {"k": key},
    ).fetchone()
    if row and row[0] and (now - int(row[0])) < penalty:
        retry_after = int(penalty - (now - int(row[0]))) + 1
        return False, retry_after
    # upsert (portable: try update then insert)
    updated = db.session.execute(
        text("UPDATE auth_throttle SET ts = :ts WHERE k = :k"),
        {"ts": now, "k": key},
    ).rowcount
    if not updated:
        db.session.execute(
            text("INSERT INTO auth_throttle (k, ts) VALUES (:k, :ts)"),
            {"k": key, "ts": now},
        )
    db.session.commit()
    return True, 0


@bp.get("/register")
def register_get():
    return render_template("auth/register.html", now_ts=int(time.time()), show_captcha=bool(session.get('reg_need_captcha')), turnstile_site_key=os.getenv('TURNSTILE_SITE_KEY',''))

@bp.post("/register")
def register_post():


    # --- ANTI_BOT_BEGIN ---
    # 1) honeypot: jeśli website wypełnione -> natychmiast blokuj (bez captcha, bez throttle)
    hp = (request.form.get("website") or request.form.get("Website") or "").strip()
    if hp:
        flash("Rejestracja zablokowana (podejrzenie automatu). Spróbuj ponownie.", "error")
        return redirect(url_for("auth.register_get"))
    
    # 2) czas wypełnienia formularza: zbyt szybko => podejrzenie automatu (albo captcha wymagana wcześniej)
    try:
        form_ts = float(request.form.get("form_ts") or 0)
    except Exception:
        form_ts = 0.0
    now = time.time()
    elapsed = (now - form_ts) if form_ts else 0.0
    min_seconds = float(os.getenv("REG_MIN_SECONDS", "3.0"))
    
    need_captcha = bool(session.get('reg_need_captcha')) or bool(form_ts and elapsed > 0 and elapsed < min_seconds)
    if need_captcha:
        # jeśli Turnstile skonfigurowany -> wymagaj challenge aż do skutku
        if os.getenv("TURNSTILE_SECRET_KEY","").strip():
            token = (request.form.get("cf-turnstile-response") or "").strip()
            if not _verify_turnstile(token, request.remote_addr or ""):
                session["reg_need_captcha"] = True
                flash("Potwierdź, że nie jesteś robotem.", "error")
                return redirect(url_for("auth.register_get"))
            # captcha OK -> zdejmij flagę
            session.pop('reg_need_captcha', None)
        else:
            flash("Rejestracja zablokowana (podejrzenie automatu). Spróbuj ponownie.", "error")
            return redirect(url_for("auth.register_get"))
    else:
        # brak podejrzeń -> zdejmij ewentualną starą flagę
        session.pop('reg_need_captcha', None)
    # --- ANTI_BOT_END ---

    # rate_limit:register (DB throttle, min 10s między próbami na IP)
    ip = request.headers.get('X-Forwarded-For', request.remote_addr) or 'unknown'
    ok, retry_after = _throttle_db(f'register:{ip}', penalty=10)
    if not ok:
        return (f'Za dużo prób. Spróbuj ponownie za {retry_after}s.', 429)
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""

    if not email or not password:
        flash("Podaj e-mail i hasło.", "error")
        return redirect(url_for("auth.register_get"))


    # --- REG_EMAIL_LIMIT_CALL ---
    ip_h = _ip_hash()
    if not _reg_limit_check_and_log(email, ip_h):
        # jeśli Turnstile jest skonfigurowany, wymagaj captcha zamiast twardej blokady
        if os.getenv("TURNSTILE_SECRET_KEY","").strip():
            session["reg_need_captcha"] = True
            flash("Zbyt wiele prób rejestracji. Potwierdź, że nie jesteś robotem.", "error")
            return redirect(url_for("auth.register_get"))
        flash("Zbyt wiele prób rejestracji. Spróbuj ponownie później.", "error")
        return redirect(url_for("auth.register_get"))
    # --- /REG_EMAIL_LIMIT_CALL ---
    if len(password) < 8:
        flash("Hasło musi mieć min. 8 znaków.", "error")
        return redirect(url_for("auth.register_get"))

    if User.query.filter_by(email=email).first():
        flash("Taki e-mail już istnieje.", "error")
        return redirect(url_for("auth.register_get"))

    u = User(email=email)
    u.set_password(password)

    # nowy user musi aktywować konto linkiem e-mail
    u.email_confirmed = False
    token = secrets.token_urlsafe(32)
    u.activation_token_hash = _hash_token(token)
    u.activation_sent_at = datetime.now(timezone.utc)
    u.activation_expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

    db.session.add(u)
    db.session.commit()

    link = _activation_link(token)
    subj = "Aktywacja konta InwestLab"
    body = (
        "Witaj!\n\n"
        "Aby aktywować konto, kliknij link (ważny 24h):\n"
        f"{link}\n\n"
        "Jeśli to nie Ty zakładałeś konto, zignoruj tę wiadomość.\n"
    )
    sent = send_email(email, subj, body)
    if not sent:
        print('[mail] WARN activation email not sent; link=' + str(link))

    flash("Konto utworzone. Sprawdź e-mail i kliknij link aktywacyjny (ważny 24h).", "ok")
    return redirect("/login")

@bp.get("/activate/<token>")
def activate_get(token):
    token = (token or "").strip()
    if not token:
        flash("Nieprawidłowy link aktywacyjny.", "error")
        return redirect("/login")

    h = _hash_token(token)
    u = User.query.filter_by(activation_token_hash=h).first()
    if not u:
        flash("Nieprawidłowy lub wygasły link aktywacyjny.", "error")
        return redirect("/login")

    # sprawdź expiry
    exp = getattr(u, "activation_expires_at", None)
    now = datetime.now(timezone.utc)
    if exp and exp < now:
        flash("Link aktywacyjny wygasł. Zarejestruj się ponownie.", "error")
        return redirect("/register")

    # aktywuj
    u.email_confirmed = True
    u.activated_at = now
    u.activation_token_hash = None
    u.activation_expires_at = None
    db.session.commit()

    flash("Konto aktywowane. Możesz się zalogować.", "ok")
    return redirect("/login")

@bp.get("/resend-activation")
def resend_activation_get():
    return render_template("auth/resend_activation.html")

@bp.post("/resend-activation")
@limiter.limit("5 per hour")
def resend_activation_post():
    email = (request.form.get("email") or "").strip().lower()
    if not email:
        flash("Podaj e-mail.", "error")
        return redirect(url_for("auth.resend_activation_get"))

    u = User.query.filter_by(email=email).first()

    # Nie ujawniamy czy konto istnieje (anty-enumeration)
    if not u:
        flash("Jeśli konto istnieje, wysłaliśmy link aktywacyjny.", "ok")
        return redirect("/login")

    # już aktywne
    if getattr(u, "email_confirmed", True):
        flash("Konto jest już aktywne. Możesz się zalogować.", "ok")
        return redirect("/login")

    # nowy token + expiry 24h
    token = secrets.token_urlsafe(32)
    u.activation_token_hash = _hash_token(token)
    u.activation_sent_at = datetime.now(timezone.utc)
    u.activation_expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
    db.session.commit()

    link = _activation_link(token)
    subj = "Aktywacja konta InwestLab — ponowne wysłanie"
    body = (
        "Witaj!\\n\\n"
        "Oto nowy link aktywacyjny (ważny 24h):\\n"
        f"{link}\\n\\n"
        "Jeśli to nie Ty, zignoruj wiadomość.\\n"
    )
    send_email(email, subj, body)

    flash("Jeśli konto istnieje, wysłaliśmy link aktywacyjny.", "ok")
    return redirect("/login")


@bp.get("/login")
def login_get():
    return render_template("auth/login.html", next=request.args.get("next") or "")

@bp.post("/login")
def login_post():
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    next_url = (request.form.get("next") or request.args.get("next") or "").strip()
    u = User.query.filter_by(email=email).first()
    # Soft-delete: zablokuj logowanie kont usuniętych (soft delete)
    if u and ((getattr(u, 'is_active_flag', True) is False) or (getattr(u, 'deleted_at', None) is not None)):
        flash('To konto jest usunięte lub zablokowane.', 'error')
        return redirect(url_for('auth.login_get', next=next_url))

    # Aktywacja e-mail: wymagaj potwierdzenia linkiem
    if u and (getattr(u, 'email_confirmed', True) is False):
        flash('Konto nieaktywne. Sprawdź e-mail i kliknij link aktywacyjny (lub wyślij ponownie).', 'error')
        return redirect(url_for('auth.login_get', next=next_url))
    # --- LOGIN DEBUG (temporary) ---
    try:
        from flask import current_app
        current_app.logger.warning(
            "LOGIN_DEBUG email=%r next=%r user_found=%s is_admin=%s pwd_len=%s",
            email,
            next_url,
            
            bool(u),
            bool(getattr(u, "is_admin", False)) if u else None,
            len(password or ""),
        )
        if u:
            ok = u.check_password(password)
            current_app.logger.warning("LOGIN_DEBUG check_password=%s", ok)
    except Exception as e:
        try:
            from flask import current_app
            current_app.logger.warning("LOGIN_DEBUG exception=%r", e)
        except Exception:
            pass
    # --- /LOGIN DEBUG ---

    if not u or not u.check_password(password):
        flash("Błędny e-mail lub hasło.", "error")
        return redirect(url_for("auth.login_get", next=next_url))

    login_user(u, remember=True)
    u.last_login_at = datetime.now(timezone.utc)
    db.session.add(LoginEvent(user_id=u.id, ip_hash=_ip_hash(), user_agent=request.headers.get("User-Agent","")[:512]))
    db.session.commit()
    if is_safe_next(next_url):
        return redirect(next_url)
    # fallback: admin -> /admin/users, reszta -> start
    if getattr(u, "is_admin", False):
        return redirect("/admin/users")
    return redirect("/strategy?asset=BTC&strategy=ltf&view=live")
@bp.get("/logout")
def logout():
    logout_user()
    flash("Wylogowano.", "ok")
    return redirect("/strategy?asset=BTC&strategy=ltf&view=live")





def _gen_temp_password() -> str:
    # bezpieczne, czytelne hasło tymczasowe (min ~12 znaków)
    # token_urlsafe daje znaki [A-Za-z0-9_-], bierzemy fragment + prefiks
    return "Tmp-" + secrets.token_urlsafe(9)
@bp.get("/admin/users")
@login_required
def admin_users():
    if not getattr(current_user, "is_admin", False):
        abort(403)
    show_all = (request.args.get("all") == "1")
    q = User.query
    if not show_all:
        q = q.filter(User.is_active_flag.is_(True), User.deleted_at.is_(None))
    users = q.order_by(User.id.desc()).all()
    return render_template("admin/users.html", users=users)

@bp.post("/admin/users/<int:uid>/delete")
@login_required
def admin_user_delete(uid: int):
    if not getattr(current_user, "is_admin", False):
        abort(403)

    u = User.query.get(uid)
    if not u:
        flash("Nie znaleziono użytkownika.", "error")
        return redirect("/admin/users")

    if getattr(u, "is_admin", False):
        flash("Nie można usuwać kont administratorów.", "error")
        return redirect("/admin/users")

    # jeśli już usunięte (soft delete), nie rób ponownie

    if (getattr(u, 'is_active_flag', True) is False) or (getattr(u, 'deleted_at', None) is not None):

        flash('To konto jest już usunięte.', 'ok')

        return redirect('/admin/users?all=1')
    email = getattr(u, "email", "") or ""
    subject = "Potwierdzenie usunięcia konta InvestLab"
    body = (
        "Twoje konto InvestLab zostało usunięte przez administratora wraz z danymi powiązanymi w systemie.\n\n"
        "Jeżeli uważasz, że to pomyłka, skontaktuj się z nami.\n"
        "Pozdrawiamy,\nInvestLab"
    )
    sent = send_email(email, subject, body) if email else False

    try:
        # Czyścimy powiązane logi (bezpiecznie)
        try:
            LoginEvent.query.filter_by(user_id=uid).delete()
        except Exception:
            pass

        # ✅ Soft delete
        u.is_active_flag = False
        u.deleted_at = datetime.now(timezone.utc)

        # blokada logowania (dodatkowa warstwa)
        u.password_hash = "DELETED"

        # ✅ RODO/UX: zwolnij e-mail do ponownej rejestracji (anonimizacja)
        try:
            u.email = _tombstone_email(uid)
        except Exception:
            pass

        # ✅ Audit (jeśli model istnieje w projekcie)
        try:
            db.session.add(
                AdminAudit(
                    admin_user_id=getattr(current_user, "id", None),
                    admin_email=getattr(current_user, "email", None),
                    action="delete_user_done",
                    target_user_id=uid,
                    target_email=email,
                    ip_hash=_ip_hash(),
                    meta=("email_sent=1" if sent else "email_sent=0"),
                )
            )
        except Exception:
            # jeśli AdminAudit nie jest dostępny/importowany, nie blokuj operacji
            pass

        db.session.commit()

        if sent:
            flash(f"Usunięto konto {email}. Wysłano e-mail.", "ok")
        else:
            flash(f"Usunięto konto {email}.", "ok")

    except Exception:
        db.session.rollback()
        flash("Nie udało się usunąć konta (błąd serwera).", "error")

    return redirect("/admin/users?all=1")

@bp.post("/admin/users/<int:uid>/restore")
@login_required
def admin_user_restore(uid: int):
    if not getattr(current_user, "is_admin", False):
        abort(403)

    u = User.query.get(uid)
    if not u:
        flash("Nie znaleziono użytkownika.", "error")
        return redirect("/admin/users?all=1")

    if getattr(u, "is_admin", False):
        flash("Nie można przywracać kont administratorów.", "error")
        return redirect("/admin/users?all=1")

    if getattr(u, "email_confirmed", True):
        flash("To konto jest już aktywne.", "ok")
        return redirect("/admin/users?all=1")

    email = getattr(u, "email", "") or ""
    tmp_pass = _gen_temp_password()

    # przywróć konto
    u.is_active_flag = True
    u.deleted_at = None

    # ustaw nowe hasło tymczasowe (bo przy delete ustawiasz password_hash='DELETED')
    try:
        u.set_password(tmp_pass)
    except Exception:
        # fallback: jeśli model nie ma set_password (nie powinno się zdarzyć)
        pass

    subject = "Przywrócono konto InvestLab"
    body = (
        "Twoje konto InvestLab zostało przywrócone przez administratora.\n\n"
        f"Hasło tymczasowe: {tmp_pass}\n\n"
        "Zaloguj się i zmień hasło (jeśli masz taką opcję w panelu).\n"
        "Pozdrawiamy,\nInvestLab"
    )
    sent = send_email(email, subject, body) if email else False

    try:
        db.session.add(AdminAudit(
            admin_user_id=getattr(current_user, "id", None),
            admin_email=getattr(current_user, "email", None),
            action="restore_user_done",
            target_user_id=uid,
            target_email=email,
            ip_hash=_ip_hash(),
            meta=("email_sent=1" if sent else "email_sent=0"),
        ))
        db.session.commit()
        if sent:
            flash(f"Przywrócono konto {email}. Wysłano e-mail z hasłem tymczasowym.", "ok")
        else:
            flash(f"Przywrócono konto {email}. (SMTP nie wysłało maila)", "ok")
    except Exception:
        db.session.rollback()
        flash("Nie udało się przywrócić konta (błąd serwera).", "error")

    return redirect("/admin/users?all=1")
    if getattr(u, "is_admin", False):
        flash("Nie można usuwać kont administratorów.", "error")
        return redirect("/admin/users")

    email = getattr(u, "email", "") or ""
    subject = "Potwierdzenie usunięcia konta InvestLab"
    body = (
        "Twoje konto InvestLab zostało usunięte przez administratora wraz z danymi powiązanymi w systemie.\n\n"
        "Jeżeli uważasz, że to pomyłka, skontaktuj się z nami.\n"
        "Pozdrawiamy,\nInvestLab"
    )
    sent = send_email(email, subject, body) if email else False

    try:
        try:
            LoginEvent.query.filter_by(user_id=uid).delete()
        except Exception:
            pass

        # ✅ Soft delete zamiast kasowania rekordu
        u.is_active_flag = False
        u.deleted_at = datetime.now(timezone.utc)
        # dodatkowa blokada logowania (na wypadek pominięcia checka)
        u.password_hash = "DELETED"

        # ✅ Audit
        db.session.add(AdminAudit(
            admin_user_id=getattr(current_user, "id", None),
            admin_email=getattr(current_user, "email", None),
            action="delete_user_done",
            target_user_id=uid,
            target_email=email,
            ip_hash=_ip_hash(),
            meta=("email_sent=1" if sent else "email_sent=0"),
        ))

        db.session.commit()
        if sent:
            flash(f"Dezaktywowano konto {email}. Wysłano e-mail.", "ok")
        else:
            flash(f"Dezaktywowano konto {email}.", "ok")
    except Exception:
        db.session.rollback()
        flash("Nie udało się usunąć konta (błąd serwera).", "error")

    return redirect("/admin/users")


@bp.get("/account/delete")
@login_required
def account_delete_get():
    return render_template("account_delete.html", user=current_user)

@bp.post("/account/delete")
@login_required
def account_delete_post():
    if getattr(current_user, "is_admin", False):
        flash("Nie można usuwać kont administratorów z panelu użytkownika.", "error")
        return redirect("/account")

    # wymagamy: hasło + wpisanie własnego e-maila
    password = request.form.get("password") or ""
    confirm = (request.form.get("confirm") or "").strip().lower()
    expected = (getattr(current_user, "email", "") or "").strip().lower()
    if not expected or confirm != expected:
        flash("Aby usunąć konto wpisz dokładnie swój e-mail.", "error")
        return redirect("/account/delete")


    # wymagamy checkboxa nieodwracalności (JS to tylko UX)
    confirm_irrev = (request.form.get("confirm_irreversible") or "") == "1"
    if not confirm_irrev:
        flash("Zaznacz checkbox potwierdzający nieodwracalność operacji.", "error")
        return redirect("/account/delete")

    # sprawdź hasło (musimy użyć tej samej funkcji weryfikacji co login)
    # Szukamy atrybutu/funcji verify_password w modelu; jeśli nie ma, dopasujemy.
    # sprawdź hasło (verify_password jeśli istnieje, w innym razie check_password_hash na password_hash)
    ok = False
    try:
        if hasattr(current_user, "verify_password"):
            ok = bool(current_user.verify_password(password))
        else:
            from werkzeug.security import check_password_hash
            ph = getattr(current_user, "password_hash", None)
            if ph and isinstance(ph, str) and ph not in ("DELETED", ""):
                ok = bool(check_password_hash(ph, password))
    except Exception:
        ok = False

    if not ok:
        flash("Nieprawidłowe hasło. Konto NIE zostało usunięte.", "error")
        return redirect("/account/delete")

    email = getattr(current_user, "email", "") or ""

    # soft delete analogicznie jak admin delete
    try:
        uid = getattr(current_user, "id", None)
        try:
            LoginEvent.query.filter_by(user_id=uid).delete()
        except Exception:
            pass

        u = User.query.get(uid)
        if u:
            u.is_active_flag = False
            u.deleted_at = datetime.now(timezone.utc)
            u.password_hash = "DELETED"
        # ✅ RODO/UX: zwolnij e-mail do ponownej rejestracji (anonimizacja)
        try:
            u.email = _tombstone_email(getattr(u, 'id', 0) or 0)
        except Exception:
            pass
        db.session.commit()
    except Exception:
        db.session.rollback()
        flash("Nie udało się usunąć konta (błąd serwera).", "error")
        return redirect("/account")

    # wyloguj i pokaż komunikat na stronie /login
    try:
        logout_user()
    except Exception:
        pass

    flash(f"Konto {email} zostało skasowane.", "ok")
    return redirect("/login")

@bp.get("/forgot-password")
def forgot_password_get():
    return render_template("forgot_password.html")

@bp.post("/forgot-password")
def forgot_password_post():
    email = (request.form.get("email") or "").strip().lower()

    # Nie ujawniamy czy konto istnieje
    msg_ok = "Jeśli konto istnieje, wysłaliśmy link do resetu hasła."

    if not email:
        flash(msg_ok, "ok")
        return redirect("/login")

    u = User.query.filter_by(email=email).first()
    if not u or not getattr(u, "email_confirmed", True):
        flash(msg_ok, "ok")
        return redirect("/login")

    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    u.reset_token_hash = token_hash
    u.reset_token_expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)
    db.session.commit()

    link = request.host_url.rstrip("/") + f"/reset-password/{token}"
    subject = "Reset hasła InvestLab"
    body = (
        "Otrzymaliśmy prośbę o reset hasła.\n\n"
        f"Ustaw nowe hasło tutaj (link ważny 30 minut):\n{link}\n\n"
        "Jeśli to nie Ty, zignoruj tę wiadomość.\n"
        "Pozdrawiamy,\nInvestLab"
    )
    sent = send_email(email, subject, body)
    if not sent:
        print('[mail] WARN reset email not sent; link=' + str(link))

    flash(msg_ok, "ok")
    return redirect("/login")

@bp.get("/reset-password/<token>")
def reset_password_get(token: str):
    return render_template("reset_password.html", token=token)

@bp.post("/reset-password/<token>")
def reset_password_post(token: str):
    password = request.form.get("password") or ""
    password2 = request.form.get("password2") or ""

    if not password or len(password) < 8:
        flash("Hasło musi mieć min. 8 znaków.", "error")
        return redirect(f"/reset-password/{token}")

    if password != password2:
        flash("Hasła nie są identyczne.", "error")
        return redirect(f"/reset-password/{token}")

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    u = User.query.filter_by(reset_token_hash=token_hash).first()

    if not u:
        flash("Link jest nieprawidłowy lub wygasł.", "error")
        return redirect("/login")

    exp = getattr(u, "reset_token_expires_at", None)
    if not exp or exp < datetime.now(timezone.utc):
        flash("Link jest nieprawidłowy lub wygasł.", "error")
        return redirect("/login")

    u.set_password(password)
    u.reset_token_hash = None
    u.reset_token_expires_at = None
    db.session.commit()

    flash("Hasło zostało zmienione. Możesz się zalogować.", "ok")
    return redirect("/login")
