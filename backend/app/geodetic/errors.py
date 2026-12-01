"""控制点领域的业务异常，路由层统一翻译成可读回执。"""
from __future__ import annotations


class GeodeticError(Exception):
    """领域错误基类，message 直接面向业务人员。"""


class UnknownControlPoint(GeodeticError):
    """引用了不存在的控制点。"""


class UnknownHandover(GeodeticError):
    """交接单不存在。"""


class UnknownDrawing(GeodeticError):
    """归档图件不存在。"""


class EditionConflict(GeodeticError):
    """图框内各点依据的版次不一致，或坐标与版次不匹配。"""


class HandoverConflict(GeodeticError):
    """图框声明的交接依据无法追认到对应旧成果。"""


class InvalidErrata(GeodeticError):
    """勘误请求字段不合法（坐标无变化、类型错误等）。"""


def attach_rejection(error: GeodeticError, rejection: dict) -> GeodeticError:
    """把同事务落痕的拒收回执挂到异常上，供路由层回传，异常类型保持不变。"""
    setattr(error, "rejection", rejection)
    return error
