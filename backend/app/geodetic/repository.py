"""控制点领域的 SQLite 仓储。

与通用模块库（``workbench.sqlite3``）物理隔离，避免影响既有 18 个业务模块。
关键设计：

1. 幂等台账 ``request_ledger`` 与业务写入在**同一个事务**里提交，
   重复请求在事务内先查台账，命中即直接回放原回执，绝不二次生效；
2. 每次提交追加 ``domain_events`` 审计事件，重启后可按事件顺序回查；
3. ``crash_after_commit`` 钩子在事务提交成功之后、回执返回之前抛错，
   用于复现"服务重启、回执丢失"，验证落盘数据不丢、重发不重复生效。
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Iterator


class CommitLostError(RuntimeError):
    """事务已提交、但进程在返回回执前崩溃（测试钩子抛出）。"""


class GeodeticRepository:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(
            path
            or os.environ.get("GEODETIC_DB", "runtime/geodetic_control.sqlite3")
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 记录"下一次携带该请求号的事务提交后立即崩溃"，用后即焚。
        self._crash_once: set[str] = set()
        self._crash_next = False
        with self.transaction() as db:
            self._create_schema(db)

    # ------------------------------------------------------------------ 连接
    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def transaction(self, after_commit=None, commit_on: tuple[type[Exception], ...] = ()) -> Iterator[sqlite3.Connection]:
        """打开一个立即写事务。

        commit_on：声明的异常类型向外抛出时，事务仍正常提交（用于"拒收留痕"这类
        业务失败但审计记录必须落盘的场景）；其余异常一律回滚。
        """
        db = self.connect()
        error: Exception | None = None
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except Exception as exc:
            if isinstance(exc, commit_on):
                db.commit()
                error = exc
            else:
                db.rollback()
                raise
        finally:
            # 先归还连接；after_commit 抛出异常时事务也已落盘，无法回滚。
            db.close()
        if error is not None:
            raise error
        if after_commit is not None:
            after_commit()

    # -------------------------------------------------------------- 崩溃注入
    def crash_after_commit(self, request_id: str | None = None) -> None:
        """登记一次"提交后崩溃"。

        - 传入 request_id：仅当该事务幂等台账写入了此请求号时触发；
        - 不传：下一次任意事务提交后触发。
        """
        if request_id is None:
            self._crash_next = True
        else:
            self._crash_once.add(request_id)

    def disarm_crash(self, request_id: str | None = None) -> None:
        """撤防尚未触发的崩溃钩子（如命中幂等回放、本次无新写入时）。"""
        if request_id is None:
            self._crash_next = False
        else:
            self._crash_once.discard(request_id)

    def maybe_crash_after_commit(self, request_id: str | None) -> None:
        """事务提交成功后调用；命中钩子则模拟进程被杀（数据已落盘，不可回滚）。"""
        hit = self._crash_next or (request_id is not None and request_id in self._crash_once)
        if not hit:
            return
        self._crash_next = False
        if request_id is not None:
            self._crash_once.discard(request_id)
        raise CommitLostError(
            f"模拟服务重启：请求 {request_id or '(未编号)'} 的事务已落盘，回执尚未返回"
        )

    # ---------------------------------------------------------------- 建表
    @staticmethod
    def _create_schema(db: sqlite3.Connection) -> None:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS control_points (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            -- 同一控制点的每个坐标版次一行；effective_edition 为该版次开始生效的全局版次。
            CREATE TABLE IF NOT EXISTS point_versions (
                code TEXT NOT NULL,
                version_no INTEGER NOT NULL,
                east REAL NOT NULL,
                north REAL NOT NULL,
                elevation REAL NOT NULL,
                effective_edition INTEGER NOT NULL,
                basis TEXT NOT NULL,
                source_doc TEXT NOT NULL,
                handover_id INTEGER,
                created_at TEXT NOT NULL,
                PRIMARY KEY (code, version_no),
                FOREIGN KEY (code) REFERENCES control_points(code)
            );

            CREATE TABLE IF NOT EXISTS handovers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                handover_no TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                basis_doc TEXT NOT NULL,
                retroactive INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS handover_points (
                handover_id INTEGER NOT NULL,
                point_code TEXT NOT NULL,
                version_no INTEGER NOT NULL,
                source_doc TEXT NOT NULL,
                basis_note TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (handover_id, point_code),
                FOREIGN KEY (handover_id) REFERENCES handovers(id)
            );

            CREATE TABLE IF NOT EXISTS errata (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_id TEXT NOT NULL UNIQUE,
                point_code TEXT NOT NULL,
                axis TEXT NOT NULL,
                delta REAL NOT NULL,
                corrected_east REAL NOT NULL,
                corrected_north REAL NOT NULL,
                measured_error REAL,
                basis_doc TEXT NOT NULL,
                applied_edition INTEGER NOT NULL,
                duplicate_of INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY (point_code) REFERENCES control_points(code)
            );

            -- 幂等请求台账：request_id 唯一，与业务行同事务提交。
            CREATE TABLE IF NOT EXISTS request_ledger (
                request_id TEXT PRIMARY KEY,
                request_kind TEXT NOT NULL,
                created_at TEXT NOT NULL,
                response_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS drawings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                archive_no TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                scale TEXT NOT NULL,
                basis_edition INTEGER NOT NULL,
                handover_id INTEGER,
                frame_json TEXT NOT NULL,
                status TEXT NOT NULL,
                publishable INTEGER NOT NULL DEFAULT 0,
                rejection_reason TEXT NOT NULL DEFAULT '',
                accepted_at TEXT,
                created_at TEXT NOT NULL
            );

            -- 原图一旦受理，受理结果只追加通知、不改写原记录。
            CREATE TABLE IF NOT EXISTS redraw_notices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                drawing_id INTEGER NOT NULL,
                errata_id INTEGER NOT NULL,
                created_edition INTEGER NOT NULL,
                reason TEXT NOT NULL,
                delta_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (drawing_id, errata_id),
                FOREIGN KEY (drawing_id) REFERENCES drawings(id),
                FOREIGN KEY (errata_id) REFERENCES errata(id)
            );

            CREATE TABLE IF NOT EXISTS domain_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )

    # ---------------------------------------------------------------- 工具
    @staticmethod
    def _dumps(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)

    def append_event(self, db: sqlite3.Connection, kind: str, payload: Any, now: str) -> None:
        db.execute(
            "INSERT INTO domain_events(kind, payload_json, created_at) VALUES (?,?,?)",
            (kind, self._dumps(payload), now),
        )

    def find_ledger(self, db: sqlite3.Connection, request_id: str) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT response_json FROM request_ledger WHERE request_id=?", (request_id,)
        ).fetchone()
        return json.loads(row["response_json"]) if row else None

    def save_ledger(
        self, db: sqlite3.Connection, request_id: str, kind: str, response: Any, now: str
    ) -> None:
        db.execute(
            "INSERT INTO request_ledger(request_id, request_kind, created_at, response_json) "
            "VALUES (?,?,?,?)",
            (request_id, kind, now, self._dumps(response)),
        )

    def get_meta(self, db: sqlite3.Connection, key: str, default: Any = None) -> Any:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_meta(self, db: sqlite3.Connection, key: str, value: Any) -> None:
        db.execute(
            "INSERT INTO meta(key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, self._dumps(value)),
        )

    def next_seq(self, db: sqlite3.Connection, key: str) -> int:
        value = int(self.get_meta(db, key, 0)) + 1
        self.set_meta(db, key, value)
        return value
