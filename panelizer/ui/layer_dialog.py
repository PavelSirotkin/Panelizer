"""Диалог проверки и ручной правки назначения слоёв при загрузке файлов."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from panelizer.layers import (
    ALL_LAYERS,
    LAYER_META,
    SOURCE_LABELS,
    DetectedFile,
    ImportTarget,
    LayerId,
)

__all__ = ["LayerImportDialog"]

_TARGET_CHOICES: tuple[tuple[str, ImportTarget], ...] = (
    *((LAYER_META[lid].label, lid) for lid in ALL_LAYERS),
    ("Сверловка (Excellon)", "drill"),
    ("Пропустить", "skip"),
)


class LayerImportDialog(QDialog):
    """Окно подтверждения/правки соответствия «файл -> слой»."""

    def __init__(
        self,
        detected: Sequence[DetectedFile],
        *,
        fallback_layer: LayerId = LayerId.COPPER_TOP,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Назначение слоёв")
        self.setMinimumWidth(620)
        self._detected = list(detected)
        self._combos: list[QComboBox] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        intro = QLabel(
            "Проверьте автоматически определённые слои. "
            "Несколько файлов сверловки будут объединены.",
            self,
        )
        intro.setObjectName("mutedStatus")
        intro.setWordWrap(True)
        root.addWidget(intro)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget(scroll)
        grid = QGridLayout(inner)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)

        hdr_file = QLabel("ФАЙЛ", inner)
        hdr_file.setObjectName("cardTitle")
        hdr_target = QLabel("СЛОЙ", inner)
        hdr_target.setObjectName("cardTitle")
        hdr_src = QLabel("ОПРЕДЕЛЕНО", inner)
        hdr_src.setObjectName("cardTitle")
        grid.addWidget(hdr_file, 0, 0)
        grid.addWidget(hdr_target, 0, 1)
        grid.addWidget(hdr_src, 0, 2)

        for row_idx, item in enumerate(self._detected, start=1):
            name_lbl = QLabel(item.path.name, inner)
            name_lbl.setToolTip(str(item.path))
            name_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

            combo = QComboBox(inner)
            combo.setMinimumWidth(190)
            for label, target in _TARGET_CHOICES:
                combo.addItem(label, target)

            initial: ImportTarget = item.target
            if initial == "skip" and item.source == "" and len(self._detected) == 1:
                initial = fallback_layer
            for idx in range(combo.count()):
                if combo.itemData(idx) == initial:
                    combo.setCurrentIndex(idx)
                    break
            combo.currentIndexChanged.connect(self._update_hint)
            self._combos.append(combo)

            src_text = SOURCE_LABELS.get(item.source, item.source or "не опознан")
            src_lbl = QLabel(src_text, inner)
            src_lbl.setObjectName("mutedStatus")

            grid.addWidget(name_lbl, row_idx, 0)
            grid.addWidget(combo, row_idx, 1)
            grid.addWidget(src_lbl, row_idx, 2)

        grid.setColumnStretch(0, 1)
        scroll.setWidget(inner)
        root.addWidget(scroll, stretch=1)

        self.warning_label = QLabel("", self)
        self.warning_label.setWordWrap(True)
        self.warning_label.setStyleSheet("color: #f0c674;")
        root.addWidget(self.warning_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Загрузить")
            ok_btn.setObjectName("primaryButton")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if cancel_btn is not None:
            cancel_btn.setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        btn_row.addWidget(buttons)
        root.addLayout(btn_row)

        self._update_hint()

        self.ensurePolished()
        inner.adjustSize()
        content_size = inner.sizeHint()
        screen = (
            parent.screen()
            if parent is not None and parent.screen() is not None
            else QApplication.primaryScreen()
        )
        if screen is not None:
            avail = screen.availableGeometry()
            max_w = int(avail.width() * 0.85)
            max_h = int(avail.height() * 0.80)
        else:
            max_w, max_h = 1200, 760
        scroll.setMinimumSize(
            min(content_size.width() + 28, max_w - 40),
            min(content_size.height() + 12, max_h - 140),
        )
        layout = self.layout()
        if layout is not None:
            layout.activate()
        hint = self.sizeHint()
        self.resize(min(hint.width(), max_w), min(hint.height(), max_h))

    def _update_hint(self) -> None:
        counts = Counter(
            target
            for _, target in self.assignments()
            if isinstance(target, LayerId)
        )
        dups = [LAYER_META[lid].label for lid, cnt in counts.items() if cnt > 1]
        drill_count = sum(1 for _, target in self.assignments() if target == "drill")

        notes: list[str] = []
        if dups:
            notes.append(
                f"Несколько файлов назначено на слой: {', '.join(dups)} "
                "(будет использован последний)."
            )
        if drill_count > 1:
            notes.append(f"Файлов сверловки: {drill_count} — будут объединены в один.")
        self.warning_label.setText(" ".join(notes))

    def assignments(self) -> list[tuple[Path, ImportTarget]]:
        """Вернуть список (путь, выбранный слой)."""
        return [
            (item.path, combo.currentData())
            for item, combo in zip(self._detected, self._combos, strict=True)
        ]
