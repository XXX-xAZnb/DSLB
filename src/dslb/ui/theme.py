"""DSLB 主题：终末地工业编辑风 · 蓝色信号强调 · 浅色（等高线纸面）/ 深色（夜航终端）。

QSS 由 Token 模板生成，浅/深两套都显式定义调色板与控件颜色，避免 Windows 深色系统主题下白底白字。
"""
from __future__ import annotations

from string import Template

from PySide6.QtGui import QColor, QFont, QPalette

from .endfield import DARK, LIGHT, THEMES, tokens

_QSS_TEMPLATE = Template("""
/* ============ 基础 ============ */
QWidget { color: $ink; }
QMainWindow, QWidget#central { background: $base; }
QWidget#bodyRow { background: transparent; }
QDialog, QMessageBox, QInputDialog { background-color: $paper; color: $ink; }
QMessageBox QLabel, QInputDialog QLabel, QDialog QLabel { color: $ink; background: transparent; }
QToolTip {
    color: $tooltip_fg; background-color: $tooltip_bg; border: 1px solid $accent_line;
    border-radius: 0px; padding: 5px 8px; font-size: 12px;
}

/* ============ 顶栏：只写应用名 ============ */
QFrame#appHeader { background: $top_bg; border-bottom: 1px solid $chrome_border; }
QLabel#appBrand {
    color: $ink; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 20px; font-weight: 700; padding-left: 11px;
    border-left: 4px solid $accent;
}
QPushButton#windowButton, QPushButton#windowCloseButton {
    background: transparent; border: none; border-radius: 0px; padding: 0px;
}
QPushButton#windowButton:hover, QPushButton#windowCloseButton:hover {
    background: $accent_soft; border: none;
}
QPushButton#windowButton:pressed, QPushButton#windowCloseButton:pressed {
    background: $accent; border: none;
}

/* ============ 左侧深蓝轨道 ============ */
QFrame#sidebarPanel { background: transparent; border: none; }
QFrame#sidebarBrand { background: transparent; border: none; }
QLabel#sidebarBrandTitle {
    color: $sidebar_text; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 14px; font-weight: 700;
}
QLabel#sidebarBrandSub { color: $sidebar_muted; font-size: 10px; }
QLabel#sidebarSection {
    color: $sidebar_muted; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 10px; font-weight: 600; padding: 9px 16px 4px 16px;
    background: transparent;
}
QListWidget#sidebar, QListWidget#smartNav {
    background: transparent; color: $sidebar_text; border: none;
    padding: 0; font-size: 13px; outline: 0;
}
QListWidget#sidebar::item, QListWidget#smartNav::item { border: none; background: transparent; padding: 0; margin: 0; }
QScrollArea#sidebarNavScroll { background: transparent; border: none; }
QWidget#sidebarNavContainer { background: transparent; }
QScrollArea#sidebarNavScroll QScrollBar:vertical { background: transparent; width: 4px; margin: 2px 0; }
QScrollArea#sidebarNavScroll QScrollBar::handle:vertical { background: $sidebar_line; min-height: 20px; }
QScrollArea#sidebarNavScroll QScrollBar::handle:vertical:hover { background: $accent; }
QScrollArea#sidebarNavScroll QScrollBar::add-line:vertical,
QScrollArea#sidebarNavScroll QScrollBar::sub-line:vertical { height: 0; }
QFrame#sidebarFooter { background: $sidebar_bg2; border: 1px solid $sidebar_line; border-radius: 0px; }
QLabel#sidebarFooterLabel {
    color: $sidebar_muted; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 10px; font-weight: 600;
}
QLabel#sidebarStats {
    color: $sidebar_stat; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 13px; font-weight: 700;
}
QLabel#sidebarVersion { color: $sidebar_muted; font-family: "Bahnschrift"; font-size: 10px; }

/* ============ 侧栏功能/系统轨道按钮 ============ */
QPushButton#railAction {
    background: transparent; border: none; border-left: 2px solid transparent;
    border-radius: 0px; color: $sidebar_text; text-align: left;
    padding: 0px 12px 0px 16px; font-size: 12px; font-weight: 500;
    font-family: "Bahnschrift", "Microsoft YaHei UI";
}
QPushButton#railAction:hover {
    background: $sidebar_hover; color: #FFFFFF; border-left: 2px solid $accent;
}
QPushButton#railAction:pressed { background: $sidebar_bg2; color: $sidebar_text; }

/* ============ 命令带 / 管理带 ============ */
QFrame#commandBar { background: $command_bg; border-bottom: 1px solid $chrome_border; }
QFrame#manageBar { background-color: $manage_bg; border-bottom: 1px solid $chrome_border; }
QLabel#eyebrowLabel {
    background: $accent; color: $accent_ink;
    font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 10px; font-weight: 700; padding: 2px 8px;
}
QLineEdit#searchBox {
    background: $control_bg; color: $ink; border: 1px solid $hair; border-left: 3px solid $accent;
    border-radius: 0px; padding: 8px 12px; font-size: 13px; min-height: 20px;
    selection-background-color: $accent; selection-color: $accent_ink;
}
QLineEdit#searchBox:focus { border: 1px solid $accent; border-left: 3px solid $accent; background: $control_bg; }
QLineEdit#searchBox:disabled { background: $disabled_bg; color: $disabled_fg; }

/* 0.30.0 主体库：排序/筛选控件、条件 chips、筛选浮层 */
QPushButton#filterButton { padding: 7px 11px; font-size: 12px; font-weight: 600; }
QLabel#batchPreview {
    background: $control_bg; color: $ink; border: 1px solid $hair;
    border-left: 3px solid $accent; padding: 9px 12px; font-size: 12px;
}
QLabel#importTagPreview {
    background: $control_bg; color: $ink; border: 1px solid $hair;
    border-left: 3px solid $accent; padding: 9px 12px; font-size: 12px;
}
QListWidget#importTagItems {
    background: $control_bg; color: $ink; border: 1px solid $hair;
    padding: 2px; font-size: 12px; outline: 0;
}
QListWidget#importTagItems::item { padding: 5px 6px; border-bottom: 1px solid $hair; }
QListWidget#importTagItems::indicator {
    width: 14px; height: 14px; border: 1px solid $accent_line; background: $control_bg;
}
QListWidget#importTagItems::indicator:hover { border: 1px solid $accent; }
QListWidget#importTagItems::indicator:checked { background: $accent; border: 1px solid $accent_deep; }
QCheckBox#batchRemoveCheck { color: $ink; font-size: 12px; spacing: 6px; padding: 2px 0px; }
QCheckBox#batchRemoveCheck::indicator {
    width: 13px; height: 13px; border: 1px solid $accent_line;
    background: $control_bg; border-radius: 0px;
}
QCheckBox#batchRemoveCheck::indicator:hover { border: 1px solid $accent; }
QCheckBox#batchRemoveCheck::indicator:checked { background: $accent; border: 1px solid $accent_deep; }
QPushButton#filterButton[active="true"] {
    background: $accent_soft; border-color: $accent_line; color: $accent_deep;
}
QLabel#sortLabel { color: $chrome_muted; font-size: 11px; font-weight: 600; }
QComboBox#librarySort, QComboBox#filterProgressCombo {
    background: $control_bg; color: $ink; border: 1px solid $hair;
    border-radius: 0px; padding: 6px 8px; font-size: 12px; min-height: 18px;
}
QComboBox#librarySort:hover, QComboBox#filterProgressCombo:hover { border-color: $accent; }
QComboBox#librarySort:disabled { background: $panel_soft; color: $muted; border-color: $hair; }
QComboBox#librarySort QAbstractItemView, QComboBox#filterProgressCombo QAbstractItemView {
    background: $panel; color: $ink; border: 1px solid $hair;
    selection-background-color: $accent; selection-color: $accent_ink;
}
QPushButton#sortOrderButton { padding: 0px; font-size: 14px; font-weight: 700; }
QPushButton#sortOrderButton:disabled { background: $panel_soft; color: $muted; border-color: $hair; }
QFrame#filterBar { background: $command_bg; border-bottom: 1px solid $chrome_border; }
QLabel#filterBarLabel { color: $chrome_muted; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px; font-weight: 600; }
QPushButton#filterChip {
    background: $accent_soft; color: $accent_deep; border: 1px solid $accent_line;
    padding: 3px 9px; font-size: 11px; font-weight: 600;
}
QPushButton#filterChip:hover { background: $accent; color: $accent_ink; border-color: $accent; }
QPushButton#filterClearBtn {
    background: transparent; border: none; color: $chrome_muted; font-size: 11px; padding: 3px 6px;
}
QPushButton#filterClearBtn:hover { background: transparent; color: $accent; border: none; }
QPushButton#selectionChip {
    background: $accent_soft; color: $accent_deep; border: 1px solid $accent_line;
    padding: 4px 9px; font-size: 11px; font-weight: 600;
}
QPushButton#selectionChip:hover { background: $accent; color: $accent_ink; border-color: $accent; }
QFrame#libraryFilterPopup { background: transparent; border: none; }
QFrame#libraryFilterCard { background: $panel; border: 1px solid $hair; border-radius: 0px; }
QFrame#tagSearchPopup { background: transparent; border: none; }
QFrame#tagSearchCard { background: $panel; border: 1px solid $hair; border-radius: 0px; }
QLabel#tagSearchTitle { color: $ink; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 12px; font-weight: 700; }
QLabel#tagSearchHint { color: $muted; font-size: 11px; }
QLabel#tagSearchEmpty { color: $muted; font-size: 12px; }
QTreeWidget#tagSearchList {
    background: $control_bg; color: $ink; border: 1px solid $hair;
    font-size: 13px; outline: 0;
}
QTreeWidget#tagSearchList::item { height: 30px; padding: 0px 8px; border: none; }
QTreeWidget#tagSearchList::item:hover { background: $control_hover; color: $ink; }
QTreeWidget#tagSearchList::item:selected { background: $accent; color: $accent_ink; }
QTreeWidget#tagManagerList {
    background: $control_bg; color: $ink; border: 1px solid $hair; font-size: 12px; outline: 0;
}
QTreeWidget#tagManagerList::item { height: 30px; padding: 0px 8px; }
QTreeWidget#tagManagerList::item:selected { background: $accent; color: $accent_ink; }
QTreeWidget#tagManagerList QHeaderView::section {
    background: $panel_soft; color: $ink_2; border: none; border-bottom: 1px solid $hair;
    padding: 5px 8px; font-size: 11px; font-weight: 600;
}
QLabel#filterTitle { color: $ink; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 13px; font-weight: 700; }
QLabel#filterSection { color: $ink_2; font-size: 11px; font-weight: 700; }
QLabel#filterHint { color: $muted; font-size: 11px; }
QFrame#libraryFilterCard QCheckBox { color: $ink; font-size: 12px; padding: 3px 0px; spacing: 6px; }
QFrame#libraryFilterCard QCheckBox::indicator {
    width: 13px; height: 13px; border: 1px solid $accent_line; background: $control_bg;
}
QFrame#libraryFilterCard QCheckBox::indicator:hover { border: 1px solid $accent; }
QFrame#libraryFilterCard QCheckBox::indicator:checked { background: $accent; border: 1px solid $accent_deep; }
QPushButton#filterLinkBtn { background: transparent; border: none; color: $accent; padding: 3px 6px; font-size: 11px; }
QPushButton#filterLinkBtn:hover { background: $accent_soft; color: $accent_deep; border: none; }
QPushButton#filterDoneBtn { background: $accent; color: $accent_ink; border: 1px solid $accent; padding: 5px 12px; font-size: 11px; font-weight: 600; }
QPushButton#filterDoneBtn:hover { background: $accent_hover; color: $accent_ink; border-color: $accent_hover; }
QScrollArea#filterTagScroll, QWidget#filterTagHost { background: transparent; border: none; }
QScrollArea#filterTagScroll QScrollBar:vertical { background: transparent; width: 4px; margin: 1px 0; }
QScrollArea#filterTagScroll QScrollBar::handle:vertical { background: $hair; min-height: 16px; }
QScrollArea#filterTagScroll QScrollBar::add-line:vertical,
QScrollArea#filterTagScroll QScrollBar::sub-line:vertical { height: 0; }

/* ============ 按钮 ============ */
QPushButton {
    background: $control_bg; color: $ink; border: 1px solid $hair; border-radius: 0px;
    padding: 7px 13px; font-size: 13px; font-weight: 500;
}
QPushButton:hover { background: $accent_soft; color: $ink; border-color: $accent; }
QPushButton:pressed { background: $accent_deep; color: $accent_ink; border-color: $accent_deep; }
QPushButton:disabled { background: $disabled_bg; color: $disabled_fg; border-color: $disabled_border; }
QPushButton:focus { outline: 0; }
QPushButton#primaryButton {
    background: $accent; color: $accent_ink; border: 1px solid $accent; font-weight: 700;
}
QPushButton#primaryButton:hover { background: $accent_hover; color: $accent_ink; border-color: $accent_hover; }
QPushButton#primaryButton:pressed { background: $accent_deep; color: $accent_ink; border-color: $accent_deep; }
QPushButton#primaryButton:disabled { background: $disabled_bg; color: $disabled_fg; border-color: $disabled_border; }
QPushButton#dangerButton { color: $danger; border-color: $hair; }
QPushButton#dangerButton:hover { background: $accent_soft; color: $ink; border-color: $accent; }
QPushButton#dangerButton:pressed { background: $accent_deep; color: $accent_ink; border-color: $accent_deep; }
QPushButton#dangerButton:disabled { background: $disabled_bg; color: $disabled_fg; border-color: $disabled_border; }
QPushButton#settingsButton, QPushButton#squareIconButton {
    background: $control_bg; color: $ink; border: 1px solid $hair;
    border-radius: 0px; padding: 6px;
}
QPushButton#settingsButton:hover, QPushButton#squareIconButton:hover {
    background: $accent_soft; border-color: $accent; color: $ink;
}
QPushButton#settingsButton:pressed, QPushButton#squareIconButton:pressed {
    background: $accent_deep; border-color: $accent_deep; color: $accent_ink;
}
QFrame#segmentedControl { background: $panel_soft; border: 1px solid $hair; border-radius: 0px; }
QPushButton#viewSwitch {
    background: transparent; color: $muted; border: 1px solid transparent; border-radius: 0px;
    padding: 4px 10px; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 12px; font-weight: 500;
}
QPushButton#viewSwitch:hover { background: $control_hover; color: $ink; }
QPushButton#viewSwitch:checked {
    background: $accent; color: $accent_ink; border: 1px solid $accent; font-weight: 700;
}
QPushButton#viewSwitch:checked:hover { background: $accent_hover; color: $accent_ink; border-color: $accent_hover; }
QPushButton#viewModeButton {
    background: $accent; color: $accent_ink; border: 1px solid $accent; border-radius: 0px;
    padding: 4px 10px; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 12px; font-weight: 700; min-height: 20px;
}
QPushButton#viewModeButton:hover { background: $accent_hover; border-color: $accent_hover; color: $accent_ink; }
QPushButton#viewModeButton:pressed { background: $accent_deep; border-color: $accent_deep; }

/* ============ 标题 / 统计 / 空状态 ============ */
QLabel#listTitle { color: $ink; font-size: 22px; font-weight: 800; }
QLabel#listSummary {
    color: $chrome_muted; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 11px; font-weight: 600; background: transparent; border: none; padding: 0 4px;
}
QFrame#manageBar QLabel#hintLabel { color: $chrome_muted; }
QFrame#manageBar QPushButton:disabled {
    background: rgba(255, 255, 255, 0.55); border: 1px solid $chrome_border; color: $disabled_fg;
}
QLabel#vaultLabel { color: $status_fg; font-size: 11px; padding-right: 8px; }
QFrame#emptyCard {
    background-color: $view_bg; border: 1px solid $hair; border-top: 3px solid $accent; border-radius: 0px;
}
QLabel#emptyIcon { background: transparent; padding: 2px; }
QLabel#emptyLabel { color: $muted; font-size: 13px; background: transparent; border: none; padding: 0 24px; }

/* ============ 表格 / 列表（半透明面板让等高线隐约透出） ============ */
QTableView#libraryTable {
    background-color: $view_bg; color: $ink; border: 1px solid $hair; border-radius: 0px;
    gridline-color: $hair_soft; selection-background-color: $selection; selection-color: $ink;
    alternate-background-color: transparent; font-size: 13px; outline: 0;
}
QHeaderView::section {
    background-color: $view_header; color: $ink_2; border: none;
    border-bottom: 1px solid $accent_line; padding: 9px 10px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-weight: 600; font-size: 11px;
}
QTableView#libraryTable::item { padding: 6px 10px; border-bottom: 1px solid $hair_soft; }
QTableView#libraryTable::item:hover { background-color: $hover_bg; }
QTableView#libraryTable::item:selected { background-color: $selection; color: $ink; }
QTableView#libraryTable QTableCornerButton::section { background-color: $view_header; border: none; }
QListView#libraryList {
    background-color: $view_bg; color: $ink; border: 1px solid $hair; border-radius: 0px;
    padding: 10px; font-size: 13px; outline: 0;
    selection-background-color: $selection; selection-color: $ink;
}
QListView#libraryList::item { color: $ink; border-radius: 0px; padding: 6px; margin: 3px; }
QListView#libraryList::item:hover { background-color: $hover_bg; }
QListView#libraryList::item:selected { background-color: $selection; color: $ink; }

/* ============ 对话框与卡片 ============ */
QDialog#importDialog, QDialog#itemDialog, QDialog#mergeDialog, QDialog#moveDialog,
QDialog#settingsDialog, QDialog#aboutDialog, QDialog#progressDialog,
QDialog#importProgressDialog, QDialog#assetPickerDialog, QDialog#assetEditDialog,
QDialog#readerDialog, QDialog#mediaPlayerDialog, QDialog#metadataScrapeDialog,
QDialog#downloaderImportDialog { background-color: $paper; }
QLabel#downloaderTitle { color: $ink; font-size: 20px; font-weight: 800; }
QWidget#mainContent { background: transparent; }
QFrame#card { background-color: $card; border: 1px solid $hair; border-radius: 0px; }
QLabel#scrapeBadge {
    background: $panel_soft; color: $ink_2; border: 1px solid $hair;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 700;
    padding: 3px 8px;
}
QFrame#scrapePreviewCard { background-color: $panel_soft; border: 1px solid $hair; border-radius: 0px; }
QListWidget#scrapeItemList, QListWidget#scrapeCandidateList, QListWidget#downloaderImportList {
    background-color: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 0px;
    padding: 4px; font-size: 13px; outline: 0;
}
QListWidget#scrapeItemList::item, QListWidget#scrapeCandidateList::item,
QListWidget#downloaderImportList::item {
    color: $ink; padding: 6px 8px; border-radius: 0px; margin: 1px 0;
}
QListWidget#scrapeItemList::item:selected, QListWidget#scrapeCandidateList::item:selected,
QListWidget#downloaderImportList::item:selected {
    background-color: $selection; color: $ink;
}
QListWidget#scrapeItemList::item:hover:!selected,
QListWidget#scrapeCandidateList::item:hover:!selected,
QListWidget#downloaderImportList::item:hover:!selected { background-color: $hover_bg; }
QLabel#scrapeCover {
    background-color: $input_bg; color: $muted; border: 1px solid $hair;
    font-size: 11px;
}
QLabel#candidateTitle { color: $ink; font-size: 17px; font-weight: 800; }
QLabel#candidateMeta { color: $muted; font-size: 11px; }
QLabel#candidateTags { color: $ink_2; font-size: 11px; }
QTextBrowser#scrapeSummary {
    background: transparent; border: none; color: $ink_2; font-size: 12px;
    selection-background-color: $selection; selection-color: $ink;
}
QProgressBar#scrapeProgress {
    background-color: $panel_soft; border: 1px solid $hair; border-radius: 0px;
    min-height: 8px; max-height: 8px; text-align: center; color: transparent;
}
QProgressBar#scrapeProgress::chunk { background-color: $accent; border-radius: 0px; }
QCheckBox { color: $ink; font-size: 13px; spacing: 6px; }
QCheckBox:disabled { color: $disabled_fg; }
QLabel#itemPreview {
    background: $panel_soft; color: $ink; border: 1px solid $hair;
    border-radius: 0px; padding: 4px;
}
QLabel#sectionTitle {
    color: $ink; font-size: 15px; font-weight: 700;
    border-left: 3px solid $accent; padding-left: 8px;
}
QLabel#fieldLabel { color: $ink_2; font-size: 12px; font-weight: 600; }
QLabel#hintLabel { color: $muted; font-size: 11px; }
/* 模态读条窗口 */
QLabel#progressHeading { color: $ink; font-size: 20px; font-weight: 700; }
QLabel#progressSummary { color: $ink_2; font-size: 13px; }
QLabel#progressStatus { color: $ink; font-size: 13px; font-weight: 600; }
QLabel#progressPercent {
    color: $accent; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 20px; font-weight: 700;
}
QProgressBar#importProgressBar {
    background-color: $panel_soft; border: 1px solid $hair; border-radius: 0px;
    min-height: 12px; max-height: 14px; text-align: center; color: transparent;
}
QProgressBar#importProgressBar::chunk { background-color: $accent; border-radius: 0px; }
QLabel#warnLabel { color: $danger; font-size: 12px; }
QLabel#detectInfo { color: $ink; font-size: 13px; font-weight: 600; }
QListWidget#importList, QListWidget#assetList, QListWidget#settingsList {
    background-color: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 0px;
    padding: 4px; font-size: 13px; outline: 0;
}
QListWidget#importList::item, QListWidget#assetList::item, QListWidget#settingsList::item {
    color: $ink; padding: 6px 8px; border-radius: 0px; margin: 1px 0;
}
QListWidget#importList::item:selected, QListWidget#assetList::item:selected,
QListWidget#settingsList::item:selected { background-color: $selection; color: $ink; }
QListWidget#importList::item:hover:!selected, QListWidget#assetList::item:hover:!selected {
    background-color: $hover_bg;
}
QPushButton#tagChip {
    background: $control_bg; color: $ink_2; border: 1px solid $hair; border-radius: 2px;
    padding: 4px 10px; font-size: 12px; font-weight: 400; min-height: 16px;
}
QPushButton#tagChip:hover { background: $accent_soft; color: $ink; border-color: $accent; }
QPushButton#tagChip:checked {
    background: $accent; color: $accent_ink; border-color: $accent; font-weight: 700;
}
QPushButton#customChip {
    background: $panel_soft; color: $ink; border: 1px solid $hair; border-radius: 2px;
    padding: 4px 10px; font-size: 12px; font-weight: 400; min-height: 16px;
}
QPushButton#customChip:hover { background: $accent_soft; color: $ink; border-color: $accent; }
QAbstractItemView {
    background-color: $input_bg; color: $ink;
    selection-background-color: $selection; selection-color: $ink;
}

/* ============ 状态栏 / 滚动条 ============ */
QStatusBar {
    background: $status_bg; color: $status_fg; border-top: 1px solid $sidebar_line;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px;
}
QStatusBar::item { border: none; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: $hair; min-height: 26px; }
QScrollBar::handle:vertical:hover { background: $accent; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 2px; }
QScrollBar::handle:horizontal { background: $hair; min-width: 26px; }
QScrollBar::handle:horizontal:hover { background: $accent; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

/* ============ 输入控件 ============ */
QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit {
    background: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 0px;
    padding: 7px 10px; font-size: 13px;
    selection-background-color: $accent; selection-color: $accent_ink;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border: 1px solid $accent; background: $input_bg;
}
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background: $disabled_bg; color: $disabled_fg; border-color: $disabled_border;
}
QComboBox { color: $ink; font-size: 13px; }
QComboBox:disabled { color: $disabled_fg; }
QComboBox QAbstractItemView {
    background: $input_bg; color: $ink; border: 1px solid $hair;
    selection-background-color: $accent; selection-color: $accent_ink; outline: 0;
}

/* ============ 内置播放 / 阅读 ============ */
QLabel#playerTitle { color: $ink; font-size: 20px; font-weight: 800; }
QLabel#playerSubtitle { color: $muted; font-size: 12px; }
QLabel#readerBadge {
    background: $panel_soft; color: $ink_2; border: 1px solid $hair;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 700; padding: 2px 8px;
}
QStackedWidget#playerStage, QFrame#playerAudioPage {
    background-color: #0B1424; border: 1px solid $hair;
}
QFrame#playerSide { background: $card; border: 1px solid $hair; }
QLabel#playerCover { background: transparent; }
QLabel#audioTrackTitle { color: #F2F7FF; font-size: 16px; font-weight: 700; }
QLabel#audioTrackArtist { color: #9FB6D6; font-size: 12px; }
QLabel#playerTime, QLabel#playerStatus {
    color: $muted; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px;
}
QListWidget#playerPlaylist {
    background-color: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 0px;
    padding: 4px; font-size: 13px; outline: 0;
}
QListWidget#playerPlaylist::item { color: $ink; padding: 6px 8px; margin: 1px 0; }
QListWidget#playerPlaylist::item:selected { background-color: $selection; color: $ink; }
QListWidget#playerPlaylist::item:hover:!selected { background-color: $hover_bg; }
QComboBox#playerSpeed, QComboBox#readerChapter {
    background-color: $control_bg; color: $ink; border: 1px solid $hair;
    border-radius: 0px; padding: 4px 8px; font-size: 12px;
}
QSlider#playerSeek::groove:horizontal, QSlider#playerVolume::groove:horizontal {
    height: 4px; background: $hair; border-radius: 0px;
}
QSlider#playerSeek::handle:horizontal, QSlider#playerVolume::handle:horizontal {
    background: $accent; width: 10px; margin: -4px 0; border-radius: 0px;
}
QPushButton#playerButton, QPushButton#readerButton {
    background: $control_bg; color: $ink; border: 1px solid $hair; padding: 5px 10px;
}
QPushButton#playerButton:hover, QPushButton#readerButton:hover {
    background: $accent_soft; border-color: $accent; color: $ink;
}
QPlainTextEdit#readerText, QTextBrowser#readerText {
    background-color: $input_bg; color: $ink; border: 1px solid $hair;
    padding: 18px 24px; font-size: 16px; outline: 0;
    selection-background-color: $accent; selection-color: $accent_ink;
}
QScrollArea#readerScroll { background-color: #0B1020; border: 1px solid $hair; }
QLabel#readerPage { background-color: #0B1020; color: $muted; }
QProgressBar#readerProgressBar {
    background-color: $panel_soft; border: 1px solid $hair; border-radius: 0px;
    min-height: 6px; max-height: 6px; text-align: center; color: transparent;
}
QProgressBar#readerProgressBar::chunk { background-color: $accent; }

/* ============ 设置中心 ============ */
QFrame#settingsHeader { background: $paper; border-bottom: 1px solid $hair; }
QLabel#settingsTitle { color: $ink; font-size: 20px; font-weight: 800; }
QLabel#settingsPageTitle {
    color: $ink; font-size: 16px; font-weight: 800;
    border-left: 4px solid $accent; padding-left: 9px;
}
QFrame#settingsFooter { background: $paper; border-top: 1px solid $hair; }
QListWidget#settingsNav {
    background: $sidebar_bg; color: $sidebar_text; border: none; border-right: 1px solid $sidebar_line;
    padding: 10px 8px; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 12px; outline: 0;
}
QListWidget#settingsNav::item { color: $sidebar_text; padding: 10px 12px; border-radius: 0px; margin: 1px 0; }
QListWidget#settingsNav::item:hover:!selected {
    background: $sidebar_hover; color: #FFFFFF; border-left: 2px solid $accent;
}
QListWidget#settingsNav::item:selected { background: $accent; color: $accent_ink; font-weight: 700; }
QStackedWidget#settingsStack { background: transparent; }
QFrame#futureCard { background: $future_bg; border: 1px dashed $future_border; border-radius: 0px; }
QLabel#futureTitle { color: $ink_2; font-size: 13px; font-weight: 600; }
QLabel#futureBadge {
    background: $badge_bg; color: $badge_fg; border-radius: 0px;
    padding: 2px 7px; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 600;
}

/* ============ 关于 / 帮助弹窗 ============ */
QFrame#aboutHeader { background: $sidebar_bg; border-bottom: 3px solid $accent; }
QLabel#aboutTitle {
    color: #F4F8FE; font-family: "Bahnschrift", "Microsoft YaHei UI";
    font-size: 18px; font-weight: 700;
}
QLabel#aboutSub { color: $sidebar_muted; font-family: "Bahnschrift"; font-size: 10px; }
QLabel#aboutIndex {
    color: $sidebar_stat; font-family: "Bahnschrift"; font-size: 10px; font-weight: 600;
}
QLabel#aboutHeading { color: $ink; font-size: 13px; font-weight: 700; }
QLabel#aboutMuted { color: $muted; font-size: 12px; }
QLabel#aboutBody { color: $ink_2; font-size: 12px; }
QLabel#aboutKey {
    background: $sidebar_bg; color: $sidebar_stat; padding: 2px 6px; border-left: 2px solid $accent;
    font-family: "Bahnschrift", "Consolas", monospace; font-size: 11px; font-weight: 600;
}
QFrame#aboutRule { background: $hair; border: none; }

/* ============ Toast 悬浮提示 ============ */
QFrame#toast {
    background-color: $toast_bg; border: 1px solid $toast_bg; border-left: 4px solid $accent;
    border-radius: 0px;
}
QLabel#toastLabel { color: $toast_fg; background: transparent; font-size: 13px; font-weight: 600; }

/* ============ 菜单（右键 / 托盘 / 输入框弹出） ============ */
QMenuBar {
    background-color: $paper; color: $ink; border-bottom: 1px solid $hair;
    padding: 3px 8px; font-size: 13px;
}
QMenuBar::item { background: transparent; color: $ink; padding: 5px 10px; margin: 0 1px; }
QMenuBar::item:selected { background: $accent_soft; color: $ink; }
QMenu {
    background-color: $panel; color: $ink;
    border: 1px solid $hair; border-radius: 0px; padding: 4px;
}
QMenu::item {
    background-color: transparent; color: $ink;
    padding: 7px 22px 7px 12px; border-radius: 0px; margin: 1px 2px;
}
QMenu::item:selected { background-color: $accent; color: $accent_ink; }
QMenu::item:disabled { color: $muted_light; background-color: transparent; }
QMenu::separator { height: 1px; background: $hair; margin: 4px 8px; }
QMenu::icon { padding-left: 8px; }
/* ============ 0.18+ 播放器：深色影院玻璃 · PotPlayer 风格简洁高级 UI ============ */
QDialog#mediaPlayerDialog { background-color: #070C15; }
QDialog#mediaPlayerDialog QLabel { color: #E6EEF9; background: transparent; }
QWidget#playerTop { background: transparent; }
QLabel#playerEyebrow {
    background: #12305A; color: #8FBEFF; border: 1px solid #234B7D; border-radius: 3px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 700; padding: 3px 9px;
}
QLabel#playerBadge {
    background: #0B1A2E; color: #8FBEFF; border: 1px solid #1E3A5F; border-radius: 10px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 600; padding: 3px 10px;
}
QLabel#playerTitle { color: #F5F9FF; font-size: 21px; font-weight: 800; }
QLabel#playerSubtitle { color: #8197B5; font-size: 12px; }
QStackedWidget#playerStage { background-color: rgba(5, 10, 18, 232); border: 1px solid #1A2A40; border-radius: 6px; }
QFrame#playerAudioPage { background-color: rgba(7, 14, 26, 236); border: none; }
QLabel#playerCover { background: transparent; }
QLabel#audioTrackTitle { color: #F5F9FF; font-size: 18px; font-weight: 700; }
QLabel#audioTrackArtist { color: #8EA5C4; font-size: 12px; }
QFrame#playerControls { background-color: rgba(12, 22, 37, 228); border: 1px solid #1C2E47; border-radius: 6px; }
QPushButton#playerPlayBtn {
    background: #4C8DFF; color: #061022; border: none; border-radius: 17px;
    font-size: 13px; font-weight: 800; padding: 0 14px;
}
QPushButton#playerPlayBtn:hover { background: #74ABFF; color: #061022; }
QPushButton#playerPlayBtn:pressed { background: #2F6FE0; color: #FFFFFF; }
QPushButton#playerIcoBtn {
    background: transparent; color: #C8D8EC; border: 1px solid transparent; border-radius: 4px;
    padding: 5px 8px; font-size: 12px; font-weight: 600;
}
QPushButton#playerIcoBtn:hover { background: #13233A; color: #FFFFFF; border-color: #243F61; }
QPushButton#playerIcoBtn:pressed { background: #1A3252; color: #FFFFFF; }
QPushButton#playerIcoBtn:checked { background: #15325A; color: #FFFFFF; border-color: #4C8DFF; }
QPushButton#playerIcoBtn:disabled { background: transparent; color: #465A75; border-color: transparent; }
QComboBox#playerSpeed {
    background: #0F1B2D; color: #E6EEF9; border: 1px solid #243C5A; border-radius: 4px;
    padding: 4px 6px; min-width: 44px; font-size: 12px;
}
QComboBox#playerSpeed:hover { border-color: #4C8DFF; }
QComboBox#playerSpeed QAbstractItemView {
    background: #0D1727; color: #E6EEF9; border: 1px solid #243C5A;
    selection-background-color: #1B3A60; selection-color: #FFFFFF; outline: 0;
}
QSlider#playerSeek { min-height: 24px; }
QSlider#playerSeek::groove:horizontal { height: 4px; background: #233550; border-radius: 2px; margin: 0; }
QSlider#playerSeek::sub-page:horizontal { background: #4C8DFF; border-radius: 2px; height: 4px; }
QSlider#playerSeek::handle:horizontal { background: #FFFFFF; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }
QSlider#playerSeek::handle:horizontal:hover { background: #BBD6FF; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QSlider#playerVolume { min-height: 24px; }
QSlider#playerVolume::groove:horizontal { height: 4px; background: #263A55; border-radius: 2px; }
QSlider#playerVolume::sub-page:horizontal { background: #5E9BFF; border-radius: 2px; height: 4px; }
QSlider#playerVolume::handle:horizontal { background: #DDE9F9; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }
QSlider#playerVolume::handle:horizontal:hover { background: #FFFFFF; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QLabel#playerTime { color: #93A8C4; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 11px; }
QLabel#playerStatus { color: #6F86A4; font-size: 11px; padding-left: 2px; }
QFrame#playerSide { background: rgba(10, 18, 32, 228); border: 1px solid #1C2C44; border-radius: 6px; }
QLabel#playerPlaylistTitle {
    color: #DCE8F8; font-size: 13px; font-weight: 700; padding: 4px 4px 6px 9px; border-left: 3px solid #4C8DFF;
}
QListWidget#playerPlaylist { background: transparent; color: #B7C7DB; border: none; padding: 2px; outline: 0; font-size: 13px; }
QListWidget#playerPlaylist::item {
    color: #B7C7DB; padding: 9px 10px; margin: 2px 0; border-radius: 4px; border-left: 2px solid transparent;
}
QListWidget#playerPlaylist::item:hover:!selected { background: #101E32; color: #E8F0FB; }
QListWidget#playerPlaylist::item:selected { background: #132A47; color: #FFFFFF; border-left: 2px solid #4C8DFF; }
QLabel#playerOsd {
    background-color: rgba(5, 12, 22, 228); color: #F5F9FF; border: 1px solid #2D4E78; border-radius: 6px;
    padding: 8px 16px; font-size: 14px; font-weight: 600;
}

/* ============ 0.20 无边框子窗口统一标题栏 ============ */
QFrame#dialogHeader { background-color: $base; border-bottom: 1px solid $hair; }
QWidget#dialogBody { background: transparent; }
QLabel#dialogBrand {
    background-color: $accent; color: $accent_ink; border-radius: 3px;
    font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 9px; font-weight: 800; padding: 1px;
}
QLabel#dialogTitle { color: $ink; font-size: 13px; font-weight: 600; background: transparent; }
QDialog#mediaPlayerDialog QFrame#dialogHeader { background-color: #070C15; border-bottom: 1px solid #16243A; }
QDialog#mediaPlayerDialog QWidget#dialogBody { background-color: transparent; }
QDialog#mediaPlayerDialog QLabel#dialogTitle { color: #DCE8F8; font-size: 13px; font-weight: 600; }
QDialog#mediaPlayerDialog QPushButton#windowButton, QDialog#mediaPlayerDialog QPushButton#windowCloseButton {
    background: transparent; border: none; border-radius: 0px; padding: 0px;
}
QDialog#mediaPlayerDialog QPushButton#windowButton:hover, QDialog#mediaPlayerDialog QPushButton#windowCloseButton:hover {
    background: #13233A; border: none;
}
QDialog#mediaPlayerDialog QPushButton#windowButton:pressed, QDialog#mediaPlayerDialog QPushButton#windowCloseButton:pressed {
    background: #274A78; border: none;
}

/* ============ 0.21 播放器设置面板（深色玻璃浮层） ============ */
QWidget#playerSettingsRoot { background: transparent; }
QFrame#playerSettingsPanel { background-color: #0C1625; border: 1px solid #355577; border-radius: 8px; }
QWidget#playerSettingsRoot QLabel#settingsTitle { color: #F5F9FF; font-size: 15px; font-weight: 700; background: transparent; }
QLabel#settingsHint { color: #8197B5; font-size: 11px; background: transparent; }
QLabel#settingsGroup { color: #8FB8FF; font-size: 11px; font-weight: 700; padding: 2px 0 2px 8px; border-left: 3px solid #4C8DFF; background: transparent; }
QLabel#settingsRow { color: #C8D8EC; font-size: 12px; background: transparent; }
QFrame#settingsDivider { background-color: #1C2E47; border: none; }
QComboBox#playerSettingsCombo {
    background-color: #0A1422; color: #E6EEF9; border: 1px solid #243C5A; border-radius: 4px;
    padding: 4px 8px; font-size: 12px; min-height: 20px;
}
QComboBox#playerSettingsCombo:hover { border-color: #4C8DFF; }
QComboBox#playerSettingsCombo:disabled { color: #4B607D; background-color: #0A1019; border-color: #1A2738; }
QComboBox#playerSettingsCombo::drop-down { border: none; width: 18px; }
QComboBox#playerSettingsCombo QAbstractItemView {
    background-color: #0D1727; color: #E6EEF9; border: 1px solid #243C5A; outline: 0;
    selection-background-color: #1B3A60; selection-color: #FFFFFF;
}
QPushButton#playerSettingsToggle {
    background-color: #101B2C; color: #8197B5; border: 1px solid #2A405D; border-radius: 13px;
    font-size: 11px; font-weight: 700; padding: 2px 8px;
}
QPushButton#playerSettingsToggle:hover { border-color: #4C8DFF; color: #DCE8F8; }
QPushButton#playerSettingsToggle:checked { background-color: #173A66; color: #FFFFFF; border-color: #4C8DFF; }
QPushButton#settingsGhostBtn {
    background: transparent; color: #9FB2CA; border: 1px solid #243C5A; border-radius: 4px;
    padding: 6px 12px; font-size: 12px; font-weight: 600;
}
QPushButton#settingsGhostBtn:hover { background-color: #13233A; color: #FFFFFF; border-color: #4C8DFF; }
QPushButton#settingsGhostBtn:pressed { background-color: #1A3252; }
QPushButton#settingsPrimaryBtn {
    background-color: #4C8DFF; color: #061022; border: none; border-radius: 4px;
    padding: 6px 16px; font-size: 12px; font-weight: 800;
}
QPushButton#settingsPrimaryBtn:hover { background-color: #74ABFF; }
QPushButton#settingsPrimaryBtn:pressed { background-color: #2F6FE0; color: #FFFFFF; }

/* ============ 0.22 播放器：等高线背景面板透明、列表操作、音量条、快捷键速查 ============ */
QWidget#playerContent { background: transparent; }
QPushButton#playerSideBtn {
    background: transparent; color: #AFC2D9; border: 1px solid #243C5A; border-radius: 4px;
    padding: 4px 6px; font-size: 11px; font-weight: 600;
}
QPushButton#playerSideBtn:hover { background: #13233A; color: #FFFFFF; border-color: #4C8DFF; }
QPushButton#playerSideBtn:pressed { background: #1A3252; color: #FFFFFF; }
QLabel#shortcutKey {
    color: #DCE8F8; background-color: #0A1422; border: 1px solid #2A405D; border-radius: 4px;
    padding: 2px 7px; font-family: "Bahnschrift", "Microsoft YaHei UI"; font-size: 10px; font-weight: 600;
}
QLabel#shortcutDesc { color: #AFC2D9; font-size: 11px; background: transparent; }

/* ============ 0.51 Apple 风格统一圆角 / 白蓝 · 黑曜石黑紫 ============ */
QToolTip { border-radius: 8px; padding: 5px 9px; border: none; }
QLabel#appBrand {
    color: $ink; font-family: "Segoe UI Variable Display", "Segoe UI", "Microsoft YaHei UI";
    font-size: 18px; font-weight: 700; padding-left: 4px; border-left: none;
}
QPushButton { border-radius: 9px; padding: 7px 13px; font-weight: 500; }
QPushButton#primaryButton, QPushButton#dangerButton, QPushButton#filterDoneBtn { border-radius: 9px; }
QPushButton#viewModeButton { border-radius: 9px; padding: 5px 11px; font-weight: 600; }
QPushButton#settingsButton, QPushButton#squareIconButton { border-radius: 10px; padding: 6px; }
QFrame#segmentedControl { border-radius: 10px; }
QPushButton#viewSwitch { border-radius: 8px; }
QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit, QComboBox { border-radius: 9px; }
QLineEdit#searchBox {
    border: 1px solid $hair; border-left: 1px solid $hair; border-radius: 12px;
    padding: 8px 13px; background: $control_bg;
}
QLineEdit#searchBox:focus { border: 1px solid $accent; background: $control_bg; }
QComboBox#librarySort, QComboBox#filterProgressCombo { border-radius: 9px; }
QComboBox {
    background: $control_bg; color: $ink; border: 1px solid $hair; border-radius: 9px;
    padding: 6px 12px; min-height: 20px;
}
QComboBox:hover { border-color: $accent_line; }
QComboBox:focus { border-color: $accent; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView {
    background: $panel; color: $ink; border: 1px solid $hair; border-radius: 10px;
    selection-background-color: $accent_soft; selection-color: $accent; outline: 0;
}
QPushButton#filterChip, QPushButton#selectionChip, QPushButton#tagChip, QPushButton#customChip { border-radius: 14px; }
QFrame#libraryFilterCard, QFrame#tagSearchCard { border-radius: 14px; }
QFrame#manageBar QPushButton:disabled { background: $disabled_bg; border: 1px solid $disabled_border; color: $disabled_fg; }
QFrame#emptyCard { border: 1px solid $hair; border-radius: 18px; background-color: $card; }
QFrame#card, QFrame#scrapePreviewCard, QFrame#futureCard { border-radius: 14px; }
QTableView#libraryTable, QListView#libraryList {
    border-radius: 14px; background-color: $view_bg; border: 1px solid $hair;
}
QListView#libraryList { padding: 8px; }
QHeaderView::section { background-color: $view_header; border-bottom: 1px solid $hair; }
QTableView#libraryTable::item { border-bottom: 1px solid $hair_soft; }
QLabel#eyebrowLabel {
    background: transparent; color: $muted; padding: 0;
    font-family: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI"; font-weight: 600;
}
QLabel#sectionTitle, QLabel#settingsPageTitle { border-left: none; padding-left: 0; font-weight: 700; }
QLabel#listTitle { font-weight: 700; font-size: 24px; }
QFrame#sidebarFooter { background: transparent; border: none; border-top: 1px solid $sidebar_line; border-radius: 0px; }
QFrame#sidebarPanel { background: transparent; }
QPushButton#railAction {
    border-radius: 9px; padding: 0px 12px; border-left: none;
    font-family: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI";
    font-size: 13px; font-weight: 500;
}
QPushButton#railAction:hover, QPushButton#railAction:checked {
    background: $accent_soft; color: $accent; border-left: none;
}
QPushButton#railAction:checked { font-weight: 600; }
QPushButton#railCollapseBtn {
    background: transparent; border: none; border-radius: 8px; padding: 4px;
    color: $sidebar_muted;
}
QPushButton#railCollapseBtn:hover { background: $sidebar_hover; color: $sidebar_text; }
QListWidget#settingsNav {
    background: $sidebar_bg; color: $sidebar_text; border: none; border-right: 1px solid $sidebar_line;
    border-radius: 0px; padding: 12px 8px; font-family: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI";
    font-size: 13px;
}
QListWidget#settingsNav::item { border-radius: 9px; padding: 10px 12px; border: none; margin: 2px 0; }
QListWidget#settingsNav::item:selected { background: $accent_soft; color: $accent; font-weight: 600; }
QListWidget#settingsNav::item:hover:!selected { background: $sidebar_hover; color: $ink; border-left: none; }
QFrame#settingsHeader { background: transparent; border-bottom: 1px solid $hair; }
QFrame#settingsFooter { background: transparent; border-top: 1px solid $hair; }
QFrame#toast {
    background-color: $toast_bg; border: 1px solid $toast_bg; border-left: 1px solid $toast_bg;
    border-radius: 12px;
}
QLabel#toastLabel { color: $toast_fg; font-size: 12px; font-weight: 600; }
QMenu { border-radius: 10px; padding: 6px; }
QMenu::item { border-radius: 7px; padding: 7px 22px 7px 12px; }
QMenu::item:selected { background-color: $accent_soft; color: $accent; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal { border-radius: 4px; }
QFrame#dialogHeader { background-color: $paper; border-bottom: 1px solid $hair; }
QLabel#dialogBrand { border-radius: 6px; }
QStatusBar { background: $status_bg; color: $status_fg; border-top: 1px solid $chrome_border; }
QFrame#manageBar QLabel#hintLabel { color: $muted; }
QFrame#commandBar { background: $command_bg; border-bottom: 1px solid $chrome_border; }
QFrame#manageBar { background-color: $manage_bg; border-bottom: 1px solid $chrome_border; }
QFrame#filterBar { background: $command_bg; border-bottom: 1px solid $chrome_border; }

/* 下载与订阅：顶部搜索 / 一键切换、队列态 */
QLineEdit#dlSearch {
    background: $input_bg; color: $ink; border: 1px solid $hair; border-radius: 17px;
    padding: 9px 16px; font-size: 14px; min-height: 20px;
}
QLineEdit#dlSearch:focus { border: 1px solid $accent; background: $control_bg; }
QPushButton#dlModeButton {
    background: $accent; color: $accent_ink; border: none; border-radius: 19px; padding: 9px;
}
QPushButton#dlModeButton:hover { background: $accent_hover; }
QPushButton#dlModeButton[mode="queue"] {
    background: $accent_soft; color: $accent; border: 1px solid $accent_line;
}
QPushButton#dlCategoryChip {
    background: $card; color: $ink_2; border: 1px solid $hair; border-radius: 14px;
    padding: 5px 14px; font-size: 12px; font-weight: 500;
}
QPushButton#dlCategoryChip:hover { border-color: $accent_line; color: $accent; }
QPushButton#dlCategoryChip:checked {
    background: $accent_soft; color: $accent; border-color: $accent_line; font-weight: 600;
}
QLabel#dlQueueTitle { color: $ink; font-size: 22px; font-weight: 700; }
QLabel#dlSearchHint { color: $muted; background: transparent; padding: 72px 24px; }
QLabel#dlSectionTitle { color: $ink; font-size: 15px; font-weight: 700; }
QLabel#dlSectionHint { color: $muted; font-size: 12px; }
QPushButton#dlMoreButton {
    background: $card; color: $ink_2; border: 1px solid $hair; border-radius: 15px;
    padding: 4px 10px; font-size: 14px; font-weight: 600;
}
QPushButton#dlMoreButton:hover { background: $control_hover; color: $ink; border-color: $accent_line; }
QFrame#dlTopBar { background: transparent; }
QFrame#dlQueueView { background: transparent; }
QFrame#dlSearchView { background: transparent; }

/* ============ 0.51.2 极简 Apple：去掉装饰线条与框，用留白/底色分组 ============ */
QFrame#appHeader { background: $base; border: none; }
QLabel#appBrand {
    color: $ink; font-family: "Segoe UI Variable Display", "Segoe UI", "Microsoft YaHei UI";
    font-size: 15px; font-weight: 600; padding-left: 2px; border: none;
}
QFrame#commandBar, QFrame#filterBar, QFrame#manageBar { background: transparent; border: none; }
QLineEdit#searchBox {
    background: $panel_soft; color: $ink; border: none; border-left: none; border-radius: 11px;
    padding: 8px 13px;
}
QLineEdit#searchBox:focus { background: $control_bg; border: none; }
QPushButton {
    background: transparent; color: $ink; border: none; border-radius: 9px; padding: 7px 11px;
}
QPushButton:hover { background: $hover_bg; color: $ink; border: none; }
QPushButton:pressed { background: $accent_soft; color: $accent; border: none; }
QPushButton:disabled { background: transparent; color: $disabled_fg; border: none; }
QPushButton#primaryButton, QPushButton#filterDoneBtn {
    background: $accent; color: $accent_ink; border: none; font-weight: 600;
}
QPushButton#primaryButton:hover, QPushButton#filterDoneBtn:hover { background: $accent_hover; color: $accent_ink; }
QPushButton#dangerButton { background: transparent; color: $danger; border: none; }
QPushButton#dangerButton:hover { background: $danger; color: $accent_ink; }
QPushButton#viewModeButton { background: transparent; color: $ink; border: none; padding: 5px 8px; }
QPushButton#viewModeButton:hover { background: $hover_bg; color: $ink; }
QPushButton#filterButton[active="true"] { background: $accent_soft; color: $accent; border: none; }
QPushButton#searchToggleButton, QPushButton#filterButton, QPushButton#sortMenuButton, QPushButton#sortOrderButton {
    background: transparent; border: none; border-radius: 17px; padding: 0;
}
QPushButton#searchToggleButton:hover, QPushButton#filterButton:hover, QPushButton#sortMenuButton:hover, QPushButton#sortOrderButton:hover {
    background: $hover_bg;
}
QPushButton#searchToggleButton:pressed, QPushButton#filterButton:pressed, QPushButton#sortMenuButton:pressed, QPushButton#sortOrderButton:pressed {
    background: $accent_soft;
}
QPushButton#searchToggleButton[active="true"], QPushButton#sortMenuButton[active="true"] {
    background: $accent_soft;
}
QPushButton#sortOrderButton:disabled { background: transparent; }
QPushButton#filterChip, QPushButton#selectionChip {
    background: $accent_soft; color: $accent; border: none; border-radius: 14px; padding: 4px 10px;
}
QPushButton#filterClearBtn { color: $muted; background: transparent; }
QComboBox#librarySort { background: transparent; border: none; padding: 6px 4px; }
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QPlainTextEdit {
    background: $panel_soft; border: none; border-radius: 9px; padding: 7px 10px;
}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    background: $control_bg; border: none;
}
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView { background: $paper; border: none; border-radius: 10px; }
QTableView#libraryTable, QListView#libraryList {
    background: transparent; border: none; border-radius: 0;
}
QHeaderView::section {
    background: transparent; color: $muted; border: none; border-bottom: none;
    padding: 8px 10px; font-size: 11px; font-weight: 600;
}
QTableView#libraryTable::item { border: none; padding: 8px 10px; }
QTableView#libraryTable::item:selected, QListView#libraryList::item:selected {
    background: $accent_soft; color: $ink; border-radius: 8px;
}
QTableView#libraryTable::item:hover, QListView#libraryList::item:hover { background: $hover_bg; }
QFrame#emptyCard { background: transparent; border: none; border-radius: 0; }
QLabel#emptyLabel { color: $muted; padding: 0 24px; }
QFrame#settingsHeader, QFrame#settingsFooter { background: transparent; border: none; }
QListWidget#settingsNav { background: transparent; border: none; padding: 8px 6px; }
QListWidget#settingsNav::item { padding: 9px 12px; border-radius: 8px; border: none; margin: 1px 0; }
QListWidget#settingsNav::item:selected { background: $accent_soft; color: $accent; font-weight: 600; }
QFrame#card { background: $paper; border: none; border-radius: 14px; }
QListWidget#importTagItems, QListWidget#importList, QListWidget#assetList, QListWidget#settingsList {
    background: $panel_soft; border: none; border-radius: 10px;
}
QFrame#scrapePreviewCard { background: $panel_soft; border: none; border-radius: 14px; }
QDialog#metadataScrapeDialog { background-color: transparent; }
QDialog#metadataScrapeDialog QFrame#card { background: transparent; border: none; border-radius: 0; }
QListWidget#scrapeItemList, QListWidget#scrapeCandidateList {
    background: $panel_soft; border: none; border-radius: 12px; padding: 4px;
}
QListWidget#scrapeItemList::item, QListWidget#scrapeCandidateList::item {
    border: none; border-radius: 8px; padding: 7px 9px; margin: 1px 0;
}
QStatusBar { background: $base; color: $muted; border-top: none; }
QFrame#dialogHeader { background: transparent; border: none; }
QDialog#mediaPlayerDialog QFrame#dialogHeader { background-color: transparent; border-bottom: none; }
QLabel#dialogTitle { color: $ink; font-size: 13px; font-weight: 600; }
QFrame#libraryFilterCard, QFrame#tagSearchCard { background: $paper; border: none; border-radius: 14px; }
QPushButton#tagChip, QPushButton#customChip {
    background: $panel_soft; color: $ink_2; border: none; border-radius: 12px; padding: 5px 12px;
}
QPushButton#tagChip:hover { background: $hover_bg; color: $ink; border: none; }
QPushButton#tagChip:checked { background: $accent_soft; color: $accent; border: none; }
QFrame#aboutHeader { background: transparent; border: none; }
QFrame#iconPreviewTile {
    background: $panel_soft; border: 1px solid $hair; border-radius: 14px;
}
QLabel#iconPreviewLabel {
    color: $ink_2; background: transparent; border: none; font-size: 13px; font-weight: 600;
}
QLabel#bgPreview {
    background: $panel_soft; color: $muted; border: 1px solid $hair;
    border-radius: 8px; padding: 0; font-size: 11px;
}

""")


def _surface_rgba(color: str, alpha: float) -> str:
    c = QColor(str(color))
    a = max(0.0, min(1.0, float(alpha)))
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a:.3f})"


def background_surface_alpha(visibility: float) -> float:
    """背景图可见度 0–1 → 主题表面不透明度（越透出图片越低，最低 0.35 保可读）。"""
    v = max(0.0, min(1.0, float(visibility or 0.0)))
    return max(0.35, 1.0 - 0.65 * v)


def _background_qss(t: dict, alpha: float) -> str:
    """仅在主窗口内降低主要表面的不透明度；对话框/弹出菜单保持主题不透明以保证可读。"""
    def rgba(key: str) -> str:
        return _surface_rgba(str(t[key]), alpha)

    return f"""
/* ============ 0.65 自定义背景图：主窗口表面半透明 ============ */
QMainWindow#mainWindow, QMainWindow#mainWindow QWidget#central,
QMainWindow#mainWindow QWidget#bodyRow, QMainWindow#mainWindow QWidget#libraryPage,
QMainWindow#mainWindow QWidget#mainBody, QMainWindow#mainWindow QStackedWidget#workspaceStack {{
    background: transparent;
}}
QMainWindow#mainWindow QFrame#appHeader {{ background: {rgba("top_bg")}; }}
QMainWindow#mainWindow QFrame#commandBar, QMainWindow#mainWindow QFrame#filterBar {{
    background: {rgba("command_bg")};
}}
QMainWindow#mainWindow QFrame#manageBar {{ background-color: {rgba("manage_bg")}; }}
QMainWindow#mainWindow QFrame#musicBar {{ background-color: {rgba("music_bar_bg")}; border-top: none; }}
QMainWindow#mainWindow QStatusBar {{ background: {rgba("base")}; color: {t["muted"]}; }}
QMainWindow#mainWindow QTableView#libraryTable, QMainWindow#mainWindow QListView#libraryList {{
    background-color: {rgba("view_bg")};
}}
QMainWindow#mainWindow QHeaderView::section,
QMainWindow#mainWindow QTableView#libraryTable QTableCornerButton::section {{
    background-color: {rgba("view_header")};
}}
QMainWindow#mainWindow QFrame#card {{ background: {rgba("paper")}; }}
QMainWindow#mainWindow QDialog#settingsDialog, QMainWindow#mainWindow QDialog#metadataScrapeDialog {{
    background-color: {rgba("paper")};
}}
"""


def build_background_qss(
    mode: str = "light",
    background_visibility: float = 0.0,
    *,
    surface_alpha: float | None = None,
) -> str:
    """仅主窗口本地使用的半透明表面覆盖 QSS；可见度为 0 时返回空串。"""
    v = max(0.0, min(1.0, float(background_visibility or 0.0)))
    if v <= 0 and surface_alpha is None:
        return ""
    t = THEMES.get(mode, LIGHT)
    alpha = surface_alpha if surface_alpha is not None else background_surface_alpha(v)
    return _background_qss(t, max(0.0, min(1.0, float(alpha))))


def build_qss(mode: str = "light", *, background_visibility: float = 0.0) -> str:
    t = THEMES.get(mode, LIGHT)
    qss = _QSS_TEMPLATE.substitute(t)
    v = max(0.0, min(1.0, float(background_visibility or 0.0)))
    if v > 0:
        qss += build_background_qss(mode, v)
    return qss


APP_QSS = build_qss("light")


def build_palette(mode: str = "light") -> QPalette:
    """显式调色板：浅色墨蓝字纸白底；深色亮字深蓝底；禁用态、选中态同步。"""
    t = tokens(mode)
    pal = QPalette()
    R = QPalette.ColorRole
    G = QPalette.ColorGroup
    colors = {
        R.Window: t["paper"],
        R.WindowText: t["ink"],
        R.Base: t["input_bg"],
        R.AlternateBase: t["panel"],
        R.ToolTipBase: t["tooltip_bg"],
        R.ToolTipText: t["tooltip_fg"],
        R.Text: t["ink"],
        R.Button: t["control_bg"],
        R.ButtonText: t["ink"],
        R.BrightText: "#FFFFFF",
        R.Highlight: t["accent"],
        R.HighlightedText: t["accent_ink"],
        R.PlaceholderText: t["muted_light"],
        R.Link: t["accent"],
        R.LinkVisited: t["accent_deep"],
    }
    for role, color in colors.items():
        pal.setColor(role, QColor(color))
    for role in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(G.Disabled, role, QColor(t["disabled_fg"]))
    return pal


def apply_theme(app, mode: str = "light", *, background_visibility: float = 0.0) -> str:
    """安装主题：Fusion + 微软雅黑 + 显式调色板 + 蓝色信号工业风 QSS。切换时重建自定义层。"""
    mode = mode if mode in THEMES else "light"
    v = max(0.0, min(1.0, float(background_visibility or 0.0)))
    app.setProperty("dslb_theme", mode)
    app.setProperty("dslb_bg_visibility", v)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setPalette(build_palette(mode))
    app.setStyleSheet(build_qss(mode, background_visibility=v))
    return mode
