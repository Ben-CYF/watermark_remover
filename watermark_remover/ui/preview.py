"""带框选、拖拽、缩放功能的水印区域预览控件。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QImage, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import QWidget

from ..models import Candidate, Method, Region, method_color

HANDLE_SIZE = 8
MIN_REGION = 6


def _clamp_rect(rect: QRectF, W: float, H: float) -> QRectF:
    w = min(max(rect.width(), MIN_REGION), W)
    h = min(max(rect.height(), MIN_REGION), H)
    x = min(max(rect.x(), 0.0), W - w)
    y = min(max(rect.y(), 0.0), H - h)
    return QRectF(x, y, w, h)


class PreviewWidget(QWidget):
    regionSelected = Signal(int)
    regionCreated = Signal(QRect)
    regionDeleted = Signal(int)
    regionGeometryChanged = Signal(int)
    cursorMoved = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 260)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.CrossCursor)

        self._image: QImage | None = None
        self._heat: QImage | None = None
        self._show_heat = False
        self._source_w = 0
        self._source_h = 0
        self._regions: list[Region] = []
        self._candidates: list[Candidate] = []
        self._selected = -1
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)

        self._mode = ""
        self._drag_handle = -1
        self._drag_rect = QRectF()
        self._drag_start = QPointF()
        self._drag_offset = QPointF()
        self._new_rect: QRectF | None = None
        self._hover_handle = -1

    # ---------- 数据 ----------
    def set_image(self, image: QImage | None) -> None:
        self._image = image
        self.update()

    def set_source_size(self, width: int, height: int) -> None:
        self._source_w = max(1, int(width))
        self._source_h = max(1, int(height))
        self.update()

    def set_regions(self, regions: list[Region]) -> None:
        self._regions = regions
        self.update()

    def set_candidates(self, candidates: list[Candidate]) -> None:
        self._candidates = candidates
        self.update()

    def set_selected(self, index: int) -> None:
        self._selected = index if 0 <= index < len(self._regions) else -1
        self.update()

    def set_heatmap(self, image: QImage | None) -> None:
        self._heat = image
        self.update()

    def set_show_heat(self, show: bool) -> None:
        self._show_heat = show
        self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self.update()

    def clear(self) -> None:
        self._image = None
        self._heat = None
        self._regions = []
        self._candidates = []
        self._selected = -1
        self._source_w = 0
        self._source_h = 0
        self._new_rect = None
        self.reset_view()

    # ---------- 坐标换算 ----------
    def _base_scale(self) -> float:
        if self._source_w <= 0 or self._source_h <= 0:
            return 1.0
        aw = max(1, self.width() - 16)
        ah = max(1, self.height() - 16)
        return min(aw / self._source_w, ah / self._source_h)

    def _layout(self) -> tuple[QRectF, float]:
        s = self._base_scale() * self._zoom
        dw = self._source_w * s
        dh = self._source_h * s
        ox = (self.width() - dw) / 2.0 + self._pan.x()
        oy = (self.height() - dh) / 2.0 + self._pan.y()
        return QRectF(ox, oy, dw, dh), s

    def _to_widget(self, x: float, y: float) -> QPointF:
        target, s = self._layout()
        return QPointF(target.left() + x * s, target.top() + y * s)

    def _to_source(self, pos: QPointF) -> QPointF:
        target, s = self._layout()
        if s <= 0:
            return QPointF(0, 0)
        p = (pos - target.topLeft()) / s
        return QPointF(
            min(max(p.x(), 0.0), float(self._source_w)),
            min(max(p.y(), 0.0), float(self._source_h)),
        )

    def _region_rect(self, region: Region) -> QRectF:
        target, s = self._layout()
        return QRectF(
            target.left() + region.x * s,
            target.top() + region.y * s,
            region.w * s,
            region.h * s,
        )

    # ---------- 命中测试 ----------
    def _handle_points(self, rect: QRectF) -> list[QPointF]:
        l, t, r, b = rect.left(), rect.top(), rect.right(), rect.bottom()
        cx, cy = rect.center().x(), rect.center().y()
        return [
            QPointF(l, t), QPointF(cx, t), QPointF(r, t), QPointF(r, cy),
            QPointF(r, b), QPointF(cx, b), QPointF(l, b), QPointF(l, cy),
        ]

    def _hit_handle(self, pos: QPointF) -> int:
        if not (0 <= self._selected < len(self._regions)):
            return -1
        rect = self._region_rect(self._regions[self._selected])
        for index, point in enumerate(self._handle_points(rect)):
            if abs(pos.x() - point.x()) <= HANDLE_SIZE and abs(pos.y() - point.y()) <= HANDLE_SIZE:
                return index
        return -1

    def _hit_region(self, pos: QPointF) -> int:
        for index in range(len(self._regions) - 1, -1, -1):
            if self._region_rect(self._regions[index]).contains(pos):
                return index
        return -1

    @staticmethod
    def _handle_cursor(index: int):
        return {
            0: Qt.SizeFDiagCursor, 1: Qt.SizeVerCursor, 2: Qt.SizeBDiagCursor,
            3: Qt.SizeHorCursor, 4: Qt.SizeFDiagCursor, 5: Qt.SizeVerCursor,
            6: Qt.SizeBDiagCursor, 7: Qt.SizeHorCursor,
        }.get(index, Qt.CrossCursor)

    # ---------- 绘制 ----------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#12141a"))

        if self._image is None:
            painter.setPen(QColor("#6b7280"))
            font = painter.font()
            font.setPointSize(11)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignCenter, "打开视频后在此预览画面\n\n在画面上拖拽鼠标即可框选水印区域")
            return

        target, _s = self._layout()
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawImage(target, self._image)

        if self._show_heat and self._heat is not None:
            painter.setOpacity(0.5)
            painter.drawImage(target, self._heat)
            painter.setOpacity(1.0)

        # 候选区域
        for index, cand in enumerate(self._candidates):
            rect = QRectF(
                target.left() + cand.x * _s, target.top() + cand.y * _s,
                cand.w * _s, cand.h * _s,
            )
            color = QColor("#f59e0b")
            fill = QColor(color)
            fill.setAlpha(28)
            painter.fillRect(rect, fill)
            pen = QPen(color, 1.5, Qt.DashLine)
            painter.setPen(pen)
            painter.drawRect(rect)
            badge = QRectF(rect.left(), max(target.top(), rect.top() - 20), 20, 18)
            painter.fillRect(badge, color)
            painter.setPen(QColor("#1f2937"))
            f = painter.font()
            f.setPointSize(8)
            f.setBold(True)
            painter.setFont(f)
            painter.drawText(badge, Qt.AlignCenter, str(index + 1))

        # 已添加区域
        for index, region in enumerate(self._regions):
            rect = self._region_rect(region)
            color = QColor(method_color(region.method))
            fill = QColor(color)
            fill.setAlpha(40)
            painter.fillRect(rect, fill)
            selected = index == self._selected
            pen = QPen(color, 2.5 if selected else 1.6)
            if not selected:
                pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.drawRect(rect)

            if rect.width() > 42:
                tag = QRectF(rect.left(), rect.top(), min(rect.width(), 76), 19)
                bg = QColor(color)
                bg.setAlpha(210)
                painter.fillRect(tag, bg)
                f = painter.font()
                f.setPointSize(8)
                f.setBold(True)
                painter.setFont(f)
                painter.setPen(QColor("#0b1220"))
                painter.drawText(
                    tag.adjusted(5, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft,
                    f"{index + 1} {region.method.label}",
                )

            if selected:
                painter.setPen(QPen(QColor("#ffffff"), 1.0))
                painter.setBrush(QColor("#ffffff"))
                for point in self._handle_points(rect):
                    painter.drawRect(QRectF(
                        point.x() - HANDLE_SIZE / 2, point.y() - HANDLE_SIZE / 2,
                        HANDLE_SIZE, HANDLE_SIZE,
                    ))
                painter.setBrush(Qt.NoBrush)
                info = f"{region.x}, {region.y}  ·  {region.w}×{region.h}"
                painter.setPen(QColor("#e5e7eb"))
                f = painter.font()
                f.setPointSize(8)
                f.setBold(False)
                painter.setFont(f)
                text_rect = QRectF(rect.left(), rect.bottom() + 4, max(150, rect.width()), 18)
                painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignTop, info)

        # 正在拖拽的新框
        if self._new_rect is not None and self._new_rect.width() > 1:
            rect = QRectF(
                target.left() + self._new_rect.x() * _s,
                target.top() + self._new_rect.y() * _s,
                self._new_rect.width() * _s,
                self._new_rect.height() * _s,
            )
            color = QColor("#38bdf8")
            fill = QColor(color)
            fill.setAlpha(35)
            painter.fillRect(rect, fill)
            painter.setPen(QPen(color, 1.8, Qt.DashLine))
            painter.drawRect(rect)

        # 处理中水印提示
        if self._image is not None and getattr(self, "processed_preview", False):
            painter.setPen(QColor("#34d399"))
            f = painter.font()
            f.setPointSize(9)
            f.setBold(True)
            painter.setFont(f)
            painter.drawText(
                QRectF(target.left() + 10, target.top() + 8, 200, 20),
                Qt.AlignLeft | Qt.AlignVCenter, "● 处理效果预览",
            )

    # ---------- 交互 ----------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._image is None:
            return
        pos = event.position()
        if event.button() == Qt.MiddleButton:
            self._mode = "pan"
            self._drag_start = pos
            self._drag_offset = QPointF(self._pan)
            self.setCursor(Qt.ClosedHandCursor)
            return
        if event.button() != Qt.LeftButton:
            return

        handle = self._hit_handle(pos)
        if handle >= 0:
            self._mode = "resize"
            self._drag_handle = handle
            region = self._regions[self._selected]
            self._drag_rect = QRectF(region.x, region.y, region.w, region.h)
            self._drag_start = self._to_source(pos)
            return

        index = self._hit_region(pos)
        if index >= 0:
            self._selected = index
            self.regionSelected.emit(index)
            region = self._regions[index]
            self._mode = "move"
            self._drag_rect = QRectF(region.x, region.y, region.w, region.h)
            self._drag_start = self._to_source(pos)
            self.setCursor(Qt.SizeAllCursor)
            self.update()
            return

        self._selected = -1
        self.regionSelected.emit(-1)
        start = self._to_source(pos)
        self._drag_start = start
        self._new_rect = QRectF(start, start)
        self._mode = "new"
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._image is None:
            return
        source = self._to_source(pos)
        self.cursorMoved.emit(int(source.x()), int(source.y()))

        if self._mode == "pan":
            delta = pos - self._drag_start
            self._pan = self._drag_offset + delta
            self.update()
            return

        if self._mode == "new":
            self._new_rect = QRectF(self._drag_start, source).normalized()
            self._new_rect = _clamp_rect(self._new_rect, self._source_w, self._source_h)
            self.update()
            return

        if self._mode in ("move", "resize") and 0 <= self._selected < len(self._regions):
            dx = source.x() - self._drag_start.x()
            dy = source.y() - self._drag_start.y()
            if self._mode == "move":
                rect = QRectF(
                    self._drag_rect.x() + dx, self._drag_rect.y() + dy,
                    self._drag_rect.width(), self._drag_rect.height(),
                )
                rect = _clamp_rect(rect, self._source_w, self._source_h)
            else:
                rect = self._resize_rect(self._drag_rect, self._drag_handle, dx, dy)
            region = self._regions[self._selected]
            region.x = int(round(rect.x()))
            region.y = int(round(rect.y()))
            region.w = max(MIN_REGION, int(round(rect.width())))
            region.h = max(MIN_REGION, int(round(rect.height())))
            self.regionGeometryChanged.emit(self._selected)
            self.update()
            return

        if self._mode == "":
            handle = self._hit_handle(pos)
            if handle != self._hover_handle:
                self._hover_handle = handle
                self.setCursor(self._handle_cursor(handle) if handle >= 0 else Qt.CrossCursor)

    def _resize_rect(self, base: QRectF, handle: int, dx: float, dy: float) -> QRectF:
        left, top = base.left(), base.top()
        right, bottom = base.right(), base.bottom()
        if handle in (0, 6, 7):
            left = min(left + dx, right - MIN_REGION)
        if handle in (2, 3, 4):
            right = max(right + dx, left + MIN_REGION)
        if handle in (0, 1, 2):
            top = min(top + dy, bottom - MIN_REGION)
        if handle in (4, 5, 6):
            bottom = max(bottom + dy, top + MIN_REGION)
        rect = QRectF(left, top, right - left, bottom - top)
        rect = _clamp_rect(rect, self._source_w, self._source_h)
        return rect

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        mode = self._mode
        self._mode = ""
        self.setCursor(Qt.CrossCursor)
        if mode == "pan":
            return
        if mode == "new":
            rect = self._new_rect
            self._new_rect = None
            self.update()
            if rect is not None and rect.width() >= MIN_REGION and rect.height() >= MIN_REGION:
                r = rect.toRect()
                self.regionCreated.emit(QRect(
                    r.x(), r.y(), max(MIN_REGION, r.width()), max(MIN_REGION, r.height())
                ))
            return
        if mode in ("move", "resize") and 0 <= self._selected < len(self._regions):
            self.regionGeometryChanged.emit(self._selected)
            self.update()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._image is None:
            return
        pos = event.position()
        target, s = self._layout()
        source_pt = (pos - target.topLeft()) / max(s, 1e-6)
        factor = 1.12 ** (event.angleDelta().y() / 120.0)
        new_zoom = min(10.0, max(1.0, self._zoom * factor))
        if abs(new_zoom - self._zoom) < 1e-4:
            return
        self._zoom = new_zoom
        new_s = self._base_scale() * new_zoom
        dw = self._source_w * new_s
        dh = self._source_h * new_s
        center_x = (self.width() - dw) / 2.0
        center_y = (self.height() - dh) / 2.0
        desired_x = pos.x() - source_pt.x() * new_s
        desired_y = pos.y() - source_pt.y() * new_s
        self._pan = QPointF(desired_x - center_x, desired_y - center_y)
        self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.reset_view()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if key in (Qt.Key_Delete, Qt.Key_Backspace) and self._selected >= 0:
            self.regionDeleted.emit(self._selected)
            return
        if self._selected >= 0 and key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            step = 10 if event.modifiers() & Qt.ShiftModifier else 1
            region = self._regions[self._selected]
            if key == Qt.Key_Left:
                region.x = max(0, region.x - step)
            elif key == Qt.Key_Right:
                region.x = min(self._source_w - region.w, region.x + step)
            elif key == Qt.Key_Up:
                region.y = max(0, region.y - step)
            elif key == Qt.Key_Down:
                region.y = min(self._source_h - region.h, region.y + step)
            self.regionGeometryChanged.emit(self._selected)
            self.update()
            return
        super().keyPressEvent(event)
