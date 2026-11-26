from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


# executescript 只能建新表，改已存在的表必须 ALTER TABLE；这里集中登记增量列。
_COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("digests", "buyer_vid", "TEXT NOT NULL DEFAULT ''"),
    ("digests", "quota_kind", "TEXT NOT NULL DEFAULT 'free'"),
)

_INDEX_MIGRATIONS: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_digests_vid ON digests (buyer_vid)",
    "CREATE INDEX IF NOT EXISTS idx_digests_date ON digests (local_date)",
)


class Database:
    def __init__(self, path: str | Path, schema_path: str | Path | None = None) -> None:
        self.path = Path(path)
        self.schema_path = Path(schema_path) if schema_path else Path(__file__).parents[1] / "schema.sql"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        # 调度线程和请求线程会并发写；WAL + busy_timeout 避免 "database is locked"
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(self.schema_path.read_text(encoding="utf-8"))
        self._migrate()

    def _migrate(self) -> None:
        """补齐老库缺少的列和索引，保证从旧版本升级时不用删数据。"""
        with self._connect() as connection:
            for table, column, ddl in _COLUMN_MIGRATIONS:
                columns = {
                    row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
                }
                if column not in columns:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            for statement in _INDEX_MIGRATIONS:
                connection.execute(statement)

    def get_settings(self) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM settings WHERE id = 1").fetchone()
        if row is None:
            raise RuntimeError("settings table has not been initialized")
        result = dict(row)
        result["topics"] = json.loads(result.pop("topics_json"))
        result["keywords"] = json.loads(result.pop("keywords_json"))
        result["push_enabled"] = bool(result["push_enabled"])
        return result

    def save_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE settings
                SET identity = ?, topics_json = ?, keywords_json = ?, timezone = ?,
                    push_time = ?, push_enabled = ?, updated_at = ?
                WHERE id = 1
                """,
                (
                    settings["identity"],
                    json.dumps(settings["topics"], ensure_ascii=False),
                    json.dumps(settings["keywords"], ensure_ascii=False),
                    settings["timezone"],
                    settings["push_time"],
                    int(settings["push_enabled"]),
                    _now_iso(),
                ),
            )
        return self.get_settings()

    def create_digest(
        self,
        trigger_type: str,
        local_date: str,
        buyer_vid: str = "",
        quota_kind: str = "free",
    ) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO digests (
                    trigger_type, local_date, status, push_status, created_at,
                    buyer_vid, quota_kind
                ) VALUES (?, ?, 'running', 'pending', ?, ?, ?)
                """,
                (trigger_type, local_date, _now_iso(), buyer_vid, quota_kind),
            )
            return int(cursor.lastrowid)

    def complete_digest(
        self,
        digest_id: int,
        content_md: str,
        trace: list[dict[str, Any]],
        push_status: str,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE digests
                SET content_md = ?, trace_json = ?, status = 'completed',
                    push_status = ?, error_message = NULL, completed_at = ?
                WHERE id = ?
                """,
                (
                    content_md,
                    json.dumps(trace, ensure_ascii=False),
                    push_status,
                    _now_iso(),
                    digest_id,
                ),
            )

    def fail_digest(
        self,
        digest_id: int,
        error_message: str,
        trace: list[dict[str, Any]],
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE digests
                SET trace_json = ?, status = 'failed', push_status = 'skipped',
                    error_message = ?, completed_at = ?
                WHERE id = ?
                """,
                (json.dumps(trace, ensure_ascii=False), error_message, _now_iso(), digest_id),
            )

    def get_digest(self, digest_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM digests WHERE id = ?", (digest_id,)).fetchone()
        return dict(row) if row else None

    def list_digests(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM digests ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    # ---- 访客档案（每个浏览器一个 vid） --------------------------------

    def get_profile(self, buyer_vid: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM profiles WHERE buyer_vid = ?", (buyer_vid,)
            ).fetchone()
        if row is None:
            return None
        return _profile_to_settings(dict(row))

    def save_profile(self, buyer_vid: str, settings: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO profiles (
                    buyer_vid, identity, topics_json, keywords_json, timezone,
                    push_time, push_enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(buyer_vid) DO UPDATE SET
                    identity = excluded.identity,
                    topics_json = excluded.topics_json,
                    keywords_json = excluded.keywords_json,
                    timezone = excluded.timezone,
                    push_time = excluded.push_time,
                    push_enabled = excluded.push_enabled,
                    updated_at = excluded.updated_at
                """,
                (
                    buyer_vid,
                    settings["identity"],
                    json.dumps(settings["topics"], ensure_ascii=False),
                    json.dumps(settings["keywords"], ensure_ascii=False),
                    settings["timezone"],
                    settings["push_time"],
                    int(settings["push_enabled"]),
                    _now_iso(),
                ),
            )
        return self.get_profile(buyer_vid) or {}

    # ---- 简报与额度 ----------------------------------------------------

    def list_digests_for_vid(self, buyer_vid: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM digests WHERE buyer_vid = ? ORDER BY id DESC LIMIT ?",
                (buyer_vid, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_completed_digests(self, buyer_vid: str, local_date: str) -> int:
        """当天已经成功交付的简报数，用来判断免费额度用完了没有。"""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total FROM digests
                WHERE buyer_vid = ? AND local_date = ? AND status = 'completed'
                """,
                (buyer_vid, local_date),
            ).fetchone()
        return int(row["total"]) if row else 0

    def add_credits(
        self,
        buyer_vid: str,
        delta: int,
        reason: str,
        order_id: int | None = None,
        digest_id: int | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO credits (buyer_vid, delta, reason, order_id, digest_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (buyer_vid, delta, reason, order_id, digest_id, _now_iso()),
            )

    def credit_balance(self, buyer_vid: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(delta), 0) AS balance FROM credits WHERE buyer_vid = ?",
                (buyer_vid,),
            ).fetchone()
        return int(row["balance"]) if row else 0

    def credit_exists_for_order(self, buyer_vid: str, order_id: int) -> bool:
        """防止同一笔订单被重复「恢复」到同一个浏览器上。"""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM credits
                WHERE buyer_vid = ? AND order_id = ? AND reason IN ('purchase', 'adjust')
                LIMIT 1
                """,
                (buyer_vid, order_id),
            ).fetchone()
        return row is not None

    # ---- 订单 ----------------------------------------------------------

    def create_order(
        self,
        out_trade_no: str,
        buyer_vid: str,
        sku_id: str,
        amount_cents: int,
        credits: int,
    ) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO orders (
                    out_trade_no, buyer_vid, sku_id, amount_cents, credits,
                    status, created_at
                ) VALUES (?, ?, ?, ?, ?, 'created', ?)
                """,
                (out_trade_no, buyer_vid, sku_id, amount_cents, credits, _now_iso()),
            )
            return int(cursor.lastrowid)

    def get_order(self, out_trade_no: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE out_trade_no = ?", (out_trade_no,)
            ).fetchone()
        return dict(row) if row else None

    def list_orders(self, buyer_vid: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM orders WHERE buyer_vid = ? ORDER BY id DESC LIMIT ?",
                (buyer_vid, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_order_paid(
        self,
        out_trade_no: str,
        alipay_trade_no: str = "",
        notify_payload: str = "",
    ) -> bool:
        """幂等标记已支付：只有第一次把 status 从非 paid 改成 paid 才返回 True。"""
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE orders
                SET status = 'paid', alipay_trade_no = ?, notify_payload = ?, paid_at = ?
                WHERE out_trade_no = ? AND status <> 'paid'
                """,
                (alipay_trade_no, notify_payload, _now_iso(), out_trade_no),
            )
            return cursor.rowcount == 1

    def close_order(self, out_trade_no: str, status: str = "closed") -> None:
        if status not in ("closed", "failed"):
            raise ValueError(f"unsupported order status: {status}")
        with self._connect() as connection:
            connection.execute(
                "UPDATE orders SET status = ? WHERE out_trade_no = ? AND status = 'created'",
                (status, out_trade_no),
            )


def _profile_to_settings(row: dict[str, Any]) -> dict[str, Any]:
    """把 profiles 行转成和 get_settings() 完全一样的形状，方便上层共用一套代码。"""
    result = dict(row)
    result["topics"] = json.loads(result.pop("topics_json"))
    result["keywords"] = json.loads(result.pop("keywords_json"))
    result["push_enabled"] = bool(result["push_enabled"])
    return result


