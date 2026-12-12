"""主窗口：文件加载、预览、区域编辑、自动分析与处理流程。"""
from __future__ import annotations

import os
import tempfile
import time

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox, QSplitter,
    QStyle, QToolBar, QVBoxLayout, QWidget,
)

from ..analyzer import SCOPE_LABELS
from ..ffmpeg import (
    FFmpegError, MediaInfo, Tools, available_encoders, probe, resolve_tools,
)
from ..image_ops import (
    IMAGE_EXTS, is_image_path, load_image_bgr, render_image_preview,
)
from ..models import AnalysisResult, Candidate, Method, Region, method_color
from ..processor import (
    MASK_FILENAME, EncodeSettings, build_output_command, build_preview_filter,
    default_output_path, write_removelogo_mask,
)
from ..utils import bgr_to_qimage, format_seconds
from ..workers import AnalysisWorker, FrameGrabber, ImageProcessWorker, ProcessWorker
from .preview import PreviewWidget

ENCODER_ITEMS = [
    ("libx264", "H.264 / libx264（兼容性最好）"),
    ("libx265", "H.265 / libx265（更省体积）"),
    ("h264_nvenc", "H.264 / NVENC（NVIDIA 显卡加速）"),
    ("hevc_nvenc", "H.265 / NVENC（NVIDIA 显卡加速）"),
]
AUDIO_ITEMS = [
    ("auto", "自动（能复制则复制）"),
    ("copy", "复制原音轨"),
    ("aac", "重新编码 AAC 192k"),
    ("none", "移除音轨"),
]
CONTAINER_ITEMS = [("mp4", "MP4"), ("mkv", "MKV"), ("mov", "MOV")]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("视频图片去水印工具")
        self.resize(1280, 840)
        self.setMinimumSize(1024, 700)
        self.setAcceptDrops(True)

        self.settings = QSettings("OpenCodeTools", "WatermarkRemover")
        self.tools: Tools | None = None
        self.info: MediaInfo | None = None
        self.regions: list[Region] = []
        self.candidates: list[Candidate] = []
        self.selected: int = -1
        self.current_time: float = 0.0
        self.frame_grabber: FrameGrabber | None = None
        self.analysis_result: AnalysisResult | None = None
        self._analysis_thread: AnalysisWorker | None = None
        self._analysis_busy = False
        self._one_click_pending = False
        self._proc_worker: ProcessWorker | None = None
        self._proc_workdir: str | None = None
        self._last_output: str | None = None
        self._frame_token = 0
        self._heat_image = None
        self._updating_editor = False
        self._available_encoders: set[str] = set()
        self._image_bgr = None

        self._frame_timer = QTimer(self)
        self._frame_timer.setSingleShot(True)
        self._frame_timer.setInterval(160)
        self._frame_timer.timeout.connect(self._request_frame)

        self._build_ui()
        self._restore_settings()
        self._resolve_tools(initial=True)
        self._update_actions()

    # ==================================================================
    # UI 构建
    # ==================================================================
    def _build_ui(self) -> None:
        self._build_actions()
        self._build_toolbar()
        self._build_menu()

        self.h_splitter = QSplitter(Qt.Horizontal)
        self.h_splitter.addWidget(self._build_left_panel())
        self.h_splitter.addWidget(self._build_center_panel())
        self.h_splitter.addWidget(self._build_right_panel())
        self.h_splitter.setStretchFactor(0, 0)
        self.h_splitter.setStretchFactor(1, 1)
        self.h_splitter.setStretchFactor(2, 0)
        self.h_splitter.setSizes([300, 700, 360])
        self.h_splitter.setChildrenCollapsible(False)

        self.log_group = QGroupBox("运行日志")
        log_layout = QVBoxLayout(self.log_group)
        log_layout.setContentsMargins(8, 8, 8, 8)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        self.log_view.setPlaceholderText("处理日志会显示在这里…")
        log_layout.addWidget(self.log_view)
        self.log_group.setVisible(False)

        self.v_splitter = QSplitter(Qt.Vertical)
        self.v_splitter.addWidget(self.h_splitter)
        self.v_splitter.addWidget(self.log_group)
        self.v_splitter.setStretchFactor(0, 1)
        self.v_splitter.setStretchFactor(1, 0)
        self.v_splitter.setSizes([700, 140])

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(8)
        layout.addWidget(self.v_splitter)
        self.setCentralWidget(central)

        status = self.statusBar()
        status.setSizeGripEnabled(True)
        self.status_label = QLabel("就绪")
        self.status_label.setMinimumWidth(320)
        status.addWidget(self.status_label, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedWidth(240)
        self.progress.setTextVisible(True)
        self.progress.setFormat("%p%")
        status.addPermanentWidget(self.progress)

        self.ffmpeg_label = QLabel("FFmpeg：检测中…")
        self.ffmpeg_label.setStyleSheet("color:#6b7280; padding-left:8px;")
        status.addPermanentWidget(self.ffmpeg_label)

        self.preview.cursorMoved.connect(self._on_cursor_moved)

    def _build_actions(self) -> None:
        style = self.style()

        self.act_open = QAction(style.standardIcon(QStyle.SP_DialogOpenButton), "打开视频", self)
        self.act_open.setShortcut(QKeySequence.Open)
        self.act_open.triggered.connect(self._open_video)

        self.act_analyze = QAction(style.standardIcon(QStyle.SP_FileDialogContentsView), "自动分析", self)
        self.act_analyze.setShortcut("Ctrl+R")
        self.act_analyze.triggered.connect(lambda: self._start_analysis(then_process=False))

        self.act_start = QAction(style.standardIcon(QStyle.SP_MediaPlay), "开始处理", self)
        self.act_start.setShortcut("F5")
        self.act_start.triggered.connect(self._start_processing)

        self.act_cancel = QAction(style.standardIcon(QStyle.SP_BrowserStop), "取消", self)
        self.act_cancel.setShortcut("Esc")
        self.act_cancel.triggered.connect(self._cancel_processing)

        self.act_log = QAction("日志", self)
        self.act_log.setCheckable(True)
        self.act_log.toggled.connect(self._toggle_log)

        self.act_ffmpeg = QAction("指定 FFmpeg…", self)
        self.act_ffmpeg.triggered.connect(self._prompt_ffmpeg)

        self.act_open_outdir = QAction("打开输出目录", self)
        self.act_open_outdir.triggered.connect(self._open_output_dir)

        self.act_help = QAction("使用说明", self)
        self.act_help.triggered.connect(self._show_help)

        self.act_about = QAction("关于", self)
        self.act_about.triggered.connect(self._show_about)

        self.act_quit = QAction("退出", self)
        self.act_quit.setShortcut("Ctrl+Q")
        self.act_quit.triggered.connect(self.close)

    def _build_toolbar(self) -> None:
        bar = QToolBar("主工具栏")
        bar.setMovable(False)
        bar.setIconSize(QSize(18, 18))
        bar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        bar.addAction(self.act_open)
        bar.addSeparator()
        bar.addAction(self.act_analyze)
        bar.addAction(self.act_start)
        bar.addAction(self.act_cancel)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        bar.addWidget(spacer)
        bar.addAction(self.act_log)
        self.addToolBar(bar)

    def _build_menu(self) -> None:
        menu = self.menuBar()
        file_menu = menu.addMenu("文件(&F)")
        file_menu.addAction(self.act_open)
        file_menu.addSeparator()
        file_menu.addAction(self.act_quit)

        tool_menu = menu.addMenu("工具(&T)")
        tool_menu.addAction(self.act_ffmpeg)
        tool_menu.addAction(self.act_open_outdir)
        tool_menu.addSeparator()
        tool_menu.addAction(self.act_log)

        help_menu = menu.addMenu("帮助(&H)")
        help_menu.addAction(self.act_help)
        help_menu.addAction(self.act_about)

    def _group(self, title: str) -> QGroupBox:
        box = QGroupBox(title)
        return box

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 4, 0)
        outer.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(8)

        info_box = self._group("视频信息")
        info_layout = QVBoxLayout(info_box)
        self.thumb_label = QLabel("暂无视频")
        self.thumb_label.setAlignment(Qt.AlignCenter)
        self.thumb_label.setMinimumHeight(110)
        self.thumb_label.setStyleSheet(
            "background:#12141a; color:#6b7280; border-radius:6px;"
        )
        self.thumb_label.setScaledContents(False)
        info_layout.addWidget(self.thumb_label)
        self.info_label = QLabel("尚未加载视频")
        self.info_label.setWordWrap(True)
        self.info_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        info_layout.addWidget(self.info_label)
        layout.addWidget(info_box)

        analyze_box = self._group("自动分析")
        analyze_layout = QFormLayout(analyze_box)
        self.sample_spin = QSpinBox()
        self.sample_spin.setRange(4, 80)
        self.sample_spin.setValue(16)
        self.sample_spin.setSuffix(" 帧")
        analyze_layout.addRow("采样帧数", self.sample_spin)

        self.scope_combo = QComboBox()
        for key, label in SCOPE_LABELS.items():
            self.scope_combo.addItem(label, key)
        analyze_layout.addRow("搜索范围", self.scope_combo)

        self.sens_slider = QSlider(Qt.Horizontal)
        self.sens_slider.setRange(0, 100)
        self.sens_slider.setValue(55)
        self.sens_label = QLabel("55%")
        self.sens_label.setFixedWidth(40)
        sens_row = QWidget()
        sens_layout = QHBoxLayout(sens_row)
        sens_layout.setContentsMargins(0, 0, 0, 0)
        sens_layout.setSpacing(6)
        sens_layout.addWidget(self.sens_slider, 1)
        sens_layout.addWidget(self.sens_label)
        self.sens_slider.valueChanged.connect(
            lambda v: self.sens_label.setText(f"{v}%")
        )
        analyze_layout.addRow("检测灵敏度", sens_row)

        self.btn_analyze = QPushButton("开始分析画面")
        self.btn_analyze.clicked.connect(lambda: self._start_analysis(then_process=False))
        analyze_layout.addRow(self.btn_analyze)

        self.analysis_hint = QLabel("通过多帧对比找出固定不变的水印区域。")
        self.analysis_hint.setWordWrap(True)
        self.analysis_hint.setStyleSheet("color:#6b7280;")
        analyze_layout.addRow(self.analysis_hint)
        layout.addWidget(analyze_box)

        cand_box = self._group("候选区域")
        cand_layout = QVBoxLayout(cand_box)
        self.cand_list = QListWidget()
        self.cand_list.setIconSize(QSize(72, 40))
        self.cand_list.setMinimumHeight(140)
        self.cand_list.itemDoubleClicked.connect(lambda _item: self._apply_candidate())
        cand_layout.addWidget(self.cand_list)
        self.btn_apply_cand = QPushButton("将选中候选加入处理区域")
        self.btn_apply_cand.clicked.connect(self._apply_candidate)
        cand_layout.addWidget(self.btn_apply_cand)
        layout.addWidget(cand_box)

        tip = QLabel(
            "小提示：\n"
            "• 分析结果只是建议，双击候选即可套用。\n"
            "• 也可以在画面上直接拖拽框选，拖角点微调。\n"
            "• 框选范围建议略大于水印 2~6 像素。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#6b7280; padding:2px 4px;")
        layout.addWidget(tip)
        layout.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        self.analyze_progress = QProgressBar()
        self.analyze_progress.setRange(0, 0)
        self.analyze_progress.setVisible(False)
        outer.addWidget(self.analyze_progress)

        return panel

    def _build_center_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.preview = PreviewWidget()
        self.preview.regionCreated.connect(self._on_region_created)
        self.preview.regionDeleted.connect(self._delete_region)
        self.preview.regionGeometryChanged.connect(self._on_geometry_changed)
        self.preview.regionSelected.connect(self._on_preview_selection)
        layout.addWidget(self.preview, 1)

        bar = QWidget()
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(4, 0, 4, 0)
        bar_layout.setSpacing(10)

        self.time_slider = QSlider(Qt.Horizontal)
        self.time_slider.setRange(0, 1000)
        self.time_slider.valueChanged.connect(self._on_time_slider)
        bar_layout.addWidget(self.time_slider, 1)

        self.time_label = QLabel("00:00.00 / 00:00.00")
        self.time_label.setMinimumWidth(150)
        self.time_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bar_layout.addWidget(self.time_label)

        self.chk_processed = QCheckBox("预览处理效果")
        self.chk_processed.setToolTip("在当前帧上实时应用所选处理方式，方便检查效果")
        self.chk_processed.toggled.connect(self._request_frame)
        bar_layout.addWidget(self.chk_processed)

        self.chk_heat = QCheckBox("热力图")
        self.chk_heat.setToolTip("显示自动分析得到的水印概率热力图")
        self.chk_heat.setEnabled(False)
        self.chk_heat.toggled.connect(self._on_heat_toggled)
        bar_layout.addWidget(self.chk_heat)

        layout.addWidget(bar)

        self.preview_hint = QLabel("在画面上拖拽框选水印区域　·　滚轮缩放　·　中键拖动平移　·　Delete 删除选中区域")
        self.preview_hint.setStyleSheet("color:#6b7280; padding-left:6px;")
        layout.addWidget(self.preview_hint)
        return panel

    def _build_right_panel(self) -> QWidget:
        panel = QWidget()
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(4, 0, 0, 0)
        outer.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(8)

        region_box = self._group("水印区域")
        region_layout = QVBoxLayout(region_box)
        self.region_list = QListWidget()
        self.region_list.setMinimumHeight(96)
        self.region_list.currentRowChanged.connect(self._on_list_selection)
        region_layout.addWidget(self.region_list)
        row = QHBoxLayout()
        self.btn_add_region = QPushButton("新增区域")
        self.btn_add_region.clicked.connect(lambda: self._add_region(None))
        self.btn_del_region = QPushButton("删除")
        self.btn_del_region.clicked.connect(lambda: self._delete_region(self.selected))
        self.btn_clear_regions = QPushButton("清空")
        self.btn_clear_regions.clicked.connect(self._clear_regions)
        row.addWidget(self.btn_add_region)
        row.addWidget(self.btn_del_region)
        row.addWidget(self.btn_clear_regions)
        region_layout.addLayout(row)
        layout.addWidget(region_box)

        self.editor_box = self._group("区域参数")
        form = QFormLayout(self.editor_box)
        self.form = form

        self.method_combo = QComboBox()
        for method in (Method.DELOGO, Method.BLUR, Method.MOSAIC, Method.REMOVELOGO):
            self.method_combo.addItem(method.label, method.value)
        form.addRow("处理方式", self.method_combo)

        self.spin_x = QSpinBox(); self.spin_x.setRange(0, 20000)
        self.spin_y = QSpinBox(); self.spin_y.setRange(0, 20000)
        self.spin_w = QSpinBox(); self.spin_w.setRange(2, 20000)
        self.spin_h = QSpinBox(); self.spin_h.setRange(2, 20000)
        geo = QWidget()
        geo_layout = QGridLayout(geo)
        geo_layout.setContentsMargins(0, 0, 0, 0)
        geo_layout.setSpacing(4)
        geo_layout.addWidget(QLabel("X"), 0, 0)
        geo_layout.addWidget(self.spin_x, 0, 1)
        geo_layout.addWidget(QLabel("Y"), 0, 2)
        geo_layout.addWidget(self.spin_y, 0, 3)
        geo_layout.addWidget(QLabel("宽"), 1, 0)
        geo_layout.addWidget(self.spin_w, 1, 1)
        geo_layout.addWidget(QLabel("高"), 1, 2)
        geo_layout.addWidget(self.spin_h, 1, 3)
        form.addRow("位置尺寸", geo)

        self.spin_margin = QSpinBox()
        self.spin_margin.setRange(0, 200)
        self.spin_margin.setSuffix(" px")
        form.addRow("扩展边距", self.spin_margin)

        self.blur_spin = QDoubleSpinBox()
        self.blur_spin.setRange(1.0, 200.0)
        self.blur_spin.setDecimals(1)
        self.blur_spin.setSingleStep(1.0)
        form.addRow("模糊强度", self.blur_spin)

        self.block_spin = QSpinBox()
        self.block_spin.setRange(2, 200)
        self.block_spin.setSuffix(" px")
        form.addRow("马赛克块", self.block_spin)

        self.chk_time = QCheckBox("仅在该时段处理")
        form.addRow(self.chk_time)
        self.time_start_spin = QDoubleSpinBox()
        self.time_start_spin.setRange(0.0, 36000.0)
        self.time_start_spin.setDecimals(1)
        self.time_start_spin.setSuffix(" 秒")
        self.time_end_spin = QDoubleSpinBox()
        self.time_end_spin.setRange(0.0, 36000.0)
        self.time_end_spin.setDecimals(1)
        self.time_end_spin.setSuffix(" 秒")
        time_row = QWidget()
        time_layout = QHBoxLayout(time_row)
        time_layout.setContentsMargins(0, 0, 0, 0)
        time_layout.setSpacing(4)
        time_layout.addWidget(QLabel("起"))
        time_layout.addWidget(self.time_start_spin, 1)
        time_layout.addWidget(QLabel("止"))
        time_layout.addWidget(self.time_end_spin, 1)
        self.time_row = time_row
        form.addRow(time_row)

        self.method_hint = QLabel("")
        self.method_hint.setWordWrap(True)
        self.method_hint.setStyleSheet("color:#6b7280;")
        form.addRow(self.method_hint)

        for widget in (self.method_combo, self.spin_x, self.spin_y, self.spin_w,
                       self.spin_h, self.spin_margin, self.blur_spin, self.block_spin,
                       self.chk_time, self.time_start_spin, self.time_end_spin):
            if isinstance(widget, QCheckBox):
                widget.toggled.connect(self._on_editor_changed)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._on_editor_changed)
            else:
                widget.valueChanged.connect(self._on_editor_changed)

        self.editor_box.setEnabled(False)
        layout.addWidget(self.editor_box)

        output_box = self._group("输出设置")
        out_form = QFormLayout(output_box)
        self.out_form = out_form

        self.encoder_combo = QComboBox()
        out_form.addRow("视频编码", self.encoder_combo)

        self.crf_slider = QSlider(Qt.Horizontal)
        self.crf_slider.setRange(0, 51)
        self.crf_slider.setValue(20)
        self.crf_value = QLabel("20")
        self.crf_value.setFixedWidth(28)
        crf_row = QWidget()
        crf_layout = QHBoxLayout(crf_row)
        crf_layout.setContentsMargins(0, 0, 0, 0)
        crf_layout.setSpacing(6)
        crf_layout.addWidget(self.crf_slider, 1)
        crf_layout.addWidget(self.crf_value)
        self.crf_row = crf_row
        self.crf_slider.valueChanged.connect(lambda v: self.crf_value.setText(str(v)))
        out_form.addRow("质量 CRF", crf_row)

        self.preset_combo = QComboBox()
        for preset in ("ultrafast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"):
            self.preset_combo.addItem(preset, preset)
        self.preset_combo.setCurrentText("medium")
        out_form.addRow("编码速度", self.preset_combo)

        self.audio_combo = QComboBox()
        for key, label in AUDIO_ITEMS:
            self.audio_combo.addItem(label, key)
        out_form.addRow("音轨", self.audio_combo)

        self.container_combo = QComboBox()
        for key, label in CONTAINER_ITEMS:
            self.container_combo.addItem(label, key)
        self.container_combo.currentIndexChanged.connect(self._on_container_changed)
        out_form.addRow("封装格式", self.container_combo)

        self.img_quality_spin = QSpinBox()
        self.img_quality_spin.setRange(50, 100)
        self.img_quality_spin.setValue(95)
        self.img_quality_spin.setSuffix(" %")
        self.img_quality_spin.setToolTip("JPG / WebP 输出质量；PNG 为无损格式，此选项不生效")
        out_form.addRow("图片质量", self.img_quality_spin)

        self.chk_auto_name = QCheckBox("自动命名（原名_无水印）")
        self.chk_auto_name.setChecked(True)
        self.chk_auto_name.toggled.connect(self._on_auto_name_toggled)
        out_form.addRow(self.chk_auto_name)

        path_row = QWidget()
        path_layout = QHBoxLayout(path_row)
        path_layout.setContentsMargins(0, 0, 0, 0)
        path_layout.setSpacing(4)
        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("输出文件路径")
        self.btn_browse_out = QPushButton("浏览")
        self.btn_browse_out.clicked.connect(self._browse_output)
        path_layout.addWidget(self.output_edit, 1)
        path_layout.addWidget(self.btn_browse_out)
        out_form.addRow("输出文件", path_row)

        layout.addWidget(output_box)
        layout.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        buttons = QWidget()
        btn_layout = QVBoxLayout(buttons)
        btn_layout.setContentsMargins(0, 4, 0, 0)
        btn_layout.setSpacing(6)

        self.btn_one_click = QPushButton("一键去水印")
        self.btn_one_click.setObjectName("primaryBtn")
        self.btn_one_click.setMinimumHeight(40)
        self.btn_one_click.setToolTip("自动分析并套用最佳区域，然后立即开始处理")
        self.btn_one_click.clicked.connect(self._one_click)
        btn_layout.addWidget(self.btn_one_click)

        self.btn_start = QPushButton("开始处理")
        self.btn_start.setMinimumHeight(36)
        self.btn_start.clicked.connect(self._start_processing)
        btn_layout.addWidget(self.btn_start)

        self.btn_cancel = QPushButton("取消处理")
        self.btn_cancel.clicked.connect(self._cancel_processing)
        self.btn_cancel.setVisible(False)
        btn_layout.addWidget(self.btn_cancel)
        outer.addWidget(buttons)
        return panel

    # ==================================================================
    # FFmpeg / 设置
    # ==================================================================
    def _resolve_tools(self, initial: bool = False) -> bool:
        custom = self.settings.value("ffmpeg_path", "", str) or None
        try:
            self.tools = resolve_tools(custom)
        except FFmpegError as exc:
            self.tools = None
            self.ffmpeg_label.setText("FFmpeg：未找到")
            self.ffmpeg_label.setStyleSheet("color:#dc2626; padding-left:8px;")
            if initial:
                QTimer.singleShot(300, lambda: self._prompt_ffmpeg(str(exc)))
            return False

        if self.frame_grabber is not None:
            self.frame_grabber.shutdown()
        self.frame_grabber = FrameGrabber(self.tools, self)
        self.frame_grabber.imageReady.connect(self._on_frame_ready)
        self.frame_grabber.failed.connect(self._on_frame_failed)

        self._available_encoders = available_encoders(self.tools)
        self._populate_encoders()
        self.ffmpeg_label.setText("FFmpeg：就绪")
        self.ffmpeg_label.setStyleSheet("color:#059669; padding-left:8px;")
        self._log(f"FFmpeg: {self.tools.ffmpeg}")
        return True

    def _populate_encoders(self) -> None:
        current = self.settings.value("encoder", "libx264", str)
        self.encoder_combo.blockSignals(True)
        self.encoder_combo.clear()
        for key, label in ENCODER_ITEMS:
            if key in self._available_encoders or key == "libx264":
                self.encoder_combo.addItem(label, key)
        index = self.encoder_combo.findData(current)
        if index >= 0:
            self.encoder_combo.setCurrentIndex(index)
        self.encoder_combo.blockSignals(False)

    def _prompt_ffmpeg(self, message: str | None = None) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("需要 FFmpeg")
        box.setText("本工具需要 FFmpeg 才能分析视频并去水印。")
        box.setInformativeText(message or "请选择 ffmpeg.exe 的位置，或把它加入系统 PATH。")
        locate = box.addButton("选择 ffmpeg.exe…", QMessageBox.AcceptRole)
        find = box.addButton("自动检测", QMessageBox.ActionRole)
        box.addButton("稍后", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is locate:
            start_dir = self.settings.value("last_dir", "", str) or ""
            path, _ = QFileDialog.getOpenFileName(
                self, "选择 ffmpeg.exe", start_dir,
                "FFmpeg (ffmpeg.exe);;可执行文件 (*.exe);;所有文件 (*)",
            )
            if path:
                self.settings.setValue("ffmpeg_path", path)
                if self._resolve_tools(initial=False):
                    self._restore_encoder_setting()
        elif box.clickedButton() is find:
            self.settings.setValue("ffmpeg_path", "")
            if self._resolve_tools(initial=False):
                self._restore_encoder_setting()

    def _restore_encoder_setting(self) -> None:
        current = self.settings.value("encoder", "libx264", str)
        index = self.encoder_combo.findData(current)
        if index >= 0:
            self.encoder_combo.setCurrentIndex(index)

    def _restore_settings(self) -> None:
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        self.sample_spin.setValue(int(self.settings.value("sample_count", 16)))
        self.sens_slider.setValue(int(self.settings.value("sensitivity", 55)))
        idx = self.scope_combo.findData(self.settings.value("scope", "full", str))
        if idx >= 0:
            self.scope_combo.setCurrentIndex(idx)
        idx = self.encoder_combo.findData(self.settings.value("encoder", "libx264", str))
        if idx >= 0:
            self.encoder_combo.setCurrentIndex(idx)
        self.crf_slider.setValue(int(self.settings.value("crf", 20)))
        idx = self.preset_combo.findData(self.settings.value("preset", "medium", str))
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        idx = self.audio_combo.findData(self.settings.value("audio", "auto", str))
        if idx >= 0:
            self.audio_combo.setCurrentIndex(idx)
        idx = self.container_combo.findData(self.settings.value("container", "mp4", str))
        if idx >= 0:
            self.container_combo.setCurrentIndex(idx)
        self.chk_auto_name.setChecked(self.settings.value("auto_name", True, bool))
        self.img_quality_spin.setValue(int(self.settings.value("img_quality", 95)))
        self.log_group.setVisible(self.settings.value("show_log", False, bool))
        self.act_log.setChecked(self.log_group.isVisible())

    def _save_settings(self) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("sample_count", self.sample_spin.value())
        self.settings.setValue("sensitivity", self.sens_slider.value())
        self.settings.setValue("scope", self.scope_combo.currentData())
        self.settings.setValue("encoder", self.encoder_combo.currentData() or "libx264")
        self.settings.setValue("crf", self.crf_slider.value())
        self.settings.setValue("preset", self.preset_combo.currentData() or "medium")
        self.settings.setValue("audio", self.audio_combo.currentData() or "auto")
        self.settings.setValue("container", self.container_combo.currentData() or "mp4")
        self.settings.setValue("auto_name", self.chk_auto_name.isChecked())
        self.settings.setValue("img_quality", self.img_quality_spin.value())
        self.settings.setValue("show_log", self.log_group.isVisible())

    # ==================================================================
    # 文件加载
    # ==================================================================
    def _open_video(self) -> None:
        start_dir = self.settings.value("last_dir", "", str) or ""
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频或图片", start_dir,
            "支持的媒体 (*.mp4 *.mkv *.mov *.avi *.flv *.wmv *.webm *.m4v *.ts *.mpg *.mpeg "
            "*.jpg *.jpeg *.png *.bmp *.webp *.tif *.tiff);;"
            "视频文件 (*.mp4 *.mkv *.mov *.avi *.flv *.wmv *.webm *.m4v *.ts *.mpg *.mpeg);;"
            "图片文件 (*.jpg *.jpeg *.png *.bmp *.webp *.tif *.tiff);;所有文件 (*)",
        )
        if path:
            self._load_video(path)

    def _load_video(self, path: str) -> None:
        if self._proc_worker is not None:
            QMessageBox.information(self, "提示", "正在处理媒体文件，请等待完成或先取消。")
            return
        if self._analysis_busy:
            QMessageBox.information(self, "提示", "正在分析当前文件，请等待分析完成。")
            return
        if is_image_path(path):
            self._load_image(path)
            return
        if not self._ensure_tools():
            return
        assert self.tools is not None
        try:
            info = probe(path, self.tools)
        except FFmpegError as exc:
            QMessageBox.critical(self, "无法打开视频", str(exc))
            return

        self.info = info
        self._image_bgr = None
        self.settings.setValue("last_dir", os.path.dirname(path))
        self.regions.clear()
        self.candidates.clear()
        self.selected = -1
        self.analysis_result = None
        self._heat_image = None
        self.preview.clear()
        self.preview.set_source_size(info.display_width, info.display_height)
        self.preview.set_regions(self.regions)
        self.preview.set_candidates(self.candidates)
        self.cand_list.clear()
        self.chk_heat.setChecked(False)
        self.chk_heat.setEnabled(False)
        self.chk_processed.setChecked(False)

        self.current_time = min(1.0, info.duration * 0.1) if info.duration > 0 else 0.0
        if info.duration > 0:
            self.time_slider.blockSignals(True)
            self.time_slider.setValue(int(self.current_time / info.duration * 1000))
            self.time_slider.blockSignals(False)
        self._update_time_label()
        self._update_info()
        self.analysis_hint.setText("通过多帧对比找出固定不变的水印区域。")
        self._refresh_region_list()
        self._on_list_selection(-1)
        self._update_output_path()
        self._update_actions()
        self.setWindowTitle(f"{os.path.basename(path)} - 视频去水印工具")
        self._log(f"已加载视频：{path}")
        self._log(
            f"分辨率 {info.display_width}×{info.display_height}，时长 {info.duration_text}，"
            f"编码 {info.video_codec or '未知'}"
        )
        self.status_label.setText("视频已加载，可自动分析或直接框选水印区域")
        self.preview.reset_view()
        self._request_frame()

    def _load_image(self, path: str) -> None:
        try:
            image = load_image_bgr(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "无法打开图片", str(exc))
            return
        self._frame_token += 1
        h, w = image.shape[:2]
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        try:
            size_bytes = os.path.getsize(path)
        except OSError:
            size_bytes = 0
        self.info = MediaInfo(
            path=path, width=w, height=h, display_width=w, display_height=h,
            duration=0.0, fps=0.0, video_codec=ext.upper(), pix_fmt="",
            audio_codec=None, has_audio=False, size_bytes=size_bytes, bit_rate=0,
            rotation=0, format_name=ext, container_ext=ext, is_image=True,
        )
        self._image_bgr = image
        self.settings.setValue("last_dir", os.path.dirname(path))
        self.regions.clear()
        self.candidates.clear()
        self.selected = -1
        self.analysis_result = None
        self._heat_image = None
        self.preview.clear()
        self.preview.set_source_size(w, h)
        self.preview.set_regions(self.regions)
        self.preview.set_candidates(self.candidates)
        self.cand_list.clear()
        self.chk_heat.setChecked(False)
        self.chk_heat.setEnabled(False)
        self.chk_processed.setChecked(False)

        self.current_time = 0.0
        self.time_slider.blockSignals(True)
        self.time_slider.setValue(0)
        self.time_slider.blockSignals(False)
        self._update_media_mode_ui()
        self._update_time_label()
        self._update_info()
        self.analysis_hint.setText("分析图片中的文字与图标边缘，找出疑似水印区域。")
        self._refresh_region_list()
        self._on_list_selection(-1)
        self._update_output_path()
        self._update_actions()
        self.setWindowTitle(f"{os.path.basename(path)} - 视频图片去水印工具")
        self._log(f"已加载图片：{path}")
        self._log(f"尺寸 {w}×{h}，格式 {ext.upper()}")
        self.status_label.setText("图片已加载，可自动分析或直接框选水印区域")
        self.preview.reset_view()
        self._request_frame()

    def _update_media_mode_ui(self) -> None:
        image = self.info is not None and self.info.is_image
        self.time_slider.setVisible(not image)
        self.out_form.setRowVisible(self.encoder_combo, not image)
        self.out_form.setRowVisible(self.crf_row, not image)
        self.out_form.setRowVisible(self.preset_combo, not image)
        self.out_form.setRowVisible(self.audio_combo, not image)
        self.out_form.setRowVisible(self.container_combo, not image)
        self.out_form.setRowVisible(self.img_quality_spin, image)
        self.form.setRowVisible(self.chk_time, not image)
        self.form.setRowVisible(self.time_row, not image)

    def _update_info(self) -> None:
        info = self.info
        if info is None:
            self.info_label.setText("尚未加载视频或图片")
            return
        name = os.path.basename(info.path)
        if info.is_image:
            self.info_label.setText(
                f"<b>{name}</b><br>"
                f"类型：图片<br>"
                f"尺寸：{info.display_width} × {info.display_height}<br>"
                f"格式：{info.video_codec or '未知'}<br>"
                f"文件大小：{info.size_text}"
            )
            return
        audio = info.audio_codec if info.has_audio else "无"
        rotation = f"（旋转 {info.rotation}°）" if info.rotation else ""
        self.info_label.setText(
            f"<b>{name}</b><br>"
            f"分辨率：{info.display_width} × {info.display_height}{rotation}<br>"
            f"时长：{info.duration_text}<br>"
            f"帧率：{info.fps_text}<br>"
            f"视频编码：{info.video_codec or '未知'}<br>"
            f"音频编码：{audio}<br>"
            f"文件大小：{info.size_text}"
        )

    def _set_thumbnail(self, image) -> None:
        if image is None or image.isNull():
            return
        pix = QPixmap.fromImage(image)
        target = QSize(max(1, self.thumb_label.width() - 8), 110)
        self.thumb_label.setPixmap(
            pix.scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )
        self.thumb_label.setStyleSheet("background:#12141a; border-radius:6px;")

    # ==================================================================
    # 预览帧
    # ==================================================================
    def _on_time_slider(self, value: int) -> None:
        if self.info and self.info.duration > 0:
            self.current_time = value / 1000.0 * self.info.duration
        self._update_time_label()
        self._frame_timer.start()

    def _update_time_label(self) -> None:
        if self.info is not None and self.info.is_image:
            self.time_label.setText("静态图片")
            return
        duration = self.info.duration if self.info else 0.0
        self.time_label.setText(
            f"{format_seconds(self.current_time)} / {format_seconds(duration)}"
        )

    def _request_frame(self) -> None:
        if not self.info:
            return
        if self.info.is_image:
            self._refresh_image_preview()
            return
        if not self.frame_grabber:
            return
        if self.info.duration > 0:
            self.current_time = self.time_slider.value() / 1000.0 * self.info.duration
        token = self._frame_token
        self._frame_token += 1

        processed = self.chk_processed.isChecked()
        vf = None
        fc = None
        label = None
        if processed:
            fc, label = build_preview_filter(
                self.regions, self.info.display_width, self.info.display_height, 1600
            )
            if not fc:
                processed = False
        if not processed:
            width = min(1600, self.info.display_width)
            vf = f"scale={width}:-2:flags=lanczos"

        self.frame_grabber.request(
            self.info.path, self.current_time, token, processed,
            vf=vf, filter_complex=fc, out_label=label,
        )

    def _refresh_image_preview(self) -> None:
        if self._image_bgr is None:
            return
        processed = self.chk_processed.isChecked() and bool(self.regions)
        try:
            arr = render_image_preview(self._image_bgr, self.regions, processed, 1600)
        except Exception as exc:  # noqa: BLE001
            self._log(f"图片预览失败：{exc}")
            return
        image = bgr_to_qimage(arr)
        if image is None:
            return
        self.preview.processed_preview = processed
        self.preview.set_image(image)
        if not processed:
            self._set_thumbnail(image)

    def _on_frame_ready(self, image, token: int, processed: bool) -> None:
        if self.info is not None and self.info.is_image:
            return
        if token != self._frame_token - 1:
            return
        self.preview.processed_preview = processed
        self.preview.set_image(image)
        if not processed:
            self._set_thumbnail(image)

    def _on_frame_failed(self, message: str, token: int) -> None:
        if token != self._frame_token - 1:
            return
        self._log(f"预览帧抓取失败：{message}")
        self.status_label.setText("预览帧抓取失败，可尝试拖动时间轴重试")

    def _on_cursor_moved(self, x: int, y: int) -> None:
        if self.info is not None:
            self.status_label.setText(
                f"坐标 ({x}, {y})　·　视频 {self.info.display_width}×{self.info.display_height}"
            )

    def _on_heat_toggled(self, checked: bool) -> None:
        self.preview.set_show_heat(checked)

    # ==================================================================
    # 区域管理
    # ==================================================================
    def _default_method(self) -> Method:
        if 0 <= self.selected < len(self.regions):
            return self.regions[self.selected].method
        return Method.DELOGO

    def _add_region(self, rect) -> None:
        if not self.info:
            QMessageBox.information(self, "提示", "请先打开一个视频或图片。")
            return
        if rect is None:
            w = max(40, int(self.info.display_width * 0.18))
            h = max(24, int(self.info.display_height * 0.08))
            x = int((self.info.display_width - w) / 2)
            y = int((self.info.display_height - h) / 2)
        else:
            x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        if w < 6 or h < 6:
            return
        region = Region(int(x), int(y), int(w), int(h), method=self._default_method())
        self.regions.append(region)
        self.selected = len(self.regions) - 1
        self.preview.set_regions(self.regions)
        self.preview.set_selected(self.selected)
        self._refresh_region_list()
        self._refresh_editor()
        self._update_actions()
        self.status_label.setText(f"已添加区域 {len(self.regions)}，可拖动调整或修改处理方式")
        self._request_frame()

    def _on_region_created(self, rect) -> None:
        self._add_region(rect)

    def _delete_region(self, index: int) -> None:
        if index < 0 or index >= len(self.regions):
            return
        self.regions.pop(index)
        if self.regions:
            self.selected = min(index, len(self.regions) - 1)
        else:
            self.selected = -1
        self.preview.set_regions(self.regions)
        self.preview.set_selected(self.selected)
        self._refresh_region_list()
        self._refresh_editor()
        self._update_actions()
        self._request_frame()

    def _clear_regions(self) -> None:
        if not self.regions:
            return
        self.regions.clear()
        self.selected = -1
        self.preview.set_regions(self.regions)
        self.preview.set_selected(-1)
        self._refresh_region_list()
        self._refresh_editor()
        self._update_actions()
        self._request_frame()

    def _refresh_region_list(self) -> None:
        self.region_list.blockSignals(True)
        self.region_list.clear()
        for index, region in enumerate(self.regions):
            item = QListWidgetItem(
                f"区域 {index + 1}　{region.method.label}　{region.w}×{region.h} @ ({region.x}, {region.y})"
            )
            item.setForeground(QColor(method_color(region.method)))
            self.region_list.addItem(item)
        self.region_list.blockSignals(False)
        if 0 <= self.selected < len(self.regions):
            self.region_list.setCurrentRow(self.selected)
        self.btn_del_region.setEnabled(bool(self.regions))
        self.btn_clear_regions.setEnabled(bool(self.regions))

    def _on_list_selection(self, row: int) -> None:
        self.selected = row if 0 <= row < len(self.regions) else -1
        self.preview.set_selected(self.selected)
        self._refresh_editor()

    def _on_preview_selection(self, index: int) -> None:
        self.selected = index
        self.region_list.blockSignals(True)
        self.region_list.setCurrentRow(index)
        self.region_list.blockSignals(False)
        self._refresh_editor()

    def _on_geometry_changed(self, index: int) -> None:
        if index != self.selected:
            return
        self._refresh_region_list()
        self._refresh_editor_values_only()

    def _refresh_editor(self) -> None:
        has = 0 <= self.selected < len(self.regions)
        self.editor_box.setEnabled(has)
        if not has:
            self.method_hint.setText("")
            return
        region = self.regions[self.selected]
        self._updating_editor = True
        try:
            idx = self.method_combo.findData(region.method.value)
            if idx >= 0:
                self.method_combo.setCurrentIndex(idx)
            self.spin_x.setValue(region.x)
            self.spin_y.setValue(region.y)
            self.spin_w.setValue(max(2, region.w))
            self.spin_h.setValue(max(2, region.h))
            self.spin_margin.setValue(region.margin)
            self.blur_spin.setValue(region.blur_sigma)
            self.block_spin.setValue(region.mosaic_block)
            has_time = region.time_start is not None or region.time_end is not None
            self.chk_time.setChecked(has_time)
            duration = self.info.duration if self.info and self.info.duration > 0 else 36000.0
            self.time_start_spin.setMaximum(duration)
            self.time_end_spin.setMaximum(duration)
            self.time_start_spin.setValue(region.time_start or 0.0)
            self.time_end_spin.setValue(region.time_end if region.time_end is not None else duration)
            self.time_start_spin.setEnabled(has_time)
            self.time_end_spin.setEnabled(has_time)
            self.method_hint.setText(region.method.hint)
        finally:
            self._updating_editor = False
        self._update_method_rows()

    def _refresh_editor_values_only(self) -> None:
        if not (0 <= self.selected < len(self.regions)):
            return
        region = self.regions[self.selected]
        self._updating_editor = True
        try:
            self.spin_x.setValue(region.x)
            self.spin_y.setValue(region.y)
            self.spin_w.setValue(max(2, region.w))
            self.spin_h.setValue(max(2, region.h))
        finally:
            self._updating_editor = False

    def _update_method_rows(self) -> None:
        method = Method(self.method_combo.currentData() or "delogo")
        self.form.setRowVisible(self.blur_spin, method == Method.BLUR)
        self.form.setRowVisible(self.block_spin, method == Method.MOSAIC)

    def _on_editor_changed(self, *_args) -> None:
        if self._updating_editor:
            return
        if not (0 <= self.selected < len(self.regions)):
            return
        region = self.regions[self.selected]
        region.method = Method(self.method_combo.currentData())
        region.x = self.spin_x.value()
        region.y = self.spin_y.value()
        region.w = max(2, self.spin_w.value())
        region.h = max(2, self.spin_h.value())
        region.margin = self.spin_margin.value()
        region.blur_sigma = float(self.blur_spin.value())
        region.mosaic_block = self.block_spin.value()
        if self.chk_time.isChecked():
            region.time_start = float(self.time_start_spin.value())
            region.time_end = float(self.time_end_spin.value())
        else:
            region.time_start = None
            region.time_end = None
        self.time_start_spin.setEnabled(self.chk_time.isChecked())
        self.time_end_spin.setEnabled(self.chk_time.isChecked())
        self._update_method_rows()
        self.method_hint.setText(region.method.hint)
        self.preview.update()
        self._refresh_region_list()
        self._update_actions()
        self._frame_timer.start()

    # ==================================================================
    # 自动分析
    # ==================================================================
    def _start_analysis(self, then_process: bool = False) -> None:
        if not self.info:
            QMessageBox.information(self, "提示", "请先打开一个视频或图片。")
            return
        if self._analysis_busy or self._proc_worker is not None:
            return
        if not self.info.is_image and not self._ensure_tools():
            return
        self._one_click_pending = bool(then_process)
        self._analysis_busy = True
        self.analysis_result = None
        self.analyze_progress.setVisible(True)
        self.analysis_hint.setText("正在分析，请稍候…")
        self.status_label.setText("正在分析水印位置…")
        self._log("开始自动分析水印位置…")
        self._update_actions()

        worker = AnalysisWorker(
            self.info.path, self.tools,
            sample_count=self.sample_spin.value(),
            sensitivity=self.sens_slider.value() / 100.0,
            scope=self.scope_combo.currentData() or "full",
            is_image=self.info.is_image,
            parent=self,
        )
        worker.done.connect(self._on_analysis_done)
        worker.failed.connect(self._on_analysis_failed)
        worker.finished.connect(worker.deleteLater)
        self._analysis_thread = worker
        worker.start()

    def _on_analysis_done(self, result: AnalysisResult) -> None:
        self._analysis_busy = False
        self._analysis_thread = None
        self.analyze_progress.setVisible(False)
        self.analysis_result = result
        self.candidates = list(result.candidates)
        self._heat_image = bgr_to_qimage(result.heatmap_bgr)
        self.preview.set_candidates(self.candidates)
        self.preview.set_heatmap(self._heat_image)
        self.chk_heat.setEnabled(self._heat_image is not None)
        self._populate_candidates()
        self._update_actions()
        self.analysis_hint.setText(result.note)
        self.status_label.setText(result.note)
        self._log(result.note)
        if result.preview_bgr is not None:
            self._set_thumbnail(bgr_to_qimage(result.preview_bgr))

        if self._one_click_pending:
            self._one_click_pending = False
            best = self.candidates[0] if self.candidates else None
            if best is not None and best.confidence >= 0.2:
                self._apply_candidate(0)
                self._start_processing()
            else:
                QMessageBox.information(
                    self, "需要手动框选",
                    "没有检测到足够明显的水印。\n请直接在画面中拖动鼠标框选水印区域后点击“开始处理”。",
                )

    def _on_analysis_failed(self, message: str) -> None:
        self._analysis_busy = False
        self._analysis_thread = None
        self._one_click_pending = False
        self.analyze_progress.setVisible(False)
        self.analysis_hint.setText("分析失败，可尝试手动框选。")
        self.status_label.setText("分析失败")
        self._update_actions()
        self._log(f"分析失败：{message}")
        QMessageBox.warning(self, "分析失败", message)

    def _populate_candidates(self) -> None:
        self.cand_list.clear()
        for index, cand in enumerate(self.candidates):
            if cand.confidence > 0:
                text = f"{index + 1}. {cand.label}　{cand.w}×{cand.h}　置信度 {int(cand.confidence * 100)}%"
            else:
                text = f"{index + 1}. {cand.label}　{cand.w}×{cand.h}　参考框"
            item = QListWidgetItem(text)
            image = bgr_to_qimage(cand.thumb)
            if image is not None:
                item.setIcon(QIcon(QPixmap.fromImage(image)))
            self.cand_list.addItem(item)
        if self.candidates:
            self.cand_list.setCurrentRow(0)
        self.btn_apply_cand.setEnabled(bool(self.candidates))

    def _apply_candidate(self, index: int | None = None) -> None:
        if not self.candidates or not self.info:
            return
        if index is None:
            index = self.cand_list.currentRow()
        if index < 0 or index >= len(self.candidates):
            return
        cand = self.candidates[index]
        region = Region(
            int(cand.x), int(cand.y), max(2, int(cand.w)), max(2, int(cand.h)),
            method=Method.DELOGO,
        )
        self.regions.append(region)
        self.selected = len(self.regions) - 1
        self.preview.set_regions(self.regions)
        self.preview.set_selected(self.selected)
        self._refresh_region_list()
        self._refresh_editor()
        self.chk_processed.setChecked(True)
        self._request_frame()
        self._update_actions()
        self._log(f"已应用候选区域 {index + 1}：({cand.x}, {cand.y}) {cand.w}×{cand.h}")
        self.status_label.setText("已应用候选区域，可在右侧微调后开始处理")

    # ==================================================================
    # 输出设置
    # ==================================================================
    def _current_container(self) -> str:
        return self.container_combo.currentData() or "mp4"

    def _on_container_changed(self) -> None:
        if self.chk_auto_name.isChecked():
            self._update_output_path()

    def _on_auto_name_toggled(self, checked: bool) -> None:
        self.output_edit.setReadOnly(checked)
        if checked:
            self._update_output_path()

    def _update_output_path(self) -> None:
        if not self.info:
            return
        if not self.chk_auto_name.isChecked():
            return
        if self.info.is_image:
            base, _ = os.path.splitext(self.info.path)
            self.output_edit.setText(f"{base}_无水印.png")
        else:
            self.output_edit.setText(
                default_output_path(self.info.path, self._current_container())
            )

    def _browse_output(self) -> None:
        default = self.output_edit.text().strip()
        if self.info is not None and self.info.is_image:
            filters = "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp);;所有文件 (*)"
        else:
            filters = "视频文件 (*.mp4 *.mkv *.mov);;所有文件 (*)"
        path, _ = QFileDialog.getSaveFileName(self, "选择输出文件", default, filters)
        if path:
            self.chk_auto_name.setChecked(False)
            self.output_edit.setText(path)

    def _encode_settings(self) -> EncodeSettings:
        return EncodeSettings(
            encoder=self.encoder_combo.currentData() or "libx264",
            crf=self.crf_slider.value(),
            preset=self.preset_combo.currentData() or "medium",
            audio=self.audio_combo.currentData() or "auto",
            container=self._current_container(),
        )

    # ==================================================================
    # 处理流程
    # ==================================================================
    def _one_click(self) -> None:
        if not self.info:
            QMessageBox.information(self, "提示", "请先打开一个视频或图片。")
            return
        if self._proc_worker is not None or self._analysis_busy:
            return
        if self.regions:
            self._start_processing()
        else:
            self._start_analysis(then_process=True)

    def _start_processing(self) -> None:
        if not self.info:
            QMessageBox.information(self, "提示", "请先打开一个视频或图片。")
            return
        if self._proc_worker is not None:
            return
        if not self.regions:
            QMessageBox.information(
                self, "还没有处理区域",
                "请先框选水印区域，或点击“自动分析”让程序给出候选区域。",
            )
            return

        output = self.output_edit.text().strip()
        if not output:
            QMessageBox.warning(self, "输出路径为空", "请设置输出文件路径。")
            return
        ext = os.path.splitext(output)[1].lower()
        if self.info.is_image:
            if ext not in IMAGE_EXTS:
                output += ".png"
        elif not ext:
            output += "." + self._current_container()
        if os.path.normcase(os.path.abspath(output)) == os.path.normcase(os.path.abspath(self.info.path)):
            QMessageBox.warning(self, "输出路径无效", "输出文件不能与源文件相同，请更换文件名。")
            return
        out_dir = os.path.dirname(os.path.abspath(output))
        if not os.path.isdir(out_dir):
            reply = QMessageBox.question(
                self, "目录不存在", f"输出目录不存在：\n{out_dir}\n\n是否创建？"
            )
            if reply != QMessageBox.Yes:
                return
            try:
                os.makedirs(out_dir, exist_ok=True)
            except OSError as exc:
                QMessageBox.critical(self, "创建目录失败", str(exc))
                return

        if self.info.is_image:
            self._start_image_processing(output)
            return

        if not self._ensure_tools():
            return
        assert self.tools is not None

        self._proc_workdir = tempfile.mkdtemp(prefix="wm_proc_")
        mask_path = None
        if any(r.method == Method.REMOVELOGO for r in self.regions):
            full_mask = os.path.join(self._proc_workdir, MASK_FILENAME)
            write_removelogo_mask(
                self.regions, self.info.display_width, self.info.display_height, full_mask
            )
            mask_path = MASK_FILENAME

        cmd = build_output_command(
            self.tools, self.info.path, os.path.abspath(output), self.info,
            self.regions, self._encode_settings(), mask_path=mask_path,
        )
        self._log("开始处理：" + " ".join(f'"{c}"' if " " in c else c for c in cmd))

        worker = ProcessWorker(
            cmd, self._proc_workdir, self.info.duration,
            os.path.abspath(output), parent=self,
        )
        worker.progress.connect(self._on_process_progress)
        worker.log.connect(self._log)
        worker.finished_ok.connect(self._on_process_finished)
        worker.failed.connect(self._on_process_failed)
        worker.finished.connect(worker.deleteLater)
        self._proc_worker = worker

        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.status_label.setText("正在处理视频…")
        self.btn_cancel.setVisible(True)
        self.btn_cancel.setEnabled(True)
        self.log_group.setVisible(True)
        self.act_log.setChecked(True)
        self._update_actions()
        worker.start()

    def _start_image_processing(self, output: str) -> None:
        worker = ImageProcessWorker(
            self.info.path, output, [r.copy() for r in self.regions],
            self.img_quality_spin.value(), parent=self,
        )
        worker.finished_ok.connect(self._on_process_finished)
        worker.failed.connect(self._on_process_failed)
        worker.finished.connect(worker.deleteLater)
        self._proc_worker = worker
        self.progress.setRange(0, 0)
        self.progress.setFormat("处理中")
        self.status_label.setText("正在处理图片…")
        self.btn_cancel.setVisible(False)
        self.log_group.setVisible(True)
        self.act_log.setChecked(True)
        self._log("开始处理图片…")
        self._update_actions()
        worker.start()

    def _on_process_progress(self, percent: float, extra: str) -> None:
        if percent < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 1000)
            self.progress.setValue(int(percent * 10))
        self.status_label.setText(f"正在处理… {extra}" if extra else "正在处理视频…")

    def _on_process_finished(self, output: str) -> None:
        self._cleanup_process()
        self._last_output = output
        self.progress.setRange(0, 1000)
        self.progress.setValue(1000)
        self.status_label.setText("处理完成")
        self._log(f"处理完成：{output}")
        self.act_open_outdir.setEnabled(True)
        self._show_done_dialog(output)

    def _on_process_failed(self, message: str, details: str) -> None:
        self._cleanup_process()
        self.status_label.setText(message)
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self._log(f"{message}")
        if details:
            self._log(details[-4000:])
        if message == "已取消处理":
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("处理失败")
        box.setText(message)
        box.setDetailedText(details or "没有更多信息。")
        box.exec()

    def _cleanup_process(self) -> None:
        self._proc_worker = None
        if self._proc_workdir:
            import shutil
            shutil.rmtree(self._proc_workdir, ignore_errors=True)
            self._proc_workdir = None
        self.btn_cancel.setVisible(False)
        self.progress.setFormat("%p%")
        self._update_actions()

    def _cancel_processing(self) -> None:
        if self._proc_worker is None:
            return
        if not isinstance(self._proc_worker, ProcessWorker):
            self.status_label.setText("图片处理速度很快，请稍候…")
            return
        self.btn_cancel.setEnabled(False)
        self.status_label.setText("正在取消…")
        self._proc_worker.cancel()

    def _show_done_dialog(self, output: str) -> None:
        is_image = self.info is not None and self.info.is_image
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("处理完成")
        box.setText("图片去水印完成！" if is_image else "视频去水印完成！")
        box.setInformativeText(output)
        open_btn = box.addButton("打开图片" if is_image else "打开视频", QMessageBox.AcceptRole)
        folder_btn = box.addButton("打开所在文件夹", QMessageBox.ActionRole)
        box.addButton("关闭", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(output))
        elif clicked is folder_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(output)))

    def _open_output_dir(self) -> None:
        target = self._last_output
        if target and os.path.exists(target):
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(target)))
            return
        if self.output_edit.text().strip():
            directory = os.path.dirname(os.path.abspath(self.output_edit.text().strip()))
            if os.path.isdir(directory):
                QDesktopServices.openUrl(QUrl.fromLocalFile(directory))
                return
        QMessageBox.information(self, "提示", "还没有可打开的输出目录。")

    # ==================================================================
    # 其他
    # ==================================================================
    def _ensure_tools(self) -> bool:
        if self.tools is not None and self.frame_grabber is not None:
            return True
        if self._resolve_tools(initial=False):
            return True
        self._prompt_ffmpeg()
        return self.tools is not None

    def _update_actions(self) -> None:
        has_media = self.info is not None
        is_image = self.info is not None and self.info.is_image
        busy = self._analysis_busy or self._proc_worker is not None
        self._update_media_mode_ui()
        self.act_open.setEnabled(not busy)
        self.act_analyze.setEnabled(has_media and not busy)
        self.act_start.setEnabled(has_media and bool(self.regions) and not busy)
        self.act_cancel.setEnabled(isinstance(self._proc_worker, ProcessWorker))
        self.btn_analyze.setEnabled(has_media and not busy)
        self.btn_apply_cand.setEnabled(bool(self.candidates) and not busy)
        self.btn_add_region.setEnabled(has_media and not busy)
        self.btn_one_click.setEnabled(has_media and not busy)
        self.btn_start.setEnabled(has_media and bool(self.regions) and not busy)
        self.btn_del_region.setEnabled(bool(self.regions) and not busy)
        self.btn_clear_regions.setEnabled(bool(self.regions) and not busy)
        self.chk_processed.setEnabled(has_media and not busy)
        self.time_slider.setEnabled(has_media and not is_image and not busy)
        self.chk_heat.setEnabled(self._heat_image is not None and not busy)
        for widget in (self.encoder_combo, self.crf_slider, self.preset_combo,
                       self.audio_combo, self.container_combo, self.img_quality_spin):
            widget.setEnabled(not busy)
        self.btn_cancel.setVisible(isinstance(self._proc_worker, ProcessWorker))
        self.output_edit.setReadOnly(busy or self.chk_auto_name.isChecked())
        self.btn_browse_out.setEnabled(not busy)

    def _toggle_log(self, checked: bool) -> None:
        self.log_group.setVisible(checked)
        if checked:
            self.v_splitter.setSizes([max(200, self.height() - 200), 160])

    def _log(self, message: str) -> None:
        if not message:
            return
        stamp = time.strftime("%H:%M:%S")
        for line in str(message).splitlines():
            if line.strip():
                self.log_view.appendPlainText(f"[{stamp}] {line}")

    def _show_help(self) -> None:
        QMessageBox.information(
            self, "使用说明",
            "1. 点击“打开视频”载入视频或图片（也可以直接拖入窗口）。\n"
            "2. 点击“自动分析”，程序会寻找固定水印；\n"
            "   也可以直接在画面上拖拽框选水印。\n"
            "3. 在右侧选择处理方式（智能擦除/模糊/马赛克/遮罩修复），\n"
            "   并按需调整扩展边距等参数。\n"
            "4. 勾选“预览处理效果”，检查处理效果。\n"
            "5. 点击“开始处理”，或使用“一键去水印”自动完成。\n\n"
            "快捷键：Ctrl+O 打开　Ctrl+R 分析　F5 处理　Esc 取消\n"
            "画面操作：滚轮缩放，中键平移，拖角点调整，Delete 删除。"
        )

    def _show_about(self) -> None:
        QMessageBox.about(
            self, "关于",
            "<h3>视频图片去水印工具</h3>"
            "<p>基于 PySide6 + FFmpeg / OpenCV 的本地视频、图片水印处理工具。</p>"
            "<p>支持自动分析水印位置、智能擦除（delogo）、模糊、马赛克与遮罩修复。</p>"
        )

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self._load_video(url.toLocalFile())
                break

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._proc_worker is not None:
            reply = QMessageBox.question(
                self, "正在处理", "媒体仍在处理中，确定要取消并退出吗？"
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return
            if isinstance(self._proc_worker, ProcessWorker):
                self._proc_worker.cancel()
            self._proc_worker.wait(5000)
        if self._analysis_thread is not None and self._analysis_thread.isRunning():
            reply = QMessageBox.question(self, "正在分析", "分析仍在进行，确定退出吗？")
            if reply != QMessageBox.Yes:
                event.ignore()
                return
            self._analysis_thread.terminate()
            self._analysis_thread.wait(2000)
        self._save_settings()
        if self.frame_grabber is not None:
            self.frame_grabber.shutdown()
        event.accept()
