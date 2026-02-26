import hashlib
from flask import request, current_app
from flask_login import current_user
from auth.models import db, PageView

def _visitor_hash():
    xff = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    ip = xff or request.remote_addr or ""
    ua = request.headers.get("User-Agent", "")
    salt = current_app.config.get("VISITOR_SALT", "")
    raw = (salt + "|" + ip + "|" + ua).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def log_page_view(response):
    try:
        uid = current_user.id if getattr(current_user, "is_authenticated", False) else None
        db.session.add(PageView(
            path=request.path,
            status_code=getattr(response, "status_code", None),
            visitor_hash=_visitor_hash(),
            user_id=uid
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()
    return response
