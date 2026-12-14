from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

engine = create_engine(
    settings.database_url.get_secret_value(),
    pool_size=3,          # small pool for low RAM
    max_overflow=2,
    pool_timeout=10,
    pool_recycle=1800,    # replace old connections
    pool_pre_ping=True,   # detect dead connections
    hide_parameters=True,  # keep data out of error logs
    connect_args={
        "connect_timeout": 5,
        # Encrypted, no certificate check: for local use only
        "ssl": {"check_hostname": False},
    },
)

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as db:
        yield db