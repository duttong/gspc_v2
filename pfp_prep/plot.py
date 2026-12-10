"""A small dependency-free line plot widget (QPainter), with legend, reference lines and hover tooltips."""
import math
import typing

from PyQt5 import QtCore, QtGui, QtWidgets

TEXT_PRIMARY = QtGui.QColor("#191919")
TEXT_SECONDARY = QtGui.QColor("#666666")
GRID = QtGui.QColor("#e6e6e6")
AXIS = QtGui.QColor("#9c9c9c")
SURFACE = QtGui.QColor("#ffffff")


class Series:
    def __init__(self, name: str, color: str):
        self.name = name
        self.color = QtGui.QColor(color)
        self.points: typing.List[typing.Tuple[float, float]] = []
        self.fit: typing.Optional[typing.Tuple[float, float, float, float]] = None  # slope, intercept, x0, x1
        self.label: str = ""


def _nice_step(span: float, target: int = 5) -> float:
    if span <= 0:
        return 1.0
    raw = span / target
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def _fmt(v: float) -> str:
    if v == 0:
        return "0"
    a = abs(v)
    if a >= 100:
        return f"{v:.0f}"
    if a >= 1:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    if a >= 0.01:
        return f"{v:.3f}".rstrip("0").rstrip(".")
    return f"{v:.1e}"


class PlotWidget(QtWidgets.QWidget):
    def __init__(self, title: str, x_label: str, y_label: str, log_y: bool = False,
                 parent: typing.Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.title = title
        self.x_label = x_label
        self.y_label = y_label
        self.log_y = log_y
        self.series: typing.Dict[str, Series] = {}
        self.hlines: typing.List[typing.Tuple[float, str]] = []
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self._plot_rect = QtCore.QRectF()
        self._xr = (0.0, 1.0)
        self._yr = (0.0, 1.0)
        self._hover: typing.Optional[typing.Tuple[Series, int]] = None

    # --- data API ---
    def ensure_series(self, key: str, name: str, color: str) -> Series:
        s = self.series.get(key)
        if s is None:
            s = Series(name, color)
            self.series[key] = s
        return s

    def add_point(self, key: str, x: float, y: float) -> None:
        self.series[key].points.append((x, y))
        self.update()

    def set_fit(self, key: str, slope: float, intercept: float, x0: float, x1: float, label: str) -> None:
        s = self.series[key]
        s.fit = (slope, intercept, x0, x1)
        s.label = label
        self.update()

    def clear(self) -> None:
        self.series.clear()
        self._hover = None
        self.update()

    # --- geometry ---
    def _ty(self, y: float) -> float:
        return math.log10(max(y, 1e-6)) if self.log_y else y

    def _ranges(self) -> None:
        xs = [p[0] for s in self.series.values() for p in s.points]
        ys = [self._ty(p[1]) for s in self.series.values() for p in s.points if (not self.log_y or p[1] > 0)]
        ys += [self._ty(v) for v, _ in self.hlines]
        for s in self.series.values():
            if s.fit:
                m, b, x0, x1 = s.fit
                ys += [self._ty(b + m * x0), self._ty(b + m * x1)]
        if not xs:
            self._xr = (0.0, 1.0)
            self._yr = (-2.0, 1.2) if self.log_y else (0.0, 1.0)
            return
        x0, x1 = min(0.0, min(xs)), max(xs)
        if x1 - x0 < 1e-9:
            x1 = x0 + 1.0
        self._xr = (x0, x1 + (x1 - x0) * 0.03)
        y0, y1 = min(ys), max(ys)
        if self.log_y:
            self._yr = (math.floor(y0), math.ceil(y1) if math.ceil(y1) > math.floor(y0) else math.floor(y0) + 1)
        else:
            if y1 - y0 < 1e-9:
                y0, y1 = y0 - 0.5, y1 + 0.5
            pad = (y1 - y0) * 0.08
            self._yr = (y0 - pad, y1 + pad)

    def _map(self, x: float, y: float) -> QtCore.QPointF:
        r = self._plot_rect
        fx = (x - self._xr[0]) / (self._xr[1] - self._xr[0])
        fy = (self._ty(y) - self._yr[0]) / (self._yr[1] - self._yr[0])
        return QtCore.QPointF(r.left() + fx * r.width(), r.bottom() - fy * r.height())

    # --- painting ---
    def paintEvent(self, event) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), SURFACE)
        fm = p.fontMetrics()
        lh = fm.height()
        top = lh * 3 + 4
        self._plot_rect = QtCore.QRectF(64, top, self.width() - 64 - 16, self.height() - top - lh * 2 - 12)
        r = self._plot_rect
        self._ranges()

        f = p.font()
        f.setBold(True)
        p.setFont(f)
        p.setPen(TEXT_PRIMARY)
        p.drawText(QtCore.QPointF(8, lh), self.title)
        f.setBold(False)
        p.setFont(f)

        # Y grid + ticks
        p.setPen(TEXT_SECONDARY)
        if self.log_y:
            ticks = [(d, 10 ** d) for d in range(int(self._yr[0]), int(self._yr[1]) + 1)]
        else:
            step = _nice_step(self._yr[1] - self._yr[0])
            v = math.ceil(self._yr[0] / step) * step
            ticks = []
            while v <= self._yr[1] + 1e-12:
                ticks.append((v, v))
                v += step
        for tv, label_v in ticks:
            fy = (tv - self._yr[0]) / (self._yr[1] - self._yr[0])
            y = r.bottom() - fy * r.height()
            p.setPen(QtGui.QPen(GRID, 1))
            p.drawLine(QtCore.QPointF(r.left(), y), QtCore.QPointF(r.right(), y))
            p.setPen(TEXT_SECONDARY)
            text = _fmt(label_v)
            p.drawText(QtCore.QRectF(0, y - lh / 2, r.left() - 6, lh), QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, text)
        # X ticks
        step = _nice_step(self._xr[1] - self._xr[0], 8)
        v = math.ceil(self._xr[0] / step) * step
        while v <= self._xr[1] + 1e-12:
            x = self._map(v, 1.0).x()
            p.setPen(QtGui.QPen(AXIS, 1))
            p.drawLine(QtCore.QPointF(x, r.bottom()), QtCore.QPointF(x, r.bottom() + 4))
            p.setPen(TEXT_SECONDARY)
            p.drawText(QtCore.QRectF(x - 40, r.bottom() + 5, 80, lh), QtCore.Qt.AlignHCenter, _fmt(v))
            v += step
        p.setPen(QtGui.QPen(AXIS, 1))
        p.drawLine(r.bottomLeft(), r.bottomRight())

        # Axis labels
        p.setPen(TEXT_SECONDARY)
        p.drawText(QtCore.QRectF(r.left(), r.bottom() + lh + 6, r.width(), lh), QtCore.Qt.AlignHCenter, self.x_label)
        p.drawText(QtCore.QPointF(8, lh * 2 + 2), self.y_label)

        p.setClipRect(r.adjusted(-6, -6, 6, 6))
        # Reference lines
        for value, label in self.hlines:
            y = self._map(self._xr[0], value).y()
            p.setPen(QtGui.QPen(TEXT_SECONDARY, 1, QtCore.Qt.DashLine))
            p.drawLine(QtCore.QPointF(r.left(), y), QtCore.QPointF(r.right(), y))
            p.setPen(TEXT_SECONDARY)
            p.drawText(QtCore.QRectF(r.left(), y - lh - 2, r.width() - 4, lh), QtCore.Qt.AlignRight, label)

        # Series
        for s in self.series.values():
            pts = [self._map(x, y) for x, y in s.points if (not self.log_y or y > 0)]
            if len(pts) > 1:
                p.setPen(QtGui.QPen(s.color, 2, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
                p.drawPolyline(QtGui.QPolygonF(pts))
            p.setPen(QtGui.QPen(SURFACE, 2))
            p.setBrush(s.color)
            for pt in pts:
                p.drawEllipse(pt, 4, 4)
            if s.fit:
                m, b, x0, x1 = s.fit
                p.setPen(QtGui.QPen(s.color, 1.5, QtCore.Qt.DashLine))
                p.drawLine(self._map(x0, b + m * x0), self._map(x1, b + m * x1))
        p.setClipping(False)

        # Legend (top right) - name plus optional label, in text ink
        x = r.right()
        y = lh
        for s in reversed(list(self.series.values())):
            text = s.name + (f"  {s.label}" if s.label else "")
            w = fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)
            x -= w
            p.setPen(TEXT_PRIMARY)
            p.drawText(QtCore.QPointF(x, y), text)
            x -= 14
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(s.color)
            p.drawEllipse(QtCore.QPointF(x + 5, y - fm.ascent() / 2 + 1), 4, 4)
            x -= 16

        # Hover
        if self._hover is not None:
            s, i = self._hover
            if i < len(s.points):
                pt = self._map(*s.points[i])
                p.setPen(QtGui.QPen(AXIS, 1, QtCore.Qt.DotLine))
                p.drawLine(QtCore.QPointF(pt.x(), r.top()), QtCore.QPointF(pt.x(), r.bottom()))
                p.setPen(QtGui.QPen(SURFACE, 2))
                p.setBrush(s.color)
                p.drawEllipse(pt, 6, 6)
        p.end()

    def mouseMoveEvent(self, event) -> None:
        best = None
        best_d = 20.0 ** 2
        for s in self.series.values():
            for i, (x, y) in enumerate(s.points):
                if self.log_y and y <= 0:
                    continue
                pt = self._map(x, y)
                d = (pt.x() - event.x()) ** 2 + (pt.y() - event.y()) ** 2
                if d < best_d:
                    best, best_d = (s, i), d
        if best != self._hover:
            self._hover = best
            self.update()
        if best is None:
            QtWidgets.QToolTip.hideText()
        else:
            s, i = best
            x, y = s.points[i]
            QtWidgets.QToolTip.showText(event.globalPos(),
                                        f"{s.name}\n{self.x_label}: {x:.2f}\n{self.y_label}: {y:.4g}", self)

    def leaveEvent(self, event) -> None:
        self._hover = None
        self.update()
