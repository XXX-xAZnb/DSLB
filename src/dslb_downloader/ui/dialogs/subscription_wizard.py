"""新建 / 编辑订阅向导（4 步：来源 → 规则 → 首次范围 → 预览保存）。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...core.models import CheckReport, Subscription
from ...core.rules import RuleError, RuleSet
from ..format import (
    MEDIA_LABELS,
    SEARCH_SOURCE_ORDER,
    SOURCE_HINTS,
    SOURCE_LABELS,
    SOURCE_PLACEHOLDERS,
    SUBSCRIPTION_SOURCE_ORDER,
    first_run_label,
    fmt_size,
    format_reasons,
    format_report_line,
    join_csv,
    rules_summary,
    split_csv,
)
from ..runtime import Runtime
from ..widgets import NoticeBar, divider, make_label
from ..workers import run_async

MB = 1024 * 1024
STEP_TITLES = ("01  来源", "02  规则", "03  首次范围", "04  预览")


def _fmt_num(value: Any) -> str:
    if value is None:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{number:g}"


def fields_from_subscription(sub: Subscription) -> dict[str, Any]:
    return {
        "name": sub.name,
        "media_type": sub.media_type,
        "source_type": sub.source_type,
        "source_url": sub.source_url,
        "interval_min": sub.interval_min,
        "enabled": sub.enabled,
        "rules": dict(sub.rules or {}),
        "tags": list(sub.tags or []),
        "title_template": sub.title_template,
        "extra": dict(sub.extra or {}),
    }


class SubscriptionWizard(QDialog):
    def __init__(
        self,
        runtime: Runtime,
        parent=None,
        *,
        subscription: Subscription | None = None,
        prefill: dict[str, Any] | None = None,
    ):
        super().__init__(parent)
        self.runtime = runtime
        self.subscription = subscription
        self.prefill = dict(prefill or {})
        self.saved_subscription: Subscription | None = None
        self._step = 0
        self._preview_generation = 0
        self.setWindowTitle("编辑订阅" if subscription else "新建订阅")
        self.setModal(True)
        self.resize(860, 690)
        self.setMinimumSize(760, 620)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        root.addWidget(make_label("新建订阅", "Eyebrow"))
        self.title_label = make_label("编辑订阅" if subscription else "新建订阅", "PageTitle")
        root.addWidget(self.title_label)

        self.step_buttons: list[QPushButton] = []
        # 步骤芯片用显式互斥组；不能用 QPushButton.autoExclusive —— Qt 会把同窗口的
        # QRadioButton（首次范围）一并取消选中。
        self.step_group = QButtonGroup(self)
        self.step_group.setExclusive(True)
        step_row = QHBoxLayout()
        step_row.setSpacing(4)
        for index, text in enumerate(STEP_TITLES):
            button = QPushButton(text)
            button.setObjectName("StepChip")
            button.setCheckable(True)
            button.setAutoExclusive(False)
            self.step_group.addButton(button, index)
            button.clicked.connect(lambda _checked=False, idx=index: self._request_step(idx))
            step_row.addWidget(button)
            self.step_buttons.append(button)
        step_row.addStretch(1)
        root.addLayout(step_row)
        root.addWidget(divider())

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_source_step())
        self.stack.addWidget(self._build_rules_step())
        self.stack.addWidget(self._build_first_run_step())
        self.stack.addWidget(self._build_preview_step())
        root.addWidget(self.stack, 1)

        self.error_bar = NoticeBar("", "danger")
        self.error_bar.setVisible(False)
        root.addWidget(self.error_bar)

        footer = QHBoxLayout()
        cancel = QPushButton("取消")
        cancel.setObjectName("Ghost")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        footer.addStretch(1)
        self.back_button = QPushButton("上一步")
        self.back_button.setObjectName("Secondary")
        self.back_button.clicked.connect(self._go_back)
        footer.addWidget(self.back_button)
        self.next_button = QPushButton("下一步")
        self.next_button.setObjectName("Primary")
        self.next_button.clicked.connect(self._on_primary)
        footer.addWidget(self.next_button)
        root.addLayout(footer)

        self._load_initial_values()
        self._set_step(0)

    # ------------------------------------------------------------------ 构建各步骤

    def _field(self, label: str, widget: QWidget, hint: str = "") -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(make_label(label, "FieldLabel"))
        layout.addWidget(widget)
        if hint:
            hint_label = make_label(hint, "Hint", wrap=True)
            layout.addWidget(hint_label)
        return box

    def _build_source_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 8, 2, 4)
        layout.setSpacing(10)
        layout.addWidget(make_label("订阅来源", "SectionTitle"))
        layout.addWidget(
            make_label("填一个能持续抓取新内容的来源；关键词型来源直接填作品名即可。", "Hint", wrap=True)
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：葬送的芙莉莲")
        self.media_combo = QComboBox()
        for key, label in MEDIA_LABELS.items():
            self.media_combo.addItem(label, key)
        self.source_combo = QComboBox()
        for key in SUBSCRIPTION_SOURCE_ORDER:
            self.source_combo.addItem(f"{SOURCE_LABELS[key]}  ·  {key}", key)
        self.source_combo.currentIndexChanged.connect(self._on_source_changed)
        self.backend_combo = QComboBox()
        self.backend_combo.addItem("内置引擎（自动识别）", "")
        self.url_edit = QLineEdit()
        self.url_edit.textChanged.connect(lambda _text: self.error_bar.setVisible(False))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 10080)
        self.interval_spin.setValue(60)
        self.interval_spin.setSuffix(" 分钟")
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("可选，逗号分隔，例如：番剧，追更")
        grid.addWidget(self._field("订阅名称", self.name_edit), 0, 0)
        grid.addWidget(self._field("媒体类型", self.media_combo), 0, 1)
        grid.addWidget(self._field("来源", self.source_combo), 0, 2)
        grid.addWidget(self._field("来源地址 / 关键词", self.url_edit, ""), 1, 0, 1, 2)
        grid.addWidget(self._field("抓取间隔", self.interval_spin), 1, 2)
        grid.addWidget(self._field("标签（可选）", self.tags_edit), 2, 0, 1, 2)
        grid.addWidget(self._field("下载方式", self.backend_combo), 2, 2)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(2, 2)
        layout.addLayout(grid)
        self.source_hint_label = make_label("", "Hint", wrap=True)
        layout.addWidget(self.source_hint_label)
        layout.addStretch(1)
        return page

    def _build_rules_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 8, 2, 4)
        layout.setSpacing(8)
        layout.addWidget(make_label("筛选规则", "SectionTitle"))
        layout.addWidget(
            make_label("关键词与正则任一命中即可；多个字段同时设置时需全部满足。留空表示不限。", "Hint", wrap=True)
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)

        def line_edit(placeholder: str = "") -> QLineEdit:
            edit = QLineEdit()
            edit.setPlaceholderText(placeholder)
            return edit

        self.include_kw_edit = line_edit("例如：喵萌奶茶屋，简日双语")
        self.exclude_kw_edit = line_edit("例如：预告，PV")
        self.include_re_edit = line_edit("可选，例如：BDRip|WEBRip")
        self.exclude_re_edit = line_edit("可选")
        self.qualities_edit = line_edit("例如：1080p，2160p")
        self.formats_edit = line_edit("例如：mkv，mp4")
        self.min_ep_edit = line_edit("不限")
        self.max_ep_edit = line_edit("不限")
        self.min_size_edit = line_edit("不限")
        self.max_size_edit = line_edit("不限")
        self.max_items_spin = QSpinBox()
        self.max_items_spin.setRange(1, 100)
        self.max_items_spin.setValue(10)
        self.max_items_spin.setSuffix(" 条 / 轮")
        self.template_edit = line_edit("{title}")
        self.template_edit.setPlaceholderText("留空则使用原始标题")
        grid.addWidget(self._field("包含关键词（任一）", self.include_kw_edit), 0, 0)
        grid.addWidget(self._field("排除关键词（任一）", self.exclude_kw_edit), 0, 1)
        grid.addWidget(self._field("包含正则（任一）", self.include_re_edit), 1, 0)
        grid.addWidget(self._field("排除正则（任一）", self.exclude_re_edit), 1, 1)
        grid.addWidget(self._field("清晰度包含", self.qualities_edit), 2, 0)
        grid.addWidget(self._field("格式包含", self.formats_edit), 2, 1)
        grid.addWidget(self._field("最小集数", self.min_ep_edit), 3, 0)
        grid.addWidget(self._field("最大集数", self.max_ep_edit), 3, 1)
        grid.addWidget(self._field("最小体积（MB）", self.min_size_edit), 4, 0)
        grid.addWidget(self._field("最大体积（MB）", self.max_size_edit), 4, 1)
        grid.addWidget(self._field("每轮最多新任务", self.max_items_spin), 5, 0)
        grid.addWidget(
            self._field("标题模板", self.template_edit, "占位符：{title} {quality} {season} {episode} {date} 等"),
            5,
            1,
        )
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        layout.addStretch(1)
        return page

    def _build_first_run_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 8, 2, 4)
        layout.setSpacing(10)
        layout.addWidget(make_label("首次范围", "SectionTitle"))
        layout.addWidget(
            make_label("只影响第一次检查；之后的检查都只处理新出现的候选。", "Hint", wrap=True)
        )
        self.baseline_radio = QRadioButton("只关注之后的新内容")
        self.latest_radio = QRadioButton("从最新 N 条开始")
        self.all_radio = QRadioButton("全部符合规则的候选")
        # 三个单选项分属各自的卡片 QFrame，同一父控件的自动互斥管不到，显式分组。
        self.first_run_group = QButtonGroup(self)
        self.first_run_group.setExclusive(True)
        for radio in (self.baseline_radio, self.latest_radio, self.all_radio):
            radio.setAutoExclusive(False)
            self.first_run_group.addButton(radio)
        self.first_run_limit_spin = QSpinBox()
        self.first_run_limit_spin.setRange(1, 100)
        self.first_run_limit_spin.setValue(3)
        self.first_run_limit_spin.setSuffix(" 条")
        self.first_run_limit_spin.setMaximumWidth(110)
        for radio in (self.baseline_radio, self.latest_radio, self.all_radio):
            radio.setStyleSheet("font-weight: 600;")
            radio.toggled.connect(self._on_first_run_changed)

        def option_card(radio: QRadioButton, desc: str, extra: QWidget | None = None) -> QFrame:
            card = QFrame()
            card.setObjectName("Card")
            box = QVBoxLayout(card)
            box.setContentsMargins(16, 12, 16, 12)
            box.setSpacing(4)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(radio)
            if extra is not None:
                row.addWidget(extra)
            row.addStretch(1)
            box.addLayout(row)
            desc_label = make_label(desc, "Hint", wrap=True)
            desc_label.setContentsMargins(24, 0, 0, 0)
            box.addWidget(desc_label)
            return card

        layout.addWidget(
            option_card(
                self.baseline_radio,
                "第一次检查只把已存在的候选记为「已见」，不下载；之后出现的新内容才会创建任务。",
            )
        )
        layout.addWidget(
            option_card(
                self.latest_radio,
                "第一次检查只下载最新的 N 条符合规则候选，其余记为已见；之后按增量处理。",
                self.first_run_limit_spin,
            )
        )
        layout.addWidget(
            option_card(
                self.all_radio,
                "第一次检查就下载全部符合规则的候选（仍受每轮最多新任务限制）。",
            )
        )
        self.first_run_note = make_label("", "Hint", wrap=True)
        layout.addWidget(self.first_run_note)
        layout.addStretch(1)
        return page

    def _build_preview_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 8, 2, 4)
        layout.setSpacing(8)
        layout.addWidget(make_label("预览与保存", "SectionTitle"))
        layout.addWidget(
            make_label("预览只读取当前候选并套用规则，不会保存订阅、不写入抓取记录、不创建任务。", "Hint", wrap=True)
        )
        self.preview_summary = make_label("", "CardMeta", wrap=True)
        layout.addWidget(self.preview_summary)
        self.preview_first_run_note = NoticeBar("", "info")
        layout.addWidget(self.preview_first_run_note)
        row = QHBoxLayout()
        self.preview_button = QPushButton("运行预览")
        self.preview_button.setObjectName("Secondary")
        self.preview_button.clicked.connect(self._run_preview)
        row.addWidget(self.preview_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.preview_status = NoticeBar("尚未运行预览，可直接保存。", "info")
        layout.addWidget(self.preview_status)
        self.preview_list = QListWidget()
        self.preview_list.setWordWrap(True)
        layout.addWidget(self.preview_list, 1)
        return page

    # ------------------------------------------------------------------ 初始化取值

    def _load_initial_values(self) -> None:
        if self.subscription is not None:
            initial = fields_from_subscription(self.subscription)
            self.first_run_mode = str(initial["extra"].get("first_run") or "all")
            self.first_run_limit = int(initial["extra"].get("first_run_limit") or 3)
            self._existing_checked = self.subscription.last_checked_at_ms is not None
        else:
            defaults = self.runtime.default_rules_for_form()
            rules = dict(defaults)
            rules.update(self.prefill.get("rules") or {})
            initial = {
                "name": self.prefill.get("name", ""),
                "media_type": self.prefill.get("media_type", "anime"),
                "source_type": self.prefill.get("source_type", "nyaa"),
                "source_url": self.prefill.get("source_url", ""),
                "interval_min": int(self.prefill.get("interval_min", 60) or 60),
                "rules": rules,
                "tags": list(self.prefill.get("tags") or []),
                "title_template": str(self.prefill.get("title_template", "") or ""),
                "extra": dict(self.prefill.get("extra") or {}),
            }
            self.first_run_mode = str(initial["extra"].get("first_run") or "baseline")
            self.first_run_limit = int(initial["extra"].get("first_run_limit") or 3)
            self._existing_checked = False

        self.name_edit.setText(str(initial.get("name") or ""))
        media = str(initial.get("media_type") or "anime")
        idx = self.media_combo.findData(media)
        self.media_combo.setCurrentIndex(idx if idx >= 0 else 0)
        source = str(initial.get("source_type") or "nyaa")
        idx = self.source_combo.findData(source)
        self.source_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.url_edit.setText(str(initial.get("source_url") or ""))
        self.interval_spin.setValue(max(1, min(10080, int(initial.get("interval_min") or 60))))
        self.tags_edit.setText(join_csv(initial.get("tags") or []))
        backend = str((initial.get("extra") or {}).get("backend") or "")
        if backend in ("aria2", "ytdlp"):
            backend = ""
        backend_idx = self.backend_combo.findData(backend)
        self.backend_combo.setCurrentIndex(backend_idx if backend_idx >= 0 else 0)

        rules = dict(initial.get("rules") or {})
        self.include_kw_edit.setText(join_csv(rules.get("include_keywords")))
        self.exclude_kw_edit.setText(join_csv(rules.get("exclude_keywords")))
        self.include_re_edit.setText(join_csv(rules.get("include_regex")))
        self.exclude_re_edit.setText(join_csv(rules.get("exclude_regex")))
        self.qualities_edit.setText(join_csv(rules.get("qualities_include")))
        self.formats_edit.setText(join_csv(rules.get("formats_include")))
        self.min_ep_edit.setText(_fmt_num(rules.get("min_episode")))
        self.max_ep_edit.setText(_fmt_num(rules.get("max_episode")))
        self.min_size_edit.setText(
            _fmt_num(round(rules["min_size_bytes"] / MB, 3)) if rules.get("min_size_bytes") is not None else ""
        )
        self.max_size_edit.setText(
            _fmt_num(round(rules["max_size_bytes"] / MB, 3)) if rules.get("max_size_bytes") is not None else ""
        )
        self.max_items_spin.setValue(int(rules.get("max_items_per_check") or 10))
        self.title_template_edit = self.template_edit
        self.template_edit.setText(str(initial.get("title_template") or ""))

        self.baseline_radio.setChecked(self.first_run_mode == "baseline")
        self.latest_radio.setChecked(self.first_run_mode == "latest")
        self.all_radio.setChecked(self.first_run_mode not in ("baseline", "latest"))
        self.first_run_limit_spin.setValue(max(1, min(100, self.first_run_limit)))
        self._on_source_changed()
        self._on_first_run_changed()
        if self._existing_checked:
            self.first_run_note.setText("当前订阅已有检查记录：首次范围只对第一次检查生效，修改它不会改变后续增量行为。")
        else:
            self.first_run_note.setText("")

    # ------------------------------------------------------------------ 交互

    def _on_source_changed(self, *_args: Any) -> None:
        source = str(self.source_combo.currentData() or "nyaa")
        self.url_edit.setPlaceholderText(SOURCE_PLACEHOLDERS.get(source, ""))
        self.source_hint_label.setText(SOURCE_HINTS.get(source, ""))

    def _on_first_run_changed(self, *_args: Any) -> None:
        self.first_run_limit_spin.setEnabled(self.latest_radio.isChecked())
        self.error_bar.setVisible(False)

    def _show_error(self, message: str) -> None:
        self.error_bar.set_state(message, "danger")
        self.error_bar.setVisible(True)

    def _set_step(self, index: int) -> None:
        index = max(0, min(len(STEP_TITLES) - 1, int(index)))
        self._step = index
        self.stack.setCurrentIndex(index)
        self.step_buttons[index].setChecked(True)
        self.back_button.setEnabled(index > 0)
        self.next_button.setText("保存订阅" if index == len(STEP_TITLES) - 1 else "下一步")
        if index == 2 and self._existing_checked:
            self.first_run_note.setText("当前订阅已有检查记录：首次范围只对第一次检查生效，修改它不会改变后续增量行为。")
        if index == 3:
            self._refresh_preview_summary()
        self.error_bar.setVisible(False)

    def _request_step(self, index: int) -> None:
        if index > self._step:
            for step in range(self._step, index):
                if not self._validate_step(step):
                    return
        self._set_step(index)

    def _go_back(self) -> None:
        if self._step > 0:
            self._set_step(self._step - 1)

    def _on_primary(self) -> None:
        if self._step < len(STEP_TITLES) - 1:
            if not self._validate_step(self._step):
                return
            self._set_step(self._step + 1)
            return
        self._save()

    # ------------------------------------------------------------------ 字段 → 数据

    def _first_run_value(self) -> str:
        if self.baseline_radio.isChecked():
            return "baseline"
        if self.latest_radio.isChecked():
            return "latest"
        return "all"

    def _build_rules(self) -> dict[str, Any]:
        rules: dict[str, Any] = {}
        include_kw = split_csv(self.include_kw_edit.text())
        exclude_kw = split_csv(self.exclude_kw_edit.text())
        include_re = split_csv(self.include_re_edit.text())
        exclude_re = split_csv(self.exclude_re_edit.text())
        qualities = split_csv(self.qualities_edit.text())
        formats = split_csv(self.formats_edit.text())
        if include_kw:
            rules["include_keywords"] = include_kw
        if exclude_kw:
            rules["exclude_keywords"] = exclude_kw
        if include_re:
            rules["include_regex"] = include_re
        if exclude_re:
            rules["exclude_regex"] = exclude_re
        if qualities:
            rules["qualities_include"] = qualities
        if formats:
            rules["formats_include"] = formats

        def parse_optional_number(edit: QLineEdit, label: str) -> float | None:
            text = edit.text().strip()
            if not text:
                return None
            try:
                return float(text)
            except ValueError as exc:
                raise ValueError(f"{label}必须是数字") from exc

        for edit, key, label in (
            (self.min_ep_edit, "min_episode", "最小集数"),
            (self.max_ep_edit, "max_episode", "最大集数"),
        ):
            value = parse_optional_number(edit, label)
            if value is not None:
                rules[key] = value
        for edit, key, label in (
            (self.min_size_edit, "min_size_bytes", "最小体积"),
            (self.max_size_edit, "max_size_bytes", "最大体积"),
        ):
            value = parse_optional_number(edit, label)
            if value is not None:
                if value < 0:
                    raise ValueError(f"{label}不能为负数")
                rules[key] = int(round(value * MB))
        rules["max_items_per_check"] = int(self.max_items_spin.value())
        parsed = RuleSet.from_dict(rules)
        return parsed.to_dict()

    def _build_fields(self) -> dict[str, Any]:
        first_run = self._first_run_value()
        existing_extra = dict(self.subscription.extra or {}) if self.subscription else {}
        existing_extra.update(dict(self.prefill.get("extra") or {}) if not self.subscription else {})
        extra = dict(existing_extra)
        extra["first_run"] = first_run
        if first_run == "latest":
            extra["first_run_limit"] = int(self.first_run_limit_spin.value())
        else:
            extra.pop("first_run_limit", None)
        backend_value = str(self.backend_combo.currentData() or "").strip().lower()
        if backend_value in ("native",):
            extra["backend"] = backend_value
        else:
            extra.pop("backend", None)
        sub_data: dict[str, Any] = {
            "name": self.name_edit.text().strip(),
            "media_type": str(self.media_combo.currentData() or "anime"),
            "source_type": str(self.source_combo.currentData() or "nyaa"),
            "source_url": self.url_edit.text().strip(),
            "interval_min": int(self.interval_spin.value()),
            "rules": self._build_rules(),
            "tags": split_csv(self.tags_edit.text()),
            "title_template": self.template_edit.text().strip(),
            "extra": extra,
        }
        if self.subscription is not None:
            sub_data["enabled"] = self.subscription.enabled
        return sub_data

    def _validate_step(self, step: int) -> bool:
        try:
            if step == 0:
                if not self.name_edit.text().strip():
                    raise ValueError("请填写订阅名称")
                if not self.url_edit.text().strip():
                    raise ValueError("请填写来源地址或关键词")
            elif step == 1:
                self._build_rules()
            elif step == 2:
                if self.latest_radio.isChecked() and self.first_run_limit_spin.value() < 1:
                    raise ValueError("最新条数必须 >= 1")
            elif step == 3:
                self._build_fields()
        except (ValueError, RuleError) as exc:
            self._show_error(str(exc))
            return False
        self.error_bar.setVisible(False)
        return True

    # ------------------------------------------------------------------ 预览

    def _refresh_preview_summary(self) -> None:
        try:
            fields = self._build_fields()
        except (ValueError, RuleError) as exc:
            self._show_error(str(exc))
            return
        first_run = fields["extra"].get("first_run", "all")
        lines = [
            f"{fields['name']}  ·  {SOURCE_LABELS.get(fields['source_type'], fields['source_type'])}  ·  {MEDIA_LABELS.get(fields['media_type'], fields['media_type'])}",
            f"来源：{fields['source_url']}",
            f"规则：{rules_summary(fields['rules'])}",
            f"每 {fields['interval_min']} 分钟检查一次  ·  首次范围：{first_run_label(fields['extra'])}",
        ]
        self.preview_summary.setText("\n".join(lines))
        if first_run == "baseline":
            note = "首次基线：第一次检查只把已存在候选记为已见、不下载；之后的新内容才会创建任务。预览只展示规则命中的候选。"
        elif first_run == "latest":
            note = f"首次检查只下载最新 {fields['extra'].get('first_run_limit', 3)} 条规则命中候选，其余记为已见。预览只展示规则命中的候选。"
        else:
            note = "首次检查会下载全部符合规则的候选（仍受每轮上限约束）。"
        self.preview_first_run_note.set_state(note, "info")
        self.preview_status.set_state("尚未运行预览，可直接保存。", "info")
        self.preview_list.clear()
        self._preview_generation += 1

    def _run_preview(self) -> None:
        if not self._validate_step(0) or not self._validate_step(1) or not self._validate_step(2):
            return
        try:
            fields = self._build_fields()
        except (ValueError, RuleError) as exc:
            self._show_error(str(exc))
            return
        self._preview_generation += 1
        generation = self._preview_generation
        self.preview_button.setEnabled(False)
        self.preview_status.set_state("正在抓取候选并套用规则…", "info")
        self.preview_list.clear()

        def on_success(report: CheckReport) -> None:
            if generation != self._preview_generation:
                return
            self.preview_button.setEnabled(True)
            self._show_preview_report(report)

        def on_error(message: str) -> None:
            if generation != self._preview_generation:
                return
            self.preview_button.setEnabled(True)
            self.preview_status.set_state(f"预览失败：{message}", "danger")

        run_async(
            self.runtime.preview_new_subscription,
            args=(fields,),
            on_success=on_success,
            on_error=on_error,
        )

    def _show_preview_report(self, report: CheckReport) -> None:
        self.preview_list.clear()
        if report.status != "ok":
            self.preview_status.set_state(report.error or "预览失败", "danger")
            return
        reasons = format_reasons(report.reasons)
        self.preview_status.set_state(
            format_report_line(report) + (("　｜　" + reasons) if reasons else ""),
            "info",
        )
        for item in report.preview_items:
            meta: list[str] = []
            if item.get("size_bytes") is not None:
                meta.append(fmt_size(item.get("size_bytes")))
            if item.get("quality"):
                meta.append(str(item.get("quality")))
            if item.get("episode") is not None:
                try:
                    meta.append(f"第{float(item['episode']):g}话")
                except (TypeError, ValueError):
                    pass
            if item.get("author"):
                meta.append(str(item.get("author")))
            title = str(item.get("title") or "")
            url = str(item.get("source_url") or "")
            row = QListWidgetItem(title + ("\n" + " · ".join(meta) if meta else "") + ("\n" + url if url else ""))
            row.setToolTip(url)
            self.preview_list.addItem(row)
        if not report.preview_items:
            self.preview_list.addItem(QListWidgetItem("（没有规则命中的候选）"))
        else:
            self.preview_list.addItem(
                QListWidgetItem(f"—— 共 {len(report.preview_items)} 条规则命中候选 ——")
            )
            self.preview_list.item(self.preview_list.count() - 1).setFlags(
                Qt.ItemFlag.NoItemFlags
            )

    # ------------------------------------------------------------------ 保存

    def _save(self) -> None:
        for step in (0, 1, 2):
            if not self._validate_step(step):
                self._set_step(step)
                return
        try:
            fields = self._build_fields()
            saved = self.runtime.save_subscription(
                fields, self.subscription.id if self.subscription else None
            )
        except (ValueError, RuleError, KeyError) as exc:
            self._show_error(str(exc))
            return
        except Exception as exc:  # 数据库/未知错误
            self._show_error(f"保存失败：{exc}")
            return
        self.saved_subscription = saved
        self.accept()
