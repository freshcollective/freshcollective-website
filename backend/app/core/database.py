from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from .config import settings
from .pool_telemetry import InstrumentedQueuePool, install as _install_pool_telemetry

# Pool size, overflow and timeout are deliberately unchanged by the
# FC-API-12 telemetry work — the point of measuring is to find out why
# fifteen connections are being consumed, not to raise the number until
# the symptom stops. ``poolclass`` only swaps in a subclass that times
# how long an acquisition queued; it does not alter any limit.
engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    poolclass=InstrumentedQueuePool,
)

# Checkout/checkin listeners for peak, saturation and hold duration.
# In-memory arithmetic only — see ``core/pool_telemetry``, which opens
# no connection of its own.
_install_pool_telemetry(engine)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Session:  # type: ignore[return]
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
