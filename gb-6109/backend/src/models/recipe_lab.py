from sqlalchemy import JSON, BigInteger, Boolean, Column, Integer, String, Table, UniqueConstraint

from .base import metadata


recipe_streams = Table(
    "recipe_streams",
    metadata,
    Column("stream_key", String(64), primary_key=True),
    Column("current_number", Integer, nullable=False, default=0),
    Column("pager_state", JSON(none_as_null=True), nullable=False),
    Column("budget", Integer, nullable=True),
    Column("keep_baseline", Boolean, nullable=False, default=True),
    Column("created_by", String(48), nullable=False, default="system"),
    Column("created_at", BigInteger, nullable=False),
    Column("updated_at", BigInteger, nullable=False),
)


recipe_query_sessions = Table(
    "recipe_query_sessions",
    metadata,
    Column("query_id", String(128), primary_key=True),
    Column("stream_key", String(64), nullable=False, index=True),
    Column("root_number", Integer, nullable=False, index=True),
    Column("fine_min", Integer, nullable=False),
    Column("fine_max", Integer, nullable=False),
    Column("page_size", Integer, nullable=False),
    Column("status", String(16), nullable=False, index=True, default="active"),
    Column("state", JSON(none_as_null=True), nullable=False),
    Column("owner", String(48), nullable=True, index=True),
    Column("created_at", BigInteger, nullable=False),
    Column("updated_at", BigInteger, nullable=False),
)


recipe_root_events = Table(
    "recipe_root_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("stream_key", String(64), nullable=False, index=True),
    Column("step_number", Integer, nullable=False),
    Column("op", String(32), nullable=False),
    Column("phase", String(16), nullable=True),
    Column("root_number", Integer, nullable=False),
    Column("result", JSON(none_as_null=True), nullable=False),
    Column("actor", String(48), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("stream_key", "step_number", name="uq_recipe_event_step"),
)
