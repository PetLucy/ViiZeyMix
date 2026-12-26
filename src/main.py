from __future__ import annotations

import math
import sys
from collections.abc import Callable

from PySide6.QtCore import (
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    QThreadPool,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDial,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from audio_backend import AudioNode, PipeWireBackend
from effects import format_intellipan, map_intellipan
from version import __version__


class WorkerSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


class BackgroundTask(QRunnable):
    """Run blocking PipeWire work without stalling the Qt event loop."""

    def __init__(self, function: Callable[[], object]) -> None:
        super().__init__()
        self.function = function
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.function()
        except Exception as error:  # Keep worker failures out of Qt's event loop.
            self.signals.failed.emit(str(error))
        else:
            self.signals.finished.emit(result)


APP_QSS = """
QWidget {
    background: #17131d;
    color: #f4ecf8;
    font-family: Inter, "Noto Sans", sans-serif;
    font-size: 13px;
}
QMainWindow { background: #110e16; }
#TopBar { background: #201827; border-bottom: 1px solid #3b2c47; }
#Title { font-size: 23px; font-weight: 750; }
#Subtle { color: #a99db2; }
#ChannelStrip {
    background: #211a28;
    border: 1px solid #44334f;
    border-radius: 14px;
}
#BusCard {
    background: #201827;
    border: 1px solid #51395d;
    border-radius: 14px;
}
#MeterWell {
    background: #0d0a10;
    border: 1px solid #3c3045;
    border-radius: 6px;
}
#MeterFill { background: #d35ca9; border-radius: 4px; }
QPushButton {
    background: #34273e;
    border: 1px solid #594067;
    border-radius: 7px;
    padding: 6px 9px;
}
QPushButton:hover { background: #443050; }
QPushButton:checked { background: #9d4f92; border-color: #d97fc9; }
QPushButton#MuteButton:checked { background: #b24763; border-color: #ef718e; }
QTabWidget::pane { border: 0; background: #17131d; }
QTabBar::tab {
    background: #201827;
    color: #bdb0c6;
    border: 1px solid #3b2c47;
    border-bottom: 0;
    padding: 11px 24px;
    min-width: 155px;
}
QTabBar::tab:selected {
    background: #382541;
    color: #fff4fd;
    border-top: 2px solid #dd75c7;
}
QSlider::groove:vertical { width: 7px; background: #0e0b12; border-radius: 3px; }
QSlider::sub-page:vertical { background: #4e395c; border-radius: 3px; }
QSlider::add-page:vertical { background: #d35ca9; border-radius: 3px; }
QSlider::handle:vertical {
    height: 15px;
    margin: 0 -5px;
    background: #f0b8e5;
    border: 1px solid #ffffff;
    border-radius: 7px;
}
QSlider::groove:horizontal { height: 6px; background: #0e0b12; border-radius: 3px; }
QSlider::sub-page:horizontal { background: #9d4f92; border-radius: 3px; }
QSlider::handle:horizontal {
    width: 13px;
    margin: -4px 0;
    background: #f0b8e5;
    border: 1px solid #ffffff;
    border-radius: 6px;
}
QScrollArea { border: 0; }
QComboBox {
    background: #2a2032;
    border: 1px solid #594067;
    border-radius: 7px;
    padding: 6px 8px;
}
QComboBox:disabled { color: #8d8294; }
"""


class IntelliPan(QWidget):
    """Three-mode XY controller modelled after VoiceMeeter's IntelliPan."""

    effect_changed = Signal(str, float, float, dict)
    MODES = ("Color", "Modulation", "Position")

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(205, 190)
        self.setCursor(Qt.CrossCursor)
        self.setToolTip(
            "Drag to shape the effect. Right-click cycles modes. "
            "Double-click resets the current mode to neutral."
        )
        self.mode_index = 0
        self.positions = {mode: QPointF(0.0, 0.0) for mode in self.MODES}
        self.dragging = False

    @property
    def mode(self) -> str:
        return self.MODES[self.mode_index]

    def plot_rect(self) -> QRectF:
        return QRectF(9, 34, self.width() - 18, self.height() - 43)

    def cycle_mode(self) -> None:
        self.mode_index = (self.mode_index + 1) % len(self.MODES)
        self.update()
        self.emit_state()

    def reset_current(self) -> None:
        self.positions[self.mode] = QPointF(0.0, 0.0)
        self.update()
        self.emit_state()

    def set_from_mouse(self, point: QPointF) -> None:
        rect = self.plot_rect()
        x = max(rect.left(), min(point.x(), rect.right()))
        y = max(rect.top(), min(point.y(), rect.bottom()))
        nx = ((x - rect.left()) / rect.width()) * 2.0 - 1.0
        ny = 1.0 - ((y - rect.top()) / rect.height()) * 2.0
        self.positions[self.mode] = QPointF(nx, ny)
        self.update()
        self.emit_state()

    def parameters(self) -> dict[str, float | str]:
        pos = self.positions[self.mode]
        return map_intellipan(self.mode, pos.x(), pos.y())

    def summary(self) -> str:
        return format_intellipan(self.mode, self.parameters())

    def emit_state(self) -> None:
        pos = self.positions[self.mode]
        self.effect_changed.emit(self.mode, pos.x(), pos.y(), self.parameters())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.RightButton:
            self.cycle_mode()
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            self.dragging = True
            self.set_from_mouse(event.position())

    def mouseMoveEvent(self, event) -> None:
        if self.dragging:
            self.set_from_mouse(event.position())

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.dragging = False

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.reset_current()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        panel = self.plot_rect()

        painter.setPen(QPen(QColor("#5a4764"), 1))
        painter.setBrush(QColor("#110e16"))
        painter.drawRoundedRect(panel, 9, 9)

        painter.setFont(QFont("Noto Sans", 8, QFont.DemiBold))
        painter.setPen(QColor("#d9cce1"))
        painter.drawText(QRectF(9, 5, 105, 22), Qt.AlignLeft | Qt.AlignVCenter, self.mode.upper())
        painter.setPen(QColor("#9d8ea6"))
        painter.drawText(QRectF(116, 5, 80, 22), Qt.AlignRight | Qt.AlignVCenter, "INTELLIPAN")

        for index, mode in enumerate(self.MODES):
            active = self.positions[mode].manhattanLength() > 0.015
            color = QColor("#ef6d72") if active else QColor("#5b5362")
            if index == self.mode_index and not active:
                color = QColor("#b7aabe")
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QPointF(91 + index * 10, 16), 3.5, 3.5)

        painter.setPen(QPen(QColor("#4a3a53"), 1))
        if self.mode == "Position":
            center = QPointF(panel.center().x(), panel.bottom())
            radius = panel.width() * 0.42
            painter.drawArc(QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2), 0, 180 * 16)
            painter.drawArc(QRectF(center.x() - radius / 2, center.y() - radius / 2, radius, radius), 0, 180 * 16)
            painter.drawLine(QPointF(panel.center().x(), panel.top()), QPointF(panel.center().x(), panel.bottom()))
            painter.setPen(QColor("#887a90"))
            painter.drawText(QRectF(panel.left() + 7, panel.bottom() - 22, 18, 18), "L")
            painter.drawText(QRectF(panel.right() - 18, panel.bottom() - 22, 18, 18), "R")
        else:
            painter.drawLine(QPointF(panel.center().x(), panel.top()), QPointF(panel.center().x(), panel.bottom()))
            painter.drawLine(QPointF(panel.left(), panel.center().y()), QPointF(panel.right(), panel.center().y()))
            if self.mode == "Modulation":
                for fraction in (0.25, 0.75):
                    painter.drawLine(
                        QPointF(panel.left() + panel.width() * fraction, panel.top()),
                        QPointF(panel.left() + panel.width() * fraction, panel.bottom()),
                    )
                    painter.drawLine(
                        QPointF(panel.left(), panel.top() + panel.height() * fraction),
                        QPointF(panel.right(), panel.top() + panel.height() * fraction),
                    )

        pos = self.positions[self.mode]
        px = panel.left() + ((pos.x() + 1.0) / 2.0) * panel.width()
        py = panel.top() + ((1.0 - pos.y()) / 2.0) * panel.height()
        painter.setPen(QPen(QColor("#ffd7ef"), 1))
        painter.setBrush(QColor("#e85fae"))
        painter.drawRoundedRect(QRectF(px - 7, py - 7, 14, 14), 4, 4)


class IntelliPanControl(QWidget):
    effect_changed = Signal(str, float, float, dict)

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.pad = IntelliPan()
        self.pad.effect_changed.connect(self._changed)
        layout.addWidget(self.pad, 0, Qt.AlignCenter)
        self.readout = QLabel(self.pad.summary())
        self.readout.setObjectName("Subtle")
        self.readout.setAlignment(Qt.AlignCenter)
        self.readout.setFixedHeight(34)
        layout.addWidget(self.readout)
        help_label = QLabel("drag • right-click mode • double-click reset")
        help_label.setObjectName("Subtle")
        help_label.setAlignment(Qt.AlignCenter)
        help_label.setStyleSheet("font-size: 9px;")
        layout.addWidget(help_label)

    def _changed(self, mode: str, x: float, y: float, parameters: dict) -> None:
        self.readout.setText(self.pad.summary())
        self.effect_changed.emit(mode, x, y, parameters)


class GateDial(QDial):
    details_requested = Signal()
    reset_requested = Signal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.RightButton:
            self.details_requested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.reset_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class GateDetails(QWidget):
    changed = Signal(dict)

    SPECS = (
        ("threshold_db", "THRESHOLD", -60, -10),
        ("damping_db", "DAMPING MAX", -80, -10),
        ("sidechain_hz", "BP SIDECHAIN", 0, 3901),
        ("attack_ms", "ATTACK", 0, 1000),
        ("hold_ms", "HOLD", 0, 5000),
        ("release_ms", "RELEASE", 0, 5000),
    )

    def __init__(self) -> None:
        super().__init__()
        self.sliders: dict[str, QSlider] = {}
        self.values: dict[str, QLabel] = {}
        layout = QGridLayout(self)
        layout.setContentsMargins(5, 4, 5, 4)
        layout.setHorizontalSpacing(7)
        layout.setVerticalSpacing(4)
        title = QLabel("GATE DETAILS")
        title.setStyleSheet("font-size: 10px; font-weight: 800; color: #d9cce1;")
        layout.addWidget(title, 0, 0, 1, 3)
        hint = QLabel("right-click GATE to return")
        hint.setObjectName("Subtle")
        hint.setStyleSheet("font-size: 8px;")
        hint.setAlignment(Qt.AlignRight)
        layout.addWidget(hint, 0, 1, 1, 2)
        for row, (key, label, low, high) in enumerate(self.SPECS, start=1):
            name = QLabel(label)
            name.setObjectName("Subtle")
            name.setStyleSheet("font-size: 8px; font-weight: 700;")
            slider = QSlider(Qt.Horizontal)
            slider.setRange(low, high)
            value = QLabel()
            value.setFixedWidth(54)
            value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            value.setStyleSheet("font-size: 9px;")
            self.sliders[key] = slider
            self.values[key] = value
            layout.addWidget(name, row, 0)
            layout.addWidget(slider, row, 1)
            layout.addWidget(value, row, 2)
            slider.valueChanged.connect(self._changed)

    def set_state(self, state: dict) -> None:
        for key, slider in self.sliders.items():
            slider.blockSignals(True)
            raw = float(state.get(key, 0.0))
            slider.setValue(round(raw - 99.0) if key == "sidechain_hz" and raw > 0 else round(raw))
            slider.blockSignals(False)
        self._refresh_labels()

    def state(self) -> dict:
        result = {key: float(slider.value()) for key, slider in self.sliders.items()}
        sidechain_value = self.sliders["sidechain_hz"].value()
        result["sidechain_hz"] = 0.0 if sidechain_value == 0 else float(sidechain_value + 99)
        return result

    def _format(self, key: str, value: float) -> str:
        if key == "damping_db" and value <= -80.0:
            return "-∞ dB"
        if key == "sidechain_hz":
            return "OFF" if value == 0.0 else f"{value:.0f} Hz"
        if key in ("threshold_db", "damping_db"):
            return f"{value:.0f} dB"
        return f"{value:.0f} ms"

    def _refresh_labels(self) -> None:
        state = self.state()
        for key, label in self.values.items():
            label.setText(self._format(key, state[key]))

    def _changed(self, _value: int) -> None:
        self._refresh_labels()
        self.changed.emit(self.state())


class GateControl(QFrame):
    changed = Signal(dict)
    details_requested = Signal()

    DEFAULTS = {
        "enabled": False,
        "programmed": False,
        "amount": 0.0,
        "threshold_db": -45.0,
        "damping_db": -80.0,
        "sidechain_hz": 0.0,
        "attack_ms": 10.0,
        "hold_ms": 185.0,
        "release_ms": 1100.0,
    }

    def __init__(self, details: GateDetails) -> None:
        super().__init__()
        self._state = dict(self.DEFAULTS)
        self.details = details
        self.setStyleSheet("QFrame { background: #1b1521; border: 1px solid #44334f; border-radius: 8px; }")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        label = QLabel("GATE")
        label.setStyleSheet("border: 0; font-size: 10px; font-weight: 800;")
        layout.addWidget(label)
        layout.addStretch(1)
        self.dial = GateDial()
        self.dial.setRange(0, 100)
        self.dial.setNotchesVisible(True)
        self.dial.setFixedSize(54, 54)
        self.dial.setToolTip(
            "Gate amount 0-10. Right-click for detailed controls; "
            "double-click to bypass and reset."
        )
        layout.addWidget(self.dial)
        self.value = QLabel("0.0")
        self.value.setFixedWidth(34)
        self.value.setAlignment(Qt.AlignCenter)
        self.value.setStyleSheet("border: 0; font-size: 10px; font-weight: 700;")
        layout.addWidget(self.value)
        self.dial.valueChanged.connect(self._amount_changed)
        self.dial.details_requested.connect(self.details_requested)
        self.dial.reset_requested.connect(self.reset)
        self.details.changed.connect(self._details_changed)
        self.details.set_state(self._state)

    def state(self) -> dict:
        return dict(self._state)

    def restore(self, state: dict) -> None:
        self._state = {**self.DEFAULTS, **state}
        self.dial.blockSignals(True)
        self.dial.setValue(round(float(self._state.get("amount", 0.0)) * 10.0))
        self.dial.blockSignals(False)
        self.details.set_state(self._state)
        self._refresh_value()

    def reset(self) -> None:
        self.restore(self.DEFAULTS)
        self.changed.emit(self.state())

    def _refresh_value(self) -> None:
        self.value.setText("PRG" if self._state["programmed"] else f"{self._state['amount']:.1f}")

    def _amount_changed(self, raw: int) -> None:
        amount = raw / 10.0
        self._state.update(
            enabled=amount > 0.0,
            programmed=False,
            amount=amount,
            threshold_db=-60.0 + amount * 5.0,
            damping_db=-80.0,
            sidechain_hz=0.0,
            attack_ms=10.0,
            hold_ms=185.0,
            release_ms=1100.0,
        )
        self.details.set_state(self._state)
        self._refresh_value()
        self.changed.emit(self.state())

    def _details_changed(self, parameters: dict) -> None:
        self._state.update(parameters)
        self._state["enabled"] = True
        self._state["programmed"] = True
        self._refresh_value()
        self.changed.emit(self.state())


class VerticalMeter(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(24, 170)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.well = QFrame()
        self.well.setObjectName("MeterWell")
        self.well.setFixedSize(24, 170)
        self.fill = QFrame(self.well)
        self.fill.setObjectName("MeterFill")
        self.fill.setGeometry(4, 164, 16, 0)
        outer.addWidget(self.well)

    def set_level(self, level: float) -> None:
        h = int(160 * max(0.0, min(level, 1.0)))
        self.fill.setGeometry(4, 164 - h, 16, h)


class ChannelStrip(QFrame):
    route_requested = Signal(object, str, bool)
    settings_changed = Signal(object)

    def __init__(
        self,
        node: AudioNode,
        backend: PipeWireBackend,
        with_intellipan: bool,
        meter_target: AudioNode | None,
    ) -> None:
        super().__init__()
        self.node = node
        self.backend = backend
        self.setObjectName("ChannelStrip")
        self.setFixedWidth(235)
        self.with_intellipan = with_intellipan
        self.routed_targets: dict[str, int] = {}
        self.meter_target = meter_target
        self.has_meter = meter_target is not None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 13, 13, 13)
        layout.setSpacing(8)

        name = QLabel(node.display_name)
        name.setAlignment(Qt.AlignCenter)
        name.setWordWrap(True)
        name.setStyleSheet("font-size: 15px; font-weight: 700;")
        layout.addWidget(name)
        subtitle = QLabel(node.subtitle)
        subtitle.setObjectName("Subtle")
        subtitle.setAlignment(Qt.AlignCenter)
        subtitle.setWordWrap(True)
        subtitle.setFixedHeight(34)
        layout.addWidget(subtitle)

        if with_intellipan:
            self.intellipan = IntelliPanControl()
            self.intellipan.effect_changed.connect(self.on_effect_changed)
            layout.addWidget(self.intellipan)

        center = QHBoxLayout()
        center.setAlignment(Qt.AlignCenter)
        if self.has_meter:
            self.meter = VerticalMeter()
            self.meter.setToolTip("Live peak level from PipeWire (-60 to 0 dBFS)")
            center.addWidget(self.meter)
        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(0, 100)
        # Saved profiles are restored immediately after construction.  Avoid a
        # blocking wpctl call here so adding/removing a stream cannot stall Qt.
        fader_percent = 100
        gain_tenths = 0
        self.slider.setValue(fader_percent)
        self.slider.setFixedHeight(170)
        self.slider.setToolTip("Volume fader: 0-100% attenuation")
        center.addWidget(self.slider)
        layout.addLayout(center)
        self.volume_label = QLabel(f"{fader_percent}%")
        self.volume_label.setAlignment(Qt.AlignCenter)
        self.volume_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.volume_label)

        gain_row = QHBoxLayout()
        gain_title = QLabel("GAIN")
        gain_title.setObjectName("Subtle")
        gain_title.setStyleSheet("font-size: 9px; font-weight: 700;")
        gain_row.addWidget(gain_title)
        self.gain_slider = QSlider(Qt.Horizontal)
        self.gain_slider.setRange(0, 120)
        self.gain_slider.setValue(gain_tenths)
        self.gain_slider.setToolTip("Post-fader boost: 0 to +12 dB")
        gain_row.addWidget(self.gain_slider, 1)
        self.gain_label = QLabel(f"+{gain_tenths / 10.0:.1f} dB")
        self.gain_label.setFixedWidth(53)
        self.gain_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        gain_row.addWidget(self.gain_label)
        layout.addLayout(gain_row)

        if with_intellipan:
            gate_row = QHBoxLayout()
            gate_title = QLabel("GATE")
            gate_title.setObjectName("Subtle")
            gate_title.setStyleSheet("font-size: 9px; font-weight: 700;")
            gate_row.addWidget(gate_title)
            self.gate_slider = QSlider(Qt.Horizontal)
            self.gate_slider.setRange(0, 100)
            self.gate_slider.setValue(0)
            self.gate_slider.setToolTip(
                "Noise gate strength: 0 disables the gate; 10 is the strongest setting"
            )
            gate_row.addWidget(self.gate_slider, 1)
            self.gate_label = QLabel("0.0")
            self.gate_label.setFixedWidth(53)
            self.gate_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            gate_row.addWidget(self.gate_label)
            layout.addLayout(gate_row)
            self.gate_slider.valueChanged.connect(self.on_gate_changed)

        self.slider.valueChanged.connect(self.on_volume)
        self.gain_slider.valueChanged.connect(self.on_gain)
        self.mute = QPushButton("MUTE")
        self.mute.setObjectName("MuteButton")
        self.mute.setCheckable(True)
        self.mute.toggled.connect(self.on_mute)
        layout.addWidget(self.mute)

        if with_intellipan:
            route_grid = QGridLayout()
            self.route_buttons: dict[str, QPushButton] = {}
            for index, bus in enumerate(("A1", "A2", "A3", "B1", "B2", "B3")):
                button = QPushButton(bus)
                button.setCheckable(True)
                button.setEnabled(False)
                button.setToolTip(f"Assign an output to {bus} first")
                button.toggled.connect(
                    lambda checked, code=bus: self.route_requested.emit(self, code, checked)
                )
                self.route_buttons[bus] = button
                route_grid.addWidget(button, index // 3, index % 3)
            layout.addLayout(route_grid)

        tag = QLabel(node.media_class)
        tag.setObjectName("Subtle")
        tag.setAlignment(Qt.AlignCenter)
        tag.setWordWrap(True)
        layout.addWidget(tag)

    def on_effect_changed(self, mode: str, x: float, y: float, parameters: dict) -> None:
        self.backend.set_intellipan_state(self.node.id, mode, x, y, parameters)
        self.backend.set_intellipan_dsp(
            self.node.id,
            mode,
            x,
            y,
            list(self.routed_targets.values()),
        )
        self.settings_changed.emit(self)

    def on_gate_changed(self, value: int) -> None:
        amount = value / 10.0
        self.gate_label.setText(f"{amount:.1f}")
        state = {
            "enabled": amount > 0.0,
            "programmed": False,
            "amount": amount,
            "threshold_db": -60.0 + amount * 5.0,
            "damping_db": -80.0,
            "sidechain_hz": 0.0,
            "attack_ms": 10.0,
            "hold_ms": 185.0,
            "release_ms": 1100.0,
        }
        self.backend.set_gate_state(self.node.id, state)
        self.backend.set_gate_dsp(
            self.node.id,
            list(self.routed_targets.values()),
        )
        self.settings_changed.emit(self)

    def set_bus_targets(self, targets: dict[str, AudioNode | None]) -> None:
        if not hasattr(self, "route_buttons"):
            return
        for code, button in self.route_buttons.items():
            target = targets.get(code)
            button.setEnabled(target is not None)
            button.setToolTip(
                f"Route {self.node.display_name} to {target.display_name}"
                if target is not None
                else f"No output assigned to {code}"
            )

    def restore_intellipan_state(self, states: dict[str, dict]) -> None:
        if not hasattr(self, "intellipan"):
            return
        for mode, state in states.items():
            if mode in self.intellipan.pad.positions:
                self.intellipan.pad.positions[mode] = QPointF(
                    float(state.get("x", 0.0)),
                    float(state.get("y", 0.0)),
                )
        self.intellipan.pad.update()
        self.intellipan.readout.setText(self.intellipan.pad.summary())

    def restore_gate_state(self, state: dict) -> None:
        if not hasattr(self, "gate_slider") or not state:
            return
        amount = max(0.0, min(float(state.get("amount", 0.0)), 10.0))
        self.gate_slider.blockSignals(True)
        self.gate_slider.setValue(round(amount * 10.0))
        self.gate_slider.blockSignals(False)
        self.gate_label.setText(f"{amount:.1f}")

    def restore_profile(self, profile: dict) -> None:
        fader = max(0, min(int(profile.get("fader_percent", 100)), 100))
        gain = max(0, min(int(profile.get("gain_tenths", 0)), 120))
        muted = bool(profile.get("muted", False))
        self.slider.blockSignals(True)
        self.gain_slider.blockSignals(True)
        self.mute.blockSignals(True)
        self.slider.setValue(fader)
        self.gain_slider.setValue(gain)
        self.mute.setChecked(muted)
        self.slider.blockSignals(False)
        self.gain_slider.blockSignals(False)
        self.mute.blockSignals(False)
        self.volume_label.setText(f"{fader}%")
        self.gain_label.setText(f"+{gain / 10.0:.1f} dB")

        if self.with_intellipan:
            intellipan = profile.get("intellipan", {})
            if isinstance(intellipan, dict):
                for mode, state in intellipan.items():
                    if not isinstance(state, dict):
                        continue
                    self.backend.set_intellipan_state(
                        self.node.id,
                        mode,
                        float(state.get("x", 0.0)),
                        float(state.get("y", 0.0)),
                        state.get("parameters", {}),
                    )
                self.restore_intellipan_state(intellipan)
            gate = profile.get("gate", {})
            if isinstance(gate, dict):
                self.backend.set_gate_state(self.node.id, gate)
                self.restore_gate_state(gate)

    def profile(self) -> dict:
        profile = {
            "fader_percent": self.slider.value(),
            "gain_tenths": self.gain_slider.value(),
            "muted": self.mute.isChecked(),
            "routes": sorted(self.routed_targets),
        }
        if self.with_intellipan:
            profile["intellipan"] = self.backend.intellipan_state.get(self.node.id, {})
            profile["gate"] = self.backend.gate_state.get(self.node.id, {})
        return profile

    def set_meter_available(self, available: bool) -> None:
        self.has_meter = available and self.meter_target is not None
        if hasattr(self, "meter"):
            self.meter.setVisible(self.has_meter)

    def clear_route(self, code: str) -> None:
        if not hasattr(self, "route_buttons"):
            return
        button = self.route_buttons[code]
        if button.isChecked():
            button.setChecked(False)

    def detach_route_preserving_profile(self, code: str) -> None:
        """Disconnect an old bus target without changing the saved intent."""
        target_id = self.routed_targets.get(code)
        if target_id is not None:
            self.backend.set_route(self.node.id, target_id, False)
        self.routed_targets.pop(code, None)
        self.restore_route_button(code, False)

    def restore_route_button(self, code: str, checked: bool) -> None:
        button = self.route_buttons[code]
        button.blockSignals(True)
        button.setChecked(checked)
        button.blockSignals(False)

    def sync_route_state(self, code: str, target_id: int, active: bool) -> None:
        """Reflect an existing PipeWire route without changing the graph."""
        if active:
            self.routed_targets[code] = target_id
        else:
            self.routed_targets.pop(code, None)
        self.restore_route_button(code, active)

    def on_volume(self, value: int) -> None:
        self.volume_label.setText(f"{value}%")
        self.apply_volume()
        self.settings_changed.emit(self)

    def on_gain(self, value: int) -> None:
        self.gain_label.setText(f"+{value / 10.0:.1f} dB")
        self.apply_volume()
        self.settings_changed.emit(self)

    def apply_volume(self) -> None:
        if not self.node.is_demo:
            fader = self.slider.value() / 100.0
            gain = 10.0 ** ((self.gain_slider.value() / 10.0) / 20.0)
            self.backend.set_volume(self.node.id, fader * gain)

    def on_mute(self, muted: bool) -> None:
        if not self.node.is_demo:
            self.backend.set_mute(self.node.id, muted)
        self.settings_changed.emit(self)

    def update_meter(self) -> None:
        if not self.has_meter or self.meter_target is None:
            return
        level = self.backend.read_meter_level(self.meter_target.id)
        if level is None:
            self.meter.set_level(0.0)
            return
        self.meter.set_level(0.0 if self.mute.isChecked() else level)


class BusCard(QFrame):
    target_changed = Signal(str, object)

    def __init__(
        self,
        code: str,
        title: str,
        subtitle: str,
        kind: str,
        choices: list[AudioNode],
        target: AudioNode | None,
    ) -> None:
        super().__init__()
        self.setObjectName("BusCard")
        self.code = code
        self.setFixedSize(235, 185)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 14, 15, 14)
        code_label = QLabel(code)
        code_label.setStyleSheet("font-size: 22px; font-weight: 800; color: #efb6e5;")
        layout.addWidget(code_label)
        kind_label = QLabel(kind.upper())
        kind_label.setObjectName("Subtle")
        kind_label.setStyleSheet("font-size: 10px; letter-spacing: 1px;")
        layout.addWidget(kind_label)
        title_label = QLabel(title)
        title_label.setStyleSheet("font-size: 15px; font-weight: 700;")
        title_label.setWordWrap(True)
        layout.addWidget(title_label)
        sub = QLabel(subtitle)
        sub.setObjectName("Subtle")
        sub.setWordWrap(True)
        layout.addWidget(sub)
        layout.addStretch(1)
        self.selector = QComboBox()
        if code.startswith("A"):
            self.selector.addItem("Not assigned", None)
            for node in choices:
                self.selector.addItem(node.display_name, node)
            if target is not None:
                index = self.selector.findData(target)
                if index >= 0:
                    self.selector.setCurrentIndex(index)
            self.selector.currentIndexChanged.connect(self._selection_changed)
        else:
            self.selector.addItem(
                target.display_name if target is not None else "Virtual sink unavailable",
                target,
            )
            self.selector.setEnabled(False)
        layout.addWidget(self.selector)

    def _selection_changed(self, _index: int) -> None:
        self.target_changed.emit(self.code, self.selector.currentData())


def make_scroll_host() -> tuple[QScrollArea, QWidget, QHBoxLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    host = QWidget()
    layout = QHBoxLayout(host)
    layout.setContentsMargins(18, 18, 18, 18)
    layout.setSpacing(12)
    layout.setAlignment(Qt.AlignLeft | Qt.AlignTop)
    scroll.setWidget(host)
    return scroll, host, layout


def make_grid_scroll_host() -> tuple[QScrollArea, QWidget, QGridLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    host = QWidget()
    layout = QGridLayout(host)
    layout.setContentsMargins(18, 18, 18, 18)
    layout.setHorizontalSpacing(12)
    layout.setVerticalSpacing(12)
    layout.setAlignment(Qt.AlignLeft | Qt.AlignTop)
    scroll.setWidget(host)
    return scroll, host, layout


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.backend = PipeWireBackend()
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(4)
        # QThreadPool owns the C++ QRunnable, but PySide still needs a live
        # Python reference for the attached WorkerSignals object and slots.
        self.background_tasks: set[BackgroundTask] = set()
        self.discovery_busy = False
        self.closing = False
        self.runtime_generation = 0
        self.current_meter_ids: set[int] = set()
        self.discovery_error_shown = False
        self.channel_strips: list[ChannelStrip] = []
        self.input_strips: list[ChannelStrip] = []
        self.node_signature: tuple = ()
        self.bus_targets: dict[str, AudioNode | None] = {
            code: None for code in ("A1", "A2", "A3", "B1", "B2", "B3")
        }
        self.saved_bus_names = self.backend.load_bus_assignments()
        self.saved_profiles = self.backend.load_channel_profiles()
        self.setWindowTitle("ViiZeyMix")
        self.resize(1450, 870)

        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        top = QFrame()
        top.setObjectName("TopBar")
        top_layout = QHBoxLayout(top)
        top_layout.setContentsMargins(18, 12, 18, 12)
        title_wrap = QVBoxLayout()
        title = QLabel("ViiZeyMix")
        title.setObjectName("Title")
        title_wrap.addWidget(title)
        subtitle = QLabel("PipeWire mixer • inputs, sources, outputs, and buses")
        subtitle.setObjectName("Subtle")
        title_wrap.addWidget(subtitle)
        top_layout.addLayout(title_wrap)
        top_layout.addStretch(1)
        self.refresh_button = QPushButton("Refresh devices")
        self.refresh_button.clicked.connect(lambda: self.request_discovery(force=True))
        top_layout.addWidget(self.refresh_button)
        root_layout.addWidget(top)

        self.tabs = QTabWidget()
        self.inputs_scroll, self.inputs_host, self.inputs_layout = make_scroll_host()
        self.outputs_scroll, self.outputs_host, self.outputs_layout = make_grid_scroll_host()
        self.tabs.addTab(self.inputs_scroll, "Inputs & Sources")
        self.tabs.addTab(self.outputs_scroll, "Outputs & Buses")
        self.tabs.setCurrentIndex(0)
        root_layout.addWidget(self.tabs, 1)

        self.setCentralWidget(root)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_meters)
        self.timer.start(100)
        self.discovery_timer = QTimer(self)
        self.discovery_timer.timeout.connect(lambda: self.request_discovery(force=False))
        self.discovery_timer.start(2000)
        self.request_discovery(force=True)

    def show_error(self, message: str) -> None:
        QMessageBox.warning(self, "ViiZeyMix", message)

    @staticmethod
    def clear_layout(layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

    @staticmethod
    def discovery_signature(nodes: list[AudioNode]) -> tuple:
        visible = (
            node
            for node in nodes
            if not node.is_viizeymix_dsp
            and not node.is_viizeymix_meter
            and not node.is_monitor
            and (node.is_output or not node.is_viizeymix_bus)
        )
        return tuple(sorted(
            (
                node.id,
                node.name,
                node.media_class,
                node.application_name,
                node.media_name,
            )
            for node in visible
        ))

    def request_discovery(self, force: bool = False) -> None:
        if self.closing or self.discovery_busy:
            return
        if not force and QApplication.mouseButtons() != Qt.NoButton:
            return
        self.discovery_busy = True
        self.refresh_button.setEnabled(False)
        task = BackgroundTask(lambda: self._discover_nodes(force))
        task.signals.finished.connect(
            lambda result, requested=force: self._discovery_finished(result, requested)
        )
        task.signals.failed.connect(self._discovery_failed)
        self.submit_background(task)

    def submit_background(self, task: BackgroundTask) -> None:
        self.background_tasks.add(task)

        def release_task(_result: object = None, running: BackgroundTask = task) -> None:
            self.background_tasks.discard(running)

        task.signals.finished.connect(release_task)
        task.signals.failed.connect(release_task)
        self.thread_pool.start(task)

    def _discover_nodes(self, ensure_buses: bool) -> tuple[list[AudioNode], list[str], str | None]:
        errors: list[str] = []
        if ensure_buses:
            errors = self.backend.ensure_virtual_buses()
            if self.backend.is_live and (error := self.backend.install_startup_config()):
                errors.append(error)
        nodes = self.backend.enumerate_nodes()
        return nodes, errors, self.backend.last_discovery_error

    def _discovery_finished(self, result: object, force: bool) -> None:
        self.discovery_busy = False
        self.refresh_button.setEnabled(True)
        if self.closing:
            return
        nodes, virtual_bus_errors, discovery_error = result
        if discovery_error and self.node_signature and not force:
            return
        signature = self.discovery_signature(nodes)
        if force or signature != self.node_signature:
            self.load_nodes(nodes, virtual_bus_errors, discovery_error)

    def _discovery_failed(self, message: str) -> None:
        self.discovery_busy = False
        self.refresh_button.setEnabled(True)
        if not self.closing:
            self.show_error(f"Could not refresh PipeWire devices: {message}")

    def poll_nodes(self) -> None:
        self.request_discovery(force=False)

    def load_nodes(
        self,
        nodes: list[AudioNode],
        virtual_bus_errors: list[str] | None = None,
        discovery_error: str | None = None,
    ) -> None:
        self.runtime_generation += 1
        generation = self.runtime_generation
        previous_names = {
            code: target.name
            for code, target in self.bus_targets.items()
            if target is not None
        }
        previous_names = {**self.saved_bus_names, **previous_names}
        self.clear_layout(self.inputs_layout)
        self.clear_layout(self.outputs_layout)
        self.channel_strips.clear()
        self.input_strips.clear()
        if discovery_error and not self.discovery_error_shown:
            self.discovery_error_shown = True
            message = discovery_error
            QTimer.singleShot(
                0,
                lambda detail=message: self.show_error(
                    "Live PipeWire discovery failed, so demo devices are being shown.\n\n"
                    + detail
                ),
            )
        self.node_signature = self.discovery_signature(nodes)
        input_nodes = sorted(
            (
                n
                for n in nodes
                if n.is_input_or_source
                and not n.is_viizeymix_bus
                and not n.is_viizeymix_dsp
                and not n.is_viizeymix_meter
                and not n.is_monitor
            ),
            key=lambda n: n.display_name.lower(),
        )
        all_outputs = sorted((n for n in nodes if n.is_output), key=lambda n: n.display_name.lower())
        output_nodes = [node for node in all_outputs if not node.is_viizeymix_bus]
        virtual_outputs = {
            node.virtual_bus_code: node
            for node in all_outputs
            if node.virtual_bus_code is not None
        }
        monitor_nodes = [node for node in nodes if node.is_monitor]
        monitors_by_sink_name = {
            node.name.removesuffix(".monitor"): node
            for node in monitor_nodes
            if node.name.endswith(".monitor")
        }

        by_name = {node.name: node for node in output_nodes}
        for code in ("A1", "A2", "A3"):
            preserved = by_name.get(previous_names.get(code, ""))
            self.bus_targets[code] = preserved
        for code in ("B1", "B2", "B3"):
            self.bus_targets[code] = virtual_outputs.get(code)

        if virtual_bus_errors:
            QTimer.singleShot(0, lambda: self.show_error(virtual_bus_errors[0]))

        for node in input_nodes:
            strip = ChannelStrip(
                node,
                self.backend,
                with_intellipan=True,
                meter_target=node,
            )
            profile = self.saved_profiles.get(node.persistence_key, {})
            strip.restore_profile(profile)
            strip.route_requested.connect(self.on_route_requested)
            strip.settings_changed.connect(self.on_strip_settings_changed)
            self.inputs_layout.addWidget(strip)
            self.channel_strips.append(strip)
            self.input_strips.append(strip)
        self.inputs_layout.addStretch(1)

        bus_specs = (
            ("A1", "Hardware Output 1", "Primary monitor bus", "hardware bus"),
            ("A2", "Hardware Output 2", "Secondary monitor bus", "hardware bus"),
            ("A3", "Hardware Output 3", "Optional monitor bus", "hardware bus"),
            ("B1", "Stream Mix", "Virtual output for OBS", "virtual bus"),
            ("B2", "Chat Mix", "Virtual output for chat apps", "virtual bus"),
            ("B3", "Record Mix", "Virtual recording bus", "virtual bus"),
        )
        for index, (code, title, subtitle, kind) in enumerate(bus_specs):
            card = BusCard(
                code,
                title,
                subtitle,
                kind,
                output_nodes,
                self.bus_targets[code],
            )
            card.target_changed.connect(self.on_bus_target_changed)
            self.outputs_layout.addWidget(card, index // 3, index % 3, Qt.AlignTop)

        outputs_title = QLabel("OUTPUT DEVICES")
        outputs_title.setStyleSheet("font-size: 14px; font-weight: 800; color: #c9b8d3;")
        self.outputs_layout.addWidget(outputs_title, 2, 0, 1, 3)
        for index, node in enumerate(output_nodes):
            strip = ChannelStrip(
                node,
                self.backend,
                with_intellipan=False,
                meter_target=monitors_by_sink_name.get(node.name),
            )
            profile = self.saved_profiles.get(node.persistence_key, {})
            strip.restore_profile(profile)
            strip.settings_changed.connect(self.on_strip_settings_changed)
            self.outputs_layout.addWidget(strip, 3 + index // 3, index % 3, Qt.AlignTop)
            self.channel_strips.append(strip)

        for strip in self.input_strips:
            strip.set_bus_targets(self.bus_targets)
        self.start_runtime_restore(generation)

    def start_runtime_restore(self, generation: int) -> None:
        targets = {
            code: target.id
            for code, target in self.bus_targets.items()
            if target is not None
        }
        input_ids = {strip.node.id for strip in self.input_strips}
        records = [
            {
                "node": strip.node,
                "meter_target": strip.meter_target,
                "profile": self.saved_profiles.get(strip.node.persistence_key, {}),
                "is_input": strip.node.id in input_ids,
            }
            for strip in self.channel_strips
        ]
        self.current_meter_ids = {
            record["meter_target"].id
            for record in records
            if record["meter_target"] is not None
        }
        task = BackgroundTask(
            lambda: self._restore_runtime(generation, records, targets, input_ids)
        )
        task.signals.finished.connect(self._runtime_restore_finished)
        # A disappearing stream is expected during Firefox churn, so a failed
        # automatic restore should not present a modal error dialog.
        self.submit_background(task)

    def _restore_runtime(
        self,
        generation: int,
        records: list[dict],
        targets: dict[str, int],
        input_ids: set[int],
    ) -> tuple[int, dict[int, dict]]:
        if self.closing or generation != self.runtime_generation:
            return generation, {}
        self.backend.cleanup_dsp_sessions(input_ids)
        wanted_meter_ids = {
            record["meter_target"].id
            for record in records
            if record["meter_target"] is not None
        }
        for meter_id in list(self.backend.meter_sessions):
            if meter_id not in wanted_meter_ids:
                self.backend.stop_meter(meter_id)

        try:
            graph_state = self.backend.graph_state() if self.backend.is_live else []
        except RuntimeError:
            graph_state = []

        restored: dict[int, dict] = {}
        for record in records:
            if self.closing or generation != self.runtime_generation:
                break
            node = record["node"]
            profile = record["profile"]
            routes: list[str] = []
            errors: list[str] = []
            ui_profile: dict | None = None

            if profile:
                fader = max(0, min(int(profile.get("fader_percent", 100)), 100)) / 100.0
                gain_db = max(0, min(int(profile.get("gain_tenths", 0)), 120)) / 10.0
                self.backend.set_volume(node.id, fader * (10.0 ** (gain_db / 20.0)))
                self.backend.set_mute(node.id, bool(profile.get("muted", False)))
            else:
                current_level, muted = self.backend.get_volume_state(node.id)
                fader_percent = round(min(current_level, 1.0) * 100.0)
                gain_tenths = (
                    round(min(12.0, 20.0 * math.log10(current_level)) * 10.0)
                    if current_level > 1.0
                    else 0
                )
                ui_profile = {
                    "fader_percent": fader_percent,
                    "gain_tenths": gain_tenths,
                    "muted": muted,
                }

            if record["is_input"]:
                desired_routes = profile.get("routes", []) if profile else []
                if profile:
                    for mode, state in self.backend.intellipan_state.get(node.id, {}).items():
                        result = self.backend.set_intellipan_dsp(
                            node.id,
                            mode,
                            float(state.get("x", 0.0)),
                            float(state.get("y", 0.0)),
                            [],
                        )
                        if not result.success:
                            errors.append(result.message)
                    if self.backend.gate_is_active(node.id):
                        result = self.backend.set_gate_dsp(node.id, [])
                        if not result.success:
                            errors.append(result.message)

                    desired_route_set = set(desired_routes)
                    for code, target_id in targets.items():
                        enabled = code in desired_route_set
                        result = self.backend.set_route(node.id, target_id, enabled)
                        if result.success:
                            if enabled:
                                routes.append(code)
                        else:
                            errors.append(result.message)
                else:
                    for code, target_id in targets.items():
                        if self.backend.route_is_active_for_source(
                            graph_state, node.id, target_id
                        ):
                            routes.append(code)

            meter_target = record["meter_target"]
            meter_available = (
                meter_target is not None and self.backend.start_meter(meter_target)
            )
            if self.closing or generation != self.runtime_generation:
                if (
                    meter_target is not None
                    and meter_target.id not in self.current_meter_ids
                ):
                    self.backend.stop_meter(meter_target.id)
                break
            restored[node.id] = {
                "routes": routes,
                "meter": meter_available,
                "errors": errors,
                "ui_profile": ui_profile,
            }
        return generation, restored

    def _runtime_restore_finished(self, result: object) -> None:
        generation, restored = result
        if self.closing or generation != self.runtime_generation:
            return
        for strip in self.channel_strips:
            state = restored.get(strip.node.id, {})
            ui_profile = state.get("ui_profile")
            if ui_profile is not None:
                strip.restore_profile(ui_profile)
            strip.set_meter_available(bool(state.get("meter", False)))
            if strip not in self.input_strips:
                continue
            for code in state.get("routes", []):
                target = self.bus_targets.get(code)
                if target is None:
                    continue
                strip.routed_targets[code] = target.id
                strip.restore_route_button(code, True)
        # PipeWire links can predate ViiZeyMix (for example links created in
        # Helvum), and a newly appeared application stream may already be
        # connected.  Reconcile the buttons with the live graph after all
        # saved settings and DSP routes have been restored.
        self.request_route_state_sync()

    def request_route_state_sync(
        self,
        codes: set[str] | None = None,
        enforce_saved: bool = False,
    ) -> None:
        if self.closing or not self.backend.is_live:
            return
        generation = self.runtime_generation
        source_ids = [strip.node.id for strip in self.input_strips]
        target_ids = {
            code: target.id
            for code, target in self.bus_targets.items()
            if target is not None and (codes is None or code in codes)
        }
        if not source_ids or not target_ids:
            return
        profiles = {
            strip.node.id: self.saved_profiles.get(strip.node.persistence_key, {})
            for strip in self.input_strips
        }
        task = BackgroundTask(
            lambda: self._read_route_states(
                generation,
                source_ids,
                target_ids,
                profiles,
                enforce_saved,
            )
        )
        task.signals.finished.connect(self._route_state_sync_finished)
        # A stream disappearing during this read is normal and will be
        # reconciled by the next discovery pass.
        self.submit_background(task)

    def _read_route_states(
        self,
        generation: int,
        source_ids: list[int],
        target_ids: dict[str, int],
        profiles: dict[int, dict],
        enforce_saved: bool,
    ) -> tuple[int, dict[str, int], dict[int, set[str]]]:
        if enforce_saved:
            for source_id in source_ids:
                profile = profiles.get(source_id, {})
                if not profile:
                    continue
                desired = set(profile.get("routes", []))
                for code, target_id in target_ids.items():
                    self.backend.set_route(
                        source_id,
                        target_id,
                        code in desired,
                    )
        state = self.backend.graph_state()
        active = self.backend.active_bus_routes(state, source_ids, target_ids)
        return generation, target_ids, active

    def _route_state_sync_finished(self, result: object) -> None:
        generation, target_ids, active = result
        if self.closing or generation != self.runtime_generation:
            return
        # Ignore a worker result if a bus was reassigned while it was reading
        # the graph.  The reassignment starts a fresh synchronization pass.
        for code, target_id in target_ids.items():
            current = self.bus_targets.get(code)
            if current is None or current.id != target_id:
                return
        for strip in self.input_strips:
            active_codes = active.get(strip.node.id, set())
            for code, target_id in target_ids.items():
                strip.sync_route_state(code, target_id, code in active_codes)

    def on_strip_settings_changed(self, strip: ChannelStrip) -> None:
        key = strip.node.persistence_key
        profile = strip.profile()
        self.saved_profiles[key] = profile
        try:
            self.backend.save_channel_profile(key, profile)
        except OSError as error:
            self.show_error(f"Could not save channel settings: {error}")

    def on_bus_target_changed(self, code: str, target: AudioNode | None) -> None:
        old_target = self.bus_targets.get(code)
        if old_target == target:
            return
        for strip in self.input_strips:
            strip.detach_route_preserving_profile(code)
        self.bus_targets[code] = target
        if code.startswith("A"):
            self.saved_bus_names = {
                bus_code: bus_target.name
                for bus_code, bus_target in self.bus_targets.items()
                if bus_code.startswith("A") and bus_target is not None
            }
            try:
                self.backend.save_bus_assignments(self.saved_bus_names)
            except OSError as error:
                self.show_error(f"Could not save bus assignment: {error}")
        for strip in self.input_strips:
            strip.set_bus_targets(self.bus_targets)

        if target is not None:
            self.request_route_state_sync({code}, enforce_saved=True)

    def on_route_requested(self, strip: ChannelStrip, code: str, enabled: bool) -> None:
        target = self.bus_targets.get(code)
        target_id = target.id if target is not None else None
        if not enabled:
            target_id = strip.routed_targets.get(code, target_id)
        if target_id is None:
            strip.restore_route_button(code, not enabled)
            self.show_error(f"Assign an output to {code} first")
            return

        result = self.backend.set_route(strip.node.id, target_id, enabled)
        if not result.success:
            strip.restore_route_button(code, not enabled)
            self.show_error(result.message)
            return

        if enabled:
            strip.routed_targets[code] = target_id
        else:
            strip.routed_targets.pop(code, None)
        self.on_strip_settings_changed(strip)

    def update_meters(self) -> None:
        for strip in self.channel_strips:
            strip.update_meter()

    def closeEvent(self, event) -> None:
        self.closing = True
        self.timer.stop()
        self.discovery_timer.stop()
        self.thread_pool.clear()
        self.background_tasks.clear()
        for strip in self.input_strips:
            self.backend.deactivate_intellipan_dsp(
                strip.node.id,
                list(strip.routed_targets.values()),
            )
        self.backend.begin_shutdown()
        super().closeEvent(event)


def main() -> int:
    if "--version" in sys.argv or "-V" in sys.argv:
        print(f"ViiZeyMix {__version__}")
        return 0
    app = QApplication(sys.argv)
    app.setApplicationName("ViiZeyMix")
    app.setApplicationDisplayName("ViiZeyMix")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("PetLucy")
    app.setDesktopFileName("io.github.petlucy.viizeymix")
    app.setStyleSheet(APP_QSS)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
