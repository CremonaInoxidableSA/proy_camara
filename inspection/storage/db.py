"""Persistencia: SQLite en modo WAL vía SQLAlchemy. Las imágenes van a disco (ver `paths.py`).

Tablas:
- skus: un registro por producto. Cada SKU tiene su propio dataset y sus propias versiones de modelo.
- samples: imágenes de referencia (recorte normalizado + imagen de origen) de un SKU.
- model_versions: cada entrenamiento produce una versión nueva; nunca se sobreescribe otra.
- sessions: una corrida de inspección (en vivo o de imágenes). Los contadores salen de aquí.
- inspections: un registro por PRODUCTO (no por frame). `uid` único => inserción idempotente.
"""
from __future__ import annotations

import datetime as dt
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, create_engine,
                        event, select)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


class Base(DeclarativeBase):
    pass


class Sku(Base):
    __tablename__ = "skus"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    active_model_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    threshold_margin: Mapped[float | None] = mapped_column(Float, nullable=True)  # None => valor por defecto
    threshold_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    edge_ignore_frac: Mapped[float | None] = mapped_column(Float, nullable=True)


class Sample(Base):
    __tablename__ = "samples"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(16), default="good")      # good | defect
    split: Mapped[str] = mapped_column(String(16), default="train")     # train | test
    source: Mapped[str] = mapped_column(String(16))                     # camera | upload | video | inspection
    group_key: Mapped[str] = mapped_column(String(64))                  # misma fuente física (p.ej. un video)
    source_name: Mapped[str] = mapped_column(String(255), default="")
    crop_path: Mapped[str] = mapped_column(String(500))
    source_path: Mapped[str] = mapped_column(String(500), default="")
    segmented: Mapped[bool] = mapped_column(Boolean, default=True)
    rect: Mapped[dict | None] = mapped_column(JSON, nullable=True)      # rectángulo rotado en la imagen de origen
    length_px: Mapped[float | None] = mapped_column(Float, nullable=True)
    width_px: Mapped[float | None] = mapped_column(Float, nullable=True)
    mean_bgr: Mapped[list | None] = mapped_column(JSON, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    pipeline: Mapped[int] = mapped_column(Integer, default=1)           # versión del procesamiento del recorte
    quality: Mapped[dict | None] = mapped_column(JSON, nullable=True)   # nitidez, cobertura, ganancia...


class ModelVersion(Base):
    __tablename__ = "model_versions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku_id: Mapped[int] = mapped_column(ForeignKey("skus.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="training")  # training | ready | failed
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    path: Mapped[str] = mapped_column(String(500), default="")
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    threshold_base: Mapped[float | None] = mapped_column(Float, nullable=True)
    n_train: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")


class InspectionSession(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))              # live | images
    sku_mode: Mapped[str] = mapped_column(String(16))          # auto | fixed
    sku_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(255), default="")
    started_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    ended_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    manual_count: Mapped[int | None] = mapped_column(Integer, nullable=True)  # conteo real del operador
    note: Mapped[str] = mapped_column(Text, default="")
    stats: Mapped[dict] = mapped_column(JSON, default=dict)


class Inspection(Base):
    __tablename__ = "inspections"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uid: Mapped[str] = mapped_column(String(80), unique=True)  # "<session>:<track>" => idempotente
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    track_id: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now, index=True)
    sku_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sku_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    sku_margin: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_version_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    decision: Mapped[str] = mapped_column(String(20), index=True)  # ok | defect | unknown_sku | wrong_sku | no_model | not_inspected
    n_frames: Mapped[int] = mapped_column(Integer, default=0)
    frame_scores: Mapped[list] = mapped_column(JSON, default=list)
    crop_path: Mapped[str] = mapped_column(String(500), default="")
    heatmap_path: Mapped[str] = mapped_column(String(500), default="")
    length_px: Mapped[float | None] = mapped_column(Float, nullable=True)
    width_px: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    review: Mapped[str | None] = mapped_column(String(16), nullable=True)  # good | defect (verdad del operador)
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(32), nullable=True)  # motivo de not_inspected
    quality: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # calidad del cuadro de evidencia


class Database:
    def __init__(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(self.engine, "connect")
        def _pragmas(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        Base.metadata.create_all(self.engine)
        self._migrate()
        self._factory = sessionmaker(self.engine, expire_on_commit=False)
        self.write_lock = threading.Lock()

    # columnas agregadas después de la primera versión: SQLite no las crea con create_all
    _ADDED_COLUMNS = (("samples", "pipeline", "INTEGER DEFAULT 1"), ("samples", "quality", "JSON"),
                      ("inspections", "reason", "VARCHAR(32)"), ("inspections", "quality", "JSON"))

    def _migrate(self) -> None:
        with self.engine.begin() as conn:
            for table, col, ddl in self._ADDED_COLUMNS:
                cols = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
                if col not in cols:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    @contextmanager
    def session(self) -> Iterator[Session]:
        s = self._factory()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    def insert_inspection(self, rec: Inspection) -> tuple[Inspection, bool]:
        """Inserta un registro de producto. Si el uid ya existe devuelve el existente (idempotente)."""
        with self.write_lock:
            try:
                with self.session() as s:
                    s.add(rec)
                    s.flush()
                    return rec, True
            except IntegrityError:
                with self.session() as s:
                    return s.scalars(select(Inspection).where(Inspection.uid == rec.uid)).one(), False

    def dispose(self) -> None:
        self.engine.dispose()
