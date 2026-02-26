from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

def utcnow():
    return datetime.now(timezone.utc)

class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(320), unique=True, nullable=False, index=True)
    email_confirmed = db.Column("is_active", db.Boolean, default=True)
    activation_token_hash = db.Column(db.Text, nullable=True)
    activation_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    activation_sent_at = db.Column(db.DateTime(timezone=True), nullable=True)
    activated_at = db.Column(db.DateTime(timezone=True), nullable=True)

    password_hash = db.Column(db.String(255), nullable=False)
    reset_token_hash = db.Column(db.String(255), nullable=True)
    reset_token_expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    is_admin = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    last_login_at = db.Column(db.DateTime(timezone=True), nullable=True)


    # ✅ Soft delete (admin/user)
    is_active_flag = db.Column(db.Boolean, nullable=False, default=True)
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)


    @property
    def is_active(self) -> bool:
        # Flask-Login używa tego do weryfikacji aktywności konta
        return bool(self.is_active_flag) and (self.deleted_at is None)


    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

class LoginEvent(db.Model):
    __tablename__ = "login_events"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    ts = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    ip_hash = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(512), nullable=True)

class PageView(db.Model):
    __tablename__ = "page_views"
    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    path = db.Column(db.String(512), nullable=False)
    status_code = db.Column(db.Integer, nullable=True)
    visitor_hash = db.Column(db.String(64), nullable=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)


class AdminAudit(db.Model):
    __tablename__ = "admin_audit"
    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    admin_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    admin_email = db.Column(db.String(320), nullable=True)

    action = db.Column(db.String(64), nullable=False)  # np. delete_user_done
    target_user_id = db.Column(db.Integer, nullable=True, index=True)
    target_email = db.Column(db.String(320), nullable=True)

    ip_hash = db.Column(db.String(64), nullable=True)
    meta = db.Column(db.String(512), nullable=True)
