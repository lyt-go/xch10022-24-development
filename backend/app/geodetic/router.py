"""控制点版次领域路由，统一挂在 /api/geodetic 前缀下，与通用资源路由互不干扰。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.geodetic.errors import (
    EditionConflict,
    GeodeticError,
    HandoverConflict,
    InvalidErrata,
    UnknownControlPoint,
    UnknownDrawing,
    UnknownHandover,
)
from app.geodetic.repository import CommitLostError, GeodeticRepository
from app.geodetic.schemas import DrawingPayload, ErrataPayload, HandoverPayload
from app.geodetic.service import GeodeticService

router = APIRouter(prefix="/api/geodetic", tags=["控制点版次与绘图归档"])


def default_service() -> GeodeticService:
    """进程级单例：仓储自带 SQLite 持久化，服务重启后从库文件恢复全部状态。"""
    if not hasattr(default_service, "_instance"):
        default_service._instance = GeodeticService(GeodeticRepository())
    return default_service._instance


def get_service() -> GeodeticService:
    return default_service()


def _raise(error: GeodeticError, status: int = 409) -> None:
    raise HTTPException(status_code=status, detail=str(error))


# --------------------------------------------------------------- 只读接口
@router.get("/state")
def get_state(service: GeodeticService = Depends(get_service)) -> dict:
    return {
        "current_edition": service.current_edition(),
        "points": service.list_points(),
        "drawings_total": len(service.list_drawings()),
        "redraw_queue_size": len(service.redraw_queue()),
    }


@router.get("/points")
def list_points(service: GeodeticService = Depends(get_service)) -> list[dict]:
    return service.list_points()


@router.get("/points/{code}/versions")
def point_versions(code: str, service: GeodeticService = Depends(get_service)) -> list[dict]:
    try:
        return service.point_versions(code)
    except UnknownControlPoint as error:
        _raise(error, 404)


@router.get("/handovers")
def list_handovers(service: GeodeticService = Depends(get_service)) -> list[dict]:
    return service.list_handovers()


@router.get("/errata")
def list_errata(service: GeodeticService = Depends(get_service)) -> list[dict]:
    return service.list_errata()


@router.get("/drawings")
def list_drawings(service: GeodeticService = Depends(get_service)) -> list[dict]:
    return service.list_drawings()


@router.get("/drawings/redraw-queue")
def redraw_queue(service: GeodeticService = Depends(get_service)) -> list[dict]:
    return service.redraw_queue()


@router.get("/drawings/{archive_no}")
def get_drawing(archive_no: str, service: GeodeticService = Depends(get_service)) -> dict:
    try:
        return service.get_drawing(archive_no)
    except UnknownDrawing as error:
        _raise(error, 404)


@router.get("/drawings/{archive_no}/offsets")
def recompute_offsets(archive_no: str, service: GeodeticService = Depends(get_service)) -> dict:
    try:
        return service.recompute_offsets(archive_no)
    except UnknownDrawing as error:
        _raise(error, 404)


@router.get("/events")
def list_events(service: GeodeticService = Depends(get_service)) -> list[dict]:
    return service.list_events()


@router.post("/test/crash-after-commit")
def arm_crash(request_id: str | None = None, service: GeodeticService = Depends(get_service)) -> dict:
    """测试专用：让下一次（或指定请求号的）事务提交成功后立即模拟进程崩溃。

    生产环境（APP_ENV=production）关闭该能力。
    """
    from app.config import settings

    if settings.env == "production":
        raise HTTPException(status_code=404, detail="生产环境不提供崩溃注入能力")
    service.repo.crash_after_commit(request_id)
    return {"ok": True, "armed": True, "request_id": request_id}


# --------------------------------------------------------------- 写入接口
@router.post("/handovers")
def create_handover(payload: HandoverPayload, service: GeodeticService = Depends(get_service)) -> dict:
    try:
        return service.register_handover(
            handover_no=payload.handover_no,
            title=payload.title,
            basis_doc=payload.basis_doc,
            retroactive=payload.retroactive,
            note=payload.note,
            points=[item.model_dump() for item in payload.points],
        )
    except (UnknownControlPoint, HandoverConflict) as error:
        _raise(error)


@router.post("/errata")
def create_errata(payload: ErrataPayload, service: GeodeticService = Depends(get_service)) -> dict:
    try:
        return service.register_errata(
            request_id=payload.request_id,
            point_code=payload.point_code,
            axis=payload.axis,
            delta=payload.delta,
            basis_doc=payload.basis_doc,
            measured_error=payload.measured_error,
        )
    except (InvalidErrata, UnknownControlPoint) as error:
        _raise(error)
    except CommitLostError:
        # 事务已落盘、回执丢失：向调用方返回 503，重发同一 request_id 即可拿到幂等回执。
        raise HTTPException(status_code=503, detail="服务在勘误落盘后重启，回执未返回，请凭原请求号重发")


@router.post("/drawings")
def create_drawing(payload: DrawingPayload, service: GeodeticService = Depends(get_service)) -> dict:
    frame = [item.model_dump() for item in payload.frame]
    try:
        return service.submit_drawing(
            title=payload.title,
            scale=payload.scale,
            basis_edition=payload.basis_edition,
            frame=frame,
            handover_id=payload.handover_id,
            request_id=payload.request_id,
        )
    except (EditionConflict, HandoverConflict, UnknownHandover) as error:
        # 拒收已在服务层同一事务留痕，这里只回传拒收回执。
        raise HTTPException(
            status_code=409,
            detail={"reason": str(error), "rejection": getattr(error, "rejection", None)},
        )
    except UnknownControlPoint as error:
        _raise(error, 404)
    except CommitLostError:
        raise HTTPException(status_code=503, detail="服务在图件受理落盘后重启，回执未返回，请凭原请求号重发")
