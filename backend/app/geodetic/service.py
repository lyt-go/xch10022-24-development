"""控制点版次、勘误、交接与绘图归档的领域规则。

规则要点（对应业务要求）：

* 每个勘误在**同一事务**内完成"台账查重 → 应用版次 → 追加坐标版 → 生成重绘通知"，
  重复 request_id 只回放原回执，M07 不会被多移动一次；
* 图框必须落在**同一个全局版次**上，且逐点坐标与该版次登记坐标完全一致，
  旧坐标、修正量、实测误差混搭的图框一律拒绝，不能形成有效图框；
* 图件受理结果一旦形成即固定（accepted_at / 受理版次快照不被改写），
  后续勘误只**追加**重绘通知，原受理结果在重启后仍可回查；
* 偏移复算按图件受理时的版次与当前版次逐点计算，旧比例图的依据可复算。
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

from app.geodetic.errors import (
    EditionConflict,
    HandoverConflict,
    InvalidErrata,
    UnknownControlPoint,
    UnknownDrawing,
    UnknownHandover,
    attach_rejection,
)
from app.geodetic.repository import GeodeticRepository

COORD_TOLERANCE = 1e-6  # 米；坐标比对容差，仅用于消除浮点表示误差
VALID_AXES = {"E", "N", "H"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _near(left: float, right: float) -> bool:
    return abs(float(left) - float(right)) <= COORD_TOLERANCE


class GeodeticService:
    def __init__(self, repository: GeodeticRepository) -> None:
        self.repo = repository
        self._bootstrap()

    # ============================================================== 初始化
    def _bootstrap(self) -> None:
        """空库时写入控制点初始版次；已初始化则保持幂等不覆盖。"""
        with self.repo.transaction() as db:
            if self.repo.get_meta(db, "current_edition") is not None:
                return
            now = _now()
            self.repo.set_meta(db, "current_edition", 1)
            self.repo.set_meta(db, "handover_seq", 0)
            self.repo.set_meta(db, "drawing_seq", 0)
            seeds = [
                # code, name, E, N, H, 旧成果来源
                ("M07", "M07 控制点", 500.000, 1000.000, 12.500, "LEGACY-M07-V1"),
                ("M08", "M08 控制点", 612.400, 1008.200, 12.100, "LEGACY-M08-V1"),
            ]
            for code, name, east, north, elevation, source_doc in seeds:
                db.execute(
                    "INSERT INTO control_points(code, name, created_at) VALUES (?,?,?)",
                    (code, name, now),
                )
                db.execute(
                    "INSERT INTO point_versions(code, version_no, east, north, elevation, "
                    "effective_edition, basis, source_doc, handover_id, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (code, 1, east, north, elevation, 1, "初始测绘成果", source_doc, None, now),
                )
            self.repo.append_event(db, "bootstrap", {"edition": 1, "points": ["M07", "M08"]}, now)

    # ============================================================== 查询
    def current_edition(self) -> int:
        with self.repo.transaction() as db:
            return int(self.repo.get_meta(db, "current_edition"))

    def list_points(self) -> list[dict[str, Any]]:
        with self.repo.transaction() as db:
            rows = db.execute(
                "SELECT code, name FROM control_points ORDER BY code"
            ).fetchall()
            return [dict(row) for row in rows]

    def point_versions(self, code: str) -> list[dict[str, Any]]:
        with self.repo.transaction() as db:
            self._require_point(db, code)
            rows = db.execute(
                "SELECT code, version_no, east, north, elevation, effective_edition, "
                "basis, source_doc, handover_id, created_at "
                "FROM point_versions WHERE code=? ORDER BY version_no",
                (code,),
            ).fetchall()
            return [dict(row) for row in rows]

    def effective_version(self, db, code: str, edition: int) -> dict[str, Any]:
        """取某控制点在指定全局版次下生效的坐标版（effective_edition <= edition 取最新）。"""
        row = db.execute(
            "SELECT code, version_no, east, north, elevation, effective_edition, "
            "basis, source_doc, handover_id "
            "FROM point_versions WHERE code=? AND effective_edition<=? "
            "ORDER BY effective_edition DESC, version_no DESC LIMIT 1",
            (code, edition),
        ).fetchone()
        if row is None:
            raise UnknownControlPoint(f"控制点 {code} 在版次 {edition} 尚无可用坐标版")
        return dict(row)

    def list_handovers(self) -> list[dict[str, Any]]:
        with self.repo.transaction() as db:
            rows = db.execute(
                "SELECT * FROM handovers ORDER BY id"
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["points"] = [
                    dict(p)
                    for p in db.execute(
                        "SELECT point_code, version_no, source_doc, basis_note "
                        "FROM handover_points WHERE handover_id=? ORDER BY point_code",
                        (row["id"],),
                    ).fetchall()
                ]
                result.append(item)
            return result

    def list_errata(self) -> list[dict[str, Any]]:
        with self.repo.transaction() as db:
            return [
                dict(row)
                for row in db.execute("SELECT * FROM errata ORDER BY id").fetchall()
            ]

    def list_drawings(self) -> list[dict[str, Any]]:
        with self.repo.transaction() as db:
            drawings = [
                self._hydrate_drawing(db, dict(row))
                for row in db.execute("SELECT * FROM drawings ORDER BY id").fetchall()
            ]
            return drawings

    def get_drawing(self, archive_no: str) -> dict[str, Any]:
        with self.repo.transaction() as db:
            row = db.execute(
                "SELECT * FROM drawings WHERE archive_no=?", (archive_no,)
            ).fetchone()
            if row is None:
                raise UnknownDrawing(f"图件 {archive_no} 不存在")
            return self._hydrate_drawing(db, dict(row))

    def list_events(self) -> list[dict[str, Any]]:
        with self.repo.transaction() as db:
            return [
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "payload": _safe_json(row["payload_json"]),
                    "created_at": row["created_at"],
                }
                for row in db.execute("SELECT * FROM domain_events ORDER BY id").fetchall()
            ]

    def _hydrate_drawing(self, db, drawing: dict[str, Any]) -> dict[str, Any]:
        drawing["frame"] = _safe_json(drawing.pop("frame_json"))
        drawing["redraw_notices"] = [
            {
                "id": row["id"],
                "errata_id": row["errata_id"],
                "created_edition": row["created_edition"],
                "reason": row["reason"],
                "delta": _safe_json(row["delta_json"]),
                "created_at": row["created_at"],
            }
            for row in db.execute(
                "SELECT * FROM redraw_notices WHERE drawing_id=? ORDER BY id",
                (drawing["id"],),
            ).fetchall()
        ]
        drawing["publishable"] = bool(drawing["publishable"])
        return drawing

    # ============================================================== 交接
    def register_handover(
        self,
        *,
        handover_no: str,
        title: str,
        basis_doc: str,
        points: list[dict[str, Any]],
        retroactive: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        """登记交接单；retroactive=True 表示对旧成果及其修订依据的事后追认。"""
        now = _now()
        with self.repo.transaction() as db:
            existing = db.execute(
                "SELECT id FROM handovers WHERE handover_no=?", (handover_no,)
            ).fetchone()
            if existing:
                raise HandoverConflict(f"交接单 {handover_no} 已存在，不能重复登记")
            handover_id = self.repo.next_seq(db, "handover_seq")
            db.execute(
                "INSERT INTO handovers(id, handover_no, title, basis_doc, retroactive, note, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (handover_id, handover_no, title, basis_doc, int(bool(retroactive)), note, now),
            )
            enriched = []
            for item in points:
                code = str(item["point_code"])
                version_no = int(item["version_no"])
                version = self._require_point_version(db, code, version_no)
                source_doc = str(item.get("source_doc") or version["source_doc"])
                basis_note = str(item.get("basis_note") or "")
                db.execute(
                    "INSERT INTO handover_points(handover_id, point_code, version_no, source_doc, basis_note) "
                    "VALUES (?,?,?,?,?)",
                    (handover_id, code, version_no, source_doc, basis_note),
                )
                # 把交接依据回写到对应坐标版，形成"旧成果 → 修订依据"的可追溯链。
                db.execute(
                    "UPDATE point_versions SET handover_id=? WHERE code=? AND version_no=? "
                    "AND handover_id IS NULL",
                    (handover_id, code, version_no),
                )
                enriched.append(
                    {
                        "point_code": code,
                        "version_no": version_no,
                        "source_doc": source_doc,
                        "basis_note": basis_note,
                    }
                )
            handover = {
                "id": handover_id,
                "handover_no": handover_no,
                "title": title,
                "basis_doc": basis_doc,
                "retroactive": bool(retroactive),
                "note": note,
                "points": enriched,
                "created_at": now,
            }
            self.repo.append_event(db, "handover_registered", handover, now)
            return handover

    # ============================================================== 勘误
    def register_errata(
        self,
        *,
        request_id: str,
        point_code: str,
        axis: str,
        delta: float,
        basis_doc: str,
        measured_error: float | None = None,
    ) -> dict[str, Any]:
        """登记并应用一次勘误；相同 request_id 重发只回放原回执（幂等）。"""
        axis = (axis or "").strip().upper()
        if axis not in VALID_AXES:
            raise InvalidErrata(f"勘误轴向必须是 {sorted(VALID_AXES)} 之一，收到：{axis!r}")
        try:
            delta = float(delta)
        except (TypeError, ValueError) as exc:
            raise InvalidErrata("修正量 delta 必须是数值（米）") from exc
        if _near(delta, 0.0):
            raise InvalidErrata("修正量为 0，不构成有效勘误")
        if not basis_doc or not str(basis_doc).strip():
            raise InvalidErrata("勘误必须提供修订依据文件 basis_doc")

        with self.repo.transaction(
            after_commit=lambda: self.repo.maybe_crash_after_commit(request_id)
        ) as db:
            # 1) 同事务查重：命中即回放，绝不二次应用。
            cached = self.repo.find_ledger(db, request_id)
            if cached is not None:
                cached["replayed"] = True
                # 回放路径没有新写入，不能再次触发"提交后崩溃"。
                self.repo.disarm_crash(request_id)
                return cached

            self._require_point(db, point_code)
            current_edition = int(self.repo.get_meta(db, "current_edition"))
            current = self.effective_version(db, point_code, current_edition)
            corrected = {
                "E": current["east"],
                "N": current["north"],
                "H": current["elevation"],
            }
            corrected[axis] += delta
            corrected_east, corrected_north = corrected["E"], corrected["N"]

            new_edition = current_edition + 1
            new_version_no = int(current["version_no"]) + 1
            errata_id = int(
                db.execute("SELECT COALESCE(MAX(id),0)+1 AS next_id FROM errata").fetchone()["next_id"]
            )
            now = _now()
            db.execute(
                "INSERT INTO errata(id, request_id, point_code, axis, delta, corrected_east, "
                "corrected_north, measured_error, basis_doc, applied_edition, duplicate_of, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    errata_id, request_id, point_code, axis, delta,
                    corrected_east, corrected_north, measured_error,
                    basis_doc, new_edition, None, now,
                ),
            )
            db.execute(
                "INSERT INTO point_versions(code, version_no, east, north, elevation, "
                "effective_edition, basis, source_doc, handover_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    point_code, new_version_no, corrected_east, corrected_north,
                    corrected["H"], new_edition,
                    f"勘误 {request_id}（{axis} 向 {delta:+.3f}m）", basis_doc, None, now,
                ),
            )
            self.repo.set_meta(db, "current_edition", new_edition)

            # 2) 对所有已受理、仍依据旧版次的图件追加（不重复）重绘通知。
            affected_drawings = db.execute(
                "SELECT id, archive_no, basis_edition FROM drawings "
                "WHERE status='accepted' AND basis_edition<? ORDER BY id",
                (new_edition,),
            ).fetchall()
            notices = []
            for drawing in affected_drawings:
                already = db.execute(
                    "SELECT 1 FROM redraw_notices WHERE drawing_id=? AND errata_id=?",
                    (drawing["id"], errata_id),
                ).fetchone()
                if already:
                    continue
                reason = (
                    f"图件 {drawing['archive_no']} 依据版次 {drawing['basis_edition']}，"
                    f"控制点 {point_code} 已在版次 {new_edition} 完成勘误，原图框不再可发布，须按新点位补图重绘"
                )
                db.execute(
                    "INSERT INTO redraw_notices(drawing_id, errata_id, created_edition, reason, delta_json, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        drawing["id"], errata_id, new_edition, reason,
                        self.repo._dumps(
                            {"point_code": point_code, "axis": axis, "delta": delta}
                        ),
                        now,
                    ),
                )
                db.execute(
                    "UPDATE drawings SET publishable=0 WHERE id=?", (drawing["id"],)
                )
                notices.append({"drawing_id": drawing["id"], "archive_no": drawing["archive_no"]})

            receipt = {
                "ok": True,
                "replayed": False,
                "errata_id": errata_id,
                "request_id": request_id,
                "point_code": point_code,
                "axis": axis,
                "delta": delta,
                "measured_error": measured_error,
                "basis_doc": basis_doc,
                "applied_edition": new_edition,
                "new_version_no": new_version_no,
                "corrected": {
                    "east": corrected_east,
                    "north": corrected_north,
                    "elevation": corrected["H"],
                },
                "redraw_for": notices,
                "created_at": now,
            }
            self.repo.save_ledger(db, request_id, "errata", receipt, now)
            self.repo.append_event(
                db,
                "errata_applied",
                {
                    "errata_id": errata_id,
                    "request_id": request_id,
                    "point_code": point_code,
                    "axis": axis,
                    "delta": delta,
                    "edition": new_edition,
                    "redraw_for": notices,
                },
                now,
            )
            return receipt

    # ============================================================== 图件归档
    def submit_drawing(
        self,
        *,
        title: str,
        scale: str,
        basis_edition: int,
        frame: list[dict[str, Any]],
        handover_id: int | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """提交比例图归档；通过版次一致性校验才受理，否则拒收并在同一事务留痕。"""
        now = _now()
        with self.repo.transaction(
            after_commit=lambda: self.repo.maybe_crash_after_commit(request_id),
            # 拒收是业务结论而非系统故障，拒收记录必须与校验在同一事务内提交留痕。
            commit_on=(EditionConflict, HandoverConflict, UnknownHandover),
        ) as db:
            if request_id:
                cached = self.repo.find_ledger(db, request_id)
                if cached is not None:
                    cached["replayed"] = True
                    # 回放路径没有新写入，撤防崩溃钩子，避免重放时再次"重启"。
                    self.repo.disarm_crash(request_id)
                    return cached

            current_edition = int(self.repo.get_meta(db, "current_edition"))
            try:
                basis_edition = int(basis_edition)
                if basis_edition < 1 or basis_edition > current_edition:
                    raise EditionConflict(
                        f"声明版次 {basis_edition} 超出有效范围 1..{current_edition}"
                    )
                self._validate_frame(db, basis_edition, frame)
                if handover_id is not None:
                    self._validate_handover_basis(db, handover_id, basis_edition, frame)
            except (EditionConflict, HandoverConflict, UnknownHandover) as error:
                # 拒收与留痕在同一事务：混搭图框不能成为有效图框，但拒收原因可回查。
                rejection = self._persist_rejection(
                    db, title=title, scale=scale, basis_edition=basis_edition,
                    frame=frame, reason=str(error), handover_id=handover_id, now=now,
                )
                self.repo.disarm_crash(request_id)
                raise attach_rejection(error, rejection) from error

            seq = self.repo.next_seq(db, "drawing_seq")
            archive_no = f"DRAW-GEO-{seq:04d}"
            stale = basis_edition < current_edition
            drawing_id = int(
                db.execute("SELECT COALESCE(MAX(id),0)+1 AS next_id FROM drawings").fetchone()["next_id"]
            )
            db.execute(
                "INSERT INTO drawings(id, archive_no, title, scale, basis_edition, handover_id, "
                "frame_json, status, publishable, rejection_reason, accepted_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    drawing_id, archive_no, title, scale, basis_edition, handover_id,
                    self.repo._dumps(frame), "accepted", 0 if stale else 1, "", now, now,
                ),
            )

            # 旧版次受理：保留受理结果，同时明确补图依据。
            attached = []
            if stale:
                errata_rows = db.execute(
                    "SELECT id, point_code, axis, delta, applied_edition FROM errata "
                    "WHERE applied_edition>? ORDER BY id",
                    (basis_edition,),
                ).fetchall()
                for errata in errata_rows:
                    if not any(pt["point_code"] == errata["point_code"] for pt in frame):
                        continue
                    reason = (
                        f"图件 {archive_no} 按版次 {basis_edition} 受理，但控制点 "
                        f"{errata['point_code']} 已在版次 {errata['applied_edition']} 勘误"
                        f"（{errata['axis']} 向 {errata['delta']:+.3f}m），原比例与点位依据须按新点位补图重绘"
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO redraw_notices(drawing_id, errata_id, created_edition, "
                        "reason, delta_json, created_at) VALUES (?,?,?,?,?,?)",
                        (
                            drawing_id, errata["id"], errata["applied_edition"], reason,
                            self.repo._dumps(
                                {
                                    "point_code": errata["point_code"],
                                    "axis": errata["axis"],
                                    "delta": errata["delta"],
                                }
                            ),
                            now,
                        ),
                    )
                    attached.append(errata["id"])

            result = {
                "ok": True,
                "replayed": False,
                "archive_no": archive_no,
                "drawing_id": drawing_id,
                "status": "accepted",
                "basis_edition": basis_edition,
                "current_edition": current_edition,
                "publishable": not stale,
                "redraw_required": stale,
                "redraw_notice_errata": attached,
                "accepted_at": now,
                "frame_check": "同一版次、逐点坐标一致，图框有效",
            }
            if request_id:
                self.repo.save_ledger(db, request_id, "drawing", result, now)
            self.repo.append_event(
                db,
                "drawing_accepted",
                {
                    "archive_no": archive_no,
                    "basis_edition": basis_edition,
                    "current_edition": current_edition,
                    "publishable": not stale,
                    "frame_points": [pt["point_code"] for pt in frame],
                },
                now,
            )
            return result

    def reject_drawing(
        self,
        *,
        title: str,
        scale: str,
        basis_edition: int,
        frame: list[dict[str, Any]],
        reason: str,
        handover_id: int | None = None,
    ) -> dict[str, Any]:
        """拒收留痕（独立入口）：混搭图框不能成为有效图框，但拒收原因要可回查。"""
        now = _now()
        with self.repo.transaction() as db:
            return self._persist_rejection(
                db, title=title, scale=scale, basis_edition=basis_edition,
                frame=frame, reason=reason, handover_id=handover_id, now=now,
            )

    def _persist_rejection(
        self, db, *, title: str, scale: str, basis_edition: int,
        frame: list[dict[str, Any]], reason: str,
        handover_id: int | None, now: str,
    ) -> dict[str, Any]:
        """在给定事务内写入拒收记录，保证与触发拒收的校验在同一事务留痕。"""
        seq = self.repo.next_seq(db, "drawing_seq")
        archive_no = f"DRAW-REJ-{seq:04d}"
        drawing_id = int(
            db.execute("SELECT COALESCE(MAX(id),0)+1 AS next_id FROM drawings").fetchone()["next_id"]
        )
        db.execute(
            "INSERT INTO drawings(id, archive_no, title, scale, basis_edition, handover_id, "
            "frame_json, status, publishable, rejection_reason, accepted_at, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                drawing_id, archive_no, title, scale,
                _safe_int(basis_edition), handover_id,
                self.repo._dumps(frame), "rejected", 0, reason, None, now,
            ),
        )
        self.repo.append_event(
            db,
            "drawing_rejected",
            {"archive_no": archive_no, "title": title, "reason": reason, "frame": frame},
            now,
        )
        return {
            "ok": False,
            "archive_no": archive_no,
            "status": "rejected",
            "reason": reason,
        }

    # ============================================================== 复算
    def recompute_offsets(self, archive_no: str) -> dict[str, Any]:
        """按图件受理版次与当前版次逐点复算实际偏移，旧图依据可重算。"""
        with self.repo.transaction() as db:
            row = db.execute(
                "SELECT * FROM drawings WHERE archive_no=?", (archive_no,)
            ).fetchone()
            if row is None:
                raise UnknownDrawing(f"图件 {archive_no} 不存在")
            drawing = dict(row)
            frame = _safe_json(drawing["frame_json"])
            basis_edition = int(drawing["basis_edition"])
            current_edition = int(self.repo.get_meta(db, "current_edition"))
            points = []
            for item in frame:
                code = item["point_code"]
                old_version = self.effective_version(db, code, basis_edition)
                new_version = self.effective_version(db, code, current_edition)
                points.append(
                    {
                        "point_code": code,
                        "basis_version_no": old_version["version_no"],
                        "current_version_no": new_version["version_no"],
                        "east_delta": round(new_version["east"] - old_version["east"], 6),
                        "north_delta": round(new_version["north"] - old_version["north"], 6),
                        "elevation_delta": round(
                            new_version["elevation"] - old_version["elevation"], 6
                        ),
                        "old": {
                            "east": old_version["east"],
                            "north": old_version["north"],
                            "elevation": old_version["elevation"],
                        },
                        "current": {
                            "east": new_version["east"],
                            "north": new_version["north"],
                            "elevation": new_version["elevation"],
                        },
                    }
                )
            return {
                "archive_no": archive_no,
                "title": drawing["title"],
                "scale": drawing["scale"],
                "status": drawing["status"],
                "publishable": bool(drawing["publishable"]),
                "accepted_at": drawing["accepted_at"],
                "basis_edition": basis_edition,
                "current_edition": current_edition,
                "frame_basis": f"版次 {basis_edition} 的 {len(frame)} 个控制点坐标",
                "points": points,
                "redraw_notices": [
                    {
                        "errata_id": n["errata_id"],
                        "created_edition": n["created_edition"],
                        "reason": n["reason"],
                    }
                    for n in self._hydrate_drawing(db, dict(row))["redraw_notices"]
                ],
            }

    def redraw_queue(self) -> list[dict[str, Any]]:
        """需要重绘的旧受理图件清单。"""
        with self.repo.transaction() as db:
            rows = db.execute(
                "SELECT id, archive_no, title, scale, basis_edition, accepted_at "
                "FROM drawings WHERE status='accepted' AND publishable=0 ORDER BY id"
            ).fetchall()
            queue = []
            for row in rows:
                item = dict(row)
                item["notices"] = [
                    dict(n)
                    for n in db.execute(
                        "SELECT errata_id, created_edition, reason FROM redraw_notices "
                        "WHERE drawing_id=? ORDER BY id",
                        (row["id"],),
                    ).fetchall()
                ]
                queue.append(item)
            return queue

    # ============================================================== 内部校验
    def _validate_frame(self, db, edition: int, frame: list[dict[str, Any]]) -> None:
        if not frame:
            raise EditionConflict("图框至少需要一个控制点，空图框无效")
        seen: set[str] = set()
        for item in frame:
            code = str(item.get("point_code", "")).strip()
            if not code:
                raise EditionConflict("图框控制点缺少 point_code")
            if code in seen:
                raise EditionConflict(f"控制点 {code} 在同一图框内重复出现")
            seen.add(code)
            version = self.effective_version(db, code, edition)
            for axis, field in (("east", "east"), ("north", "north"), ("elevation", "elevation")):
                try:
                    given = float(item[field])
                except (KeyError, TypeError, ValueError) as exc:
                    raise EditionConflict(
                        f"控制点 {code} 的 {field} 坐标缺失或不是数值"
                    ) from exc
                if not _near(given, version[field]):
                    raise EditionConflict(
                        f"控制点 {code} 提交坐标 {field}={given} 与版次 {edition} 登记坐标 "
                        f"{version[field]} 不一致：旧坐标、修正量或实测误差不得混搭成有效图框"
                    )

    def _validate_handover_basis(
        self, db, handover_id: int, edition: int, frame: list[dict[str, Any]]
    ) -> None:
        handover = db.execute(
            "SELECT * FROM handovers WHERE id=?", (handover_id,)
        ).fetchone()
        if handover is None:
            raise UnknownHandover(f"交接单 {handover_id} 不存在，无法追认图件依据")
        covered = {
            row["point_code"]: dict(row)
            for row in db.execute(
                "SELECT * FROM handover_points WHERE handover_id=?", (handover_id,)
            ).fetchall()
        }
        for item in frame:
            code = item["point_code"]
            if code not in covered:
                raise HandoverConflict(
                    f"交接单 {handover['handover_no']} 未追认控制点 {code} 的旧成果，图件依据不完整"
                )
            version = self.effective_version(db, code, edition)
            if covered[code]["version_no"] != version["version_no"]:
                raise HandoverConflict(
                    f"控制点 {code} 图框采用第 {version['version_no']} 版，"
                    f"交接单 {handover['handover_no']} 追认的是第 {covered[code]['version_no']} 版，依据版次不一致"
                )

    def _require_point(self, db, code: str) -> dict[str, Any]:
        row = db.execute(
            "SELECT * FROM control_points WHERE code=?", (code,)
        ).fetchone()
        if row is None:
            raise UnknownControlPoint(f"控制点 {code} 不存在")
        return dict(row)

    def _require_point_version(self, db, code: str, version_no: int) -> dict[str, Any]:
        self._require_point(db, code)
        row = db.execute(
            "SELECT * FROM point_versions WHERE code=? AND version_no=?",
            (code, version_no),
        ).fetchone()
        if row is None:
            raise UnknownControlPoint(f"控制点 {code} 不存在第 {version_no} 版坐标")
        return dict(row)


def _safe_json(raw: str) -> Any:
    return json.loads(raw)


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1
