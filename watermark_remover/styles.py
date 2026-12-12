"""界面样式。"""

APP_STYLE = """
QWidget {
    color: #1f2937;
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 13px;
}
QMainWindow { background: #f3f4f6; }
QToolBar {
    background: #ffffff;
    border: none;
    border-bottom: 1px solid #e5e7eb;
    padding: 4px 8px;
    spacing: 4px;
}
QToolBar QToolButton {
    padding: 6px 10px;
    border-radius: 6px;
    color: #374151;
}
QToolBar QToolButton:hover { background: #eef2ff; }
QToolBar QToolButton:disabled { color: #9ca3af; }
QMenuBar { background: #ffffff; border-bottom: 1px solid #e5e7eb; }
QMenuBar::item { padding: 5px 10px; background: transparent; }
QMenuBar::item:selected { background: #eef2ff; border-radius: 4px; }
QMenu { background: #ffffff; border: 1px solid #e5e7eb; padding: 4px; }
QMenu::item { padding: 6px 24px 6px 18px; border-radius: 4px; }
QMenu::item:selected { background: #eef2ff; }

QGroupBox {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    margin-top: 16px;
    padding: 14px 8px 8px 8px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    top: 2px;
    padding: 0 4px;
    color: #374151;
}
QGroupBox QWidget { font-weight: 400; }

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #ffffff;
    border: 1px solid #d1d5db;
    border-radius: 6px;
    padding: 3px 6px;
    min-height: 22px;
    selection-background-color: #bfdbfe;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border-color: #3b82f6;
}
QLineEdit:read-only { background: #f9fafb; color: #4b5563; }
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    selection-background-color: #dbeafe;
    selection-color: #1e3a8a;
    outline: none;
}

QPushButton {
    background: #ffffff;
    border: 1px solid #d1d5db;
    border-radius: 6px;
    padding: 5px 12px;
    color: #374151;
}
QPushButton:hover { background: #f9fafb; border-color: #9ca3af; }
QPushButton:pressed { background: #eef2f7; }
QPushButton:disabled {
    color: #9ca3af;
    background: #f3f4f6;
    border-color: #e5e7eb;
}
QPushButton#primaryBtn {
    background: #2563eb;
    color: #ffffff;
    border: none;
    font-weight: 700;
    letter-spacing: 1px;
}
QPushButton#primaryBtn:hover { background: #1d4ed8; }
QPushButton#primaryBtn:pressed { background: #1e40af; }
QPushButton#primaryBtn:disabled { background: #bfdbfe; color: #eff6ff; }

QListWidget {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 6px;
    outline: none;
}
QListWidget::item { padding: 5px 6px; border-radius: 4px; }
QListWidget::item:selected { background: #dbeafe; color: #1e3a8a; }
QListWidget::item:hover { background: #f1f5f9; }

QSlider::groove:horizontal {
    height: 4px;
    background: #e5e7eb;
    border-radius: 2px;
}
QSlider::sub-page:horizontal { background: #93c5fd; border-radius: 2px; }
QSlider::handle:horizontal {
    width: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background: #2563eb;
}
QSlider::handle:horizontal:hover { background: #1d4ed8; }

QProgressBar {
    border: 1px solid #e5e7eb;
    border-radius: 4px;
    background: #f3f4f6;
    text-align: center;
    font-size: 11px;
    max-height: 14px;
}
QProgressBar::chunk { background: #2563eb; border-radius: 3px; }

QStatusBar {
    background: #ffffff;
    border-top: 1px solid #e5e7eb;
    font-size: 12px;
    color: #4b5563;
}
QPlainTextEdit {
    background: #0f172a;
    color: #cbd5e1;
    border: none;
    border-radius: 6px;
    font-family: Consolas, "Courier New", monospace;
    font-size: 12px;
    selection-background-color: #1e40af;
}

QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #cbd5e1; border-radius: 5px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QSplitter::handle { background: transparent; }
QSplitter::handle:vertical { height: 6px; }
QSplitter::handle:horizontal { width: 6px; }
QCheckBox { spacing: 6px; }
QCheckBox::indicator {
    width: 16px; height: 16px;
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    background: #ffffff;
}
QCheckBox::indicator:checked { background: #2563eb; border-color: #2563eb; }
QMessageBox { background: #ffffff; }
QToolTip {
    background: #111827;
    color: #f9fafb;
    border: none;
    padding: 5px 8px;
    border-radius: 4px;
}
"""
