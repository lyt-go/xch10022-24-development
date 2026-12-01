"""控制点版次领域的单元测试：

覆盖幂等勘误、版次一致性校验、受理结果保留、重启恢复、交接追认与偏移复算。
直接运行：cd backend && python -m unittest app.tests.test_geodetic -v
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.geodetic.errors import EditionConflict, HandoverConflict, InvalidErrata
from app.geodetic.repository import CommitLostError, GeodeticRepository
from app.geodetic.service import GeodeticService

M07_OLD = {"point_code": "M07", "east": 500.0, "north": 1000.0, "elevation": 12.5}
M08_OLD = {"point_code": "M08", "east": 612.4, "north": 1008.2, "elevation": 12.1}
M07_NEW = {"point_code": "M07", "east": 500.0, "north": 1000.3, "elevation": 12.5}
M08_NEW = {"point_code": "M08", "east": 612.4, "north": 1008.2, "elevation": 12.1}


class GeodeticTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "geo.sqlite3"
        self.service = GeodeticService(GeodeticRepository(self.db_path))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def restart(self) -> GeodeticService:
        """模拟服务重启：丢弃内存对象，用同一库文件重建。"""
        return GeodeticService(GeodeticRepository(self.db_path))

    def register_legacy_handover(self, service: GeodeticService | None = None) -> dict:
        service = service or self.service
        return service.register_handover(
            handover_no="HO-2026-001",
            title="M07/M08 旧测绘成果交接追认",
            basis_doc="REV-M07-2026-12",
            retroactive=True,
            note="追认旧版控制点成果及其修订依据",
            points=[
                {"point_code": "M07", "version_no": 1, "source_doc": "LEGACY-M07-V1"},
                {"point_code": "M08", "version_no": 1, "source_doc": "LEGACY-M08-V1"},
            ],
        )

    # ------------------------------------------------------------ 1. 基础版次
    def test_bootstrap_seeds_edition_one(self) -> None:
        self.assertEqual(self.service.current_edition(), 1)
        versions = self.service.point_versions("M07")
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["north"], 1000.0)

    def test_restart_recovers_state(self) -> None:
        self.register_legacy_handover()
        restarted = self.restart()
        self.assertEqual(restarted.current_edition(), 1)
        handovers = restarted.list_handovers()
        self.assertEqual(len(handovers), 1)
        self.assertEqual(handovers[0]["handover_no"], "HO-2026-001")
        self.assertTrue(handovers[0]["retroactive"])

    # ------------------------------------------------------------ 2. 勘误幂等
    def test_errata_applies_once_and_replays(self) -> None:
        receipt = self.service.register_errata(
            request_id="REQ-M07-001",
            point_code="M07",
            axis="N",
            delta=0.3,
            basis_doc="REV-M07-2026-12",
            measured_error=0.31,
        )
        self.assertFalse(receipt["replayed"])
        self.assertEqual(receipt["applied_edition"], 2)
        self.assertAlmostEqual(receipt["corrected"]["north"], 1000.3)
        # M07 现在应有两个版次。
        self.assertEqual(len(self.service.point_versions("M07")), 2)

        # 同一请求号再次送达：回放回执，不产生新版次。
        replay = self.service.register_errata(
            request_id="REQ-M07-001",
            point_code="M07",
            axis="N",
            delta=0.3,
            basis_doc="REV-M07-2026-12",
            measured_error=0.31,
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["errata_id"], receipt["errata_id"])
        self.assertEqual(len(self.service.point_versions("M07")), 2)
        self.assertEqual(len(self.service.list_errata()), 1)
        self.assertEqual(self.service.current_edition(), 2)

    def test_zero_delta_rejected(self) -> None:
        with self.assertRaises(InvalidErrata):
            self.service.register_errata(
                request_id="REQ-BAD", point_code="M07", axis="N",
                delta=0.0, basis_doc="REV-X",
            )

    # ------------------------------------------------------------ 3. 图框一致性
    def test_mixed_frame_is_rejected_and_logged(self) -> None:
        # 先应用勘误使全局版次升到 2。
        self.service.register_errata(
            request_id="REQ-M07-001", point_code="M07", axis="N",
            delta=0.3, basis_doc="REV-M07-2026-12", measured_error=0.31,
        )
        # 混搭：声明新版次 2，却塞旧 M07 坐标。
        with self.assertRaises(EditionConflict):
            self.service.submit_drawing(
                title="混搭图框", scale="1:200", basis_edition=2,
                frame=[M07_OLD, M08_NEW],
            )
        drawings = self.service.list_drawings()
        rejected = [d for d in drawings if d["status"] == "rejected"]
        self.assertEqual(len(rejected), 1)
        self.assertIn("不一致", rejected[0]["rejection_reason"])

    def test_mixed_error_value_cannot_form_frame(self) -> None:
        # 声明版次 1，但给 M07 北坐标加上实测误差 0.31（不是登记坐标）。
        tampered = {**M07_OLD, "north": 1000.31}
        with self.assertRaises(EditionConflict):
            self.service.submit_drawing(
                title="实测误差混搭", scale="1:200", basis_edition=1,
                frame=[tampered, M08_OLD],
            )

    # ------------------------------------------------------------ 4. 旧受理与重绘
    def test_old_drawing_accepted_then_flagged_for_redraw(self) -> None:
        self.register_legacy_handover()
        handover_id = self.service.list_handovers()[0]["id"]
        accepted = self.service.submit_drawing(
            title="旧版比例图",
            scale="1:200",
            basis_edition=1,
            frame=[M07_OLD, M08_OLD],
            handover_id=handover_id,
            request_id="REQ-DRAW-OLD",
        )
        self.assertTrue(accepted["ok"])
        self.assertTrue(accepted["publishable"])
        archive_no = accepted["archive_no"]

        # 勘误落地后，旧受理自动进入重绘队列，但受理记录仍在。
        self.service.register_errata(
            request_id="REQ-M07-001", point_code="M07", axis="N",
            delta=0.3, basis_doc="REV-M07-2026-12", measured_error=0.31,
        )
        drawing = self.service.get_drawing(archive_no)
        self.assertEqual(drawing["status"], "accepted")
        self.assertFalse(drawing["publishable"])
        self.assertEqual(len(drawing["redraw_notices"]), 1)
        self.assertEqual(drawing["accepted_at"], accepted["accepted_at"])

        queue = self.service.redraw_queue()
        self.assertEqual([item["archive_no"] for item in queue], [archive_no])

    def test_stale_submission_after_errata_is_accepted_with_redraw_basis(self) -> None:
        self.service.register_errata(
            request_id="REQ-M07-001", point_code="M07", axis="N",
            delta=0.3, basis_doc="REV-M07-2026-12",
        )
        result = self.service.submit_drawing(
            title="勘误后仍交旧版", scale="1:200", basis_edition=1,
            frame=[M07_OLD, M08_OLD],
        )
        self.assertTrue(result["ok"])
        self.assertFalse(result["publishable"])
        self.assertTrue(result["redraw_required"])
        self.assertEqual(result["redraw_notice_errata"], [1])

    def test_new_edition_drawing_publishes(self) -> None:
        self.service.register_errata(
            request_id="REQ-M07-001", point_code="M07", axis="N",
            delta=0.3, basis_doc="REV-M07-2026-12",
        )
        result = self.service.submit_drawing(
            title="新版比例图", scale="1:200", basis_edition=2,
            frame=[M07_NEW, M08_NEW],
        )
        self.assertTrue(result["publishable"])

    # ------------------------------------------------------------ 5. 崩溃恢复
    def test_crash_after_commit_then_replay_is_idempotent(self) -> None:
        self.repo_arm = self.service.repo
        self.service.repo.crash_after_commit("REQ-M07-001")
        with self.assertRaises(CommitLostError):
            self.service.register_errata(
                request_id="REQ-M07-001", point_code="M07", axis="N",
                delta=0.3, basis_doc="REV-M07-2026-12", measured_error=0.31,
            )
        # 重启后状态已落盘：版次 2、M07 两版。
        restarted = self.restart()
        self.assertEqual(restarted.current_edition(), 2)
        self.assertEqual(len(restarted.point_versions("M07")), 2)

        # 重发同一勘误：回放，不再移动 M07。
        replay = restarted.register_errata(
            request_id="REQ-M07-001", point_code="M07", axis="N",
            delta=0.3, basis_doc="REV-M07-2026-12", measured_error=0.31,
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(restarted.point_versions("M07")), 2)
        self.assertEqual(restarted.current_edition(), 2)
        north = restarted.point_versions("M07")[-1]["north"]
        self.assertAlmostEqual(north, 1000.3)

    def test_crash_on_drawing_submission_preserves_acceptance(self) -> None:
        self.service.repo.crash_after_commit("REQ-DRAW-1")
        with self.assertRaises(CommitLostError):
            self.service.submit_drawing(
                title="回执丢失的图", scale="1:200", basis_edition=1,
                frame=[M07_OLD, M08_OLD], request_id="REQ-DRAW-1",
            )
        restarted = self.restart()
        replay = restarted.submit_drawing(
            title="回执丢失的图", scale="1:200", basis_edition=1,
            frame=[M07_OLD, M08_OLD], request_id="REQ-DRAW-1",
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(len([d for d in restarted.list_drawings() if d["status"] == "accepted"]), 1)

    # ------------------------------------------------------------ 6. 交接追认
    def test_handover_basis_mismatch_rejected(self) -> None:
        self.register_legacy_handover()
        handover_id = self.service.list_handovers()[0]["id"]
        self.service.register_errata(
            request_id="REQ-M07-001", point_code="M07", axis="N",
            delta=0.3, basis_doc="REV-M07-2026-12",
        )
        # 交接单追认的是 M07 第 1 版，图却用第 2 版坐标。
        with self.assertRaises(HandoverConflict):
            self.service.submit_drawing(
                title="依据不符", scale="1:200", basis_edition=2,
                frame=[M07_NEW, M08_NEW], handover_id=handover_id,
            )

    # ------------------------------------------------------------ 7. 偏移复算
    def test_recompute_offsets_between_editions(self) -> None:
        accepted = self.service.submit_drawing(
            title="待复算旧图", scale="1:200", basis_edition=1,
            frame=[M07_OLD, M08_OLD],
        )
        self.service.register_errata(
            request_id="REQ-M07-001", point_code="M07", axis="N",
            delta=0.3, basis_doc="REV-M07-2026-12",
        )
        offsets = self.service.recompute_offsets(accepted["archive_no"])
        by_code = {p["point_code"]: p for p in offsets["points"]}
        self.assertAlmostEqual(by_code["M07"]["north_delta"], 0.3)
        self.assertAlmostEqual(by_code["M08"]["north_delta"], 0.0)
        self.assertEqual(offsets["basis_edition"], 1)
        self.assertEqual(offsets["current_edition"], 2)
        self.assertEqual(offsets["scale"], "1:200")
        self.assertEqual(len(offsets["redraw_notices"]), 1)


if __name__ == "__main__":
    unittest.main()
