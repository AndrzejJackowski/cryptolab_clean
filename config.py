import os

class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "CHANGE_ME")
    SQLALCHEMY_DATABASE_URI = (
        os.environ.get("SQLALCHEMY_DATABASE_URI")
        or os.environ.get("DATABASE_URL")
        or "sqlite:///app.db"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    VISITOR_SALT = os.environ.get("VISITOR_SALT", "CHANGE_ME_SALT")
