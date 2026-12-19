"""Native exam dashboard: exact local charts, optional explicitly confirmed API advice."""
from __future__ import annotations
import base64
from copy import deepcopy
from datetime import date, timedelta
from html import escape
import json
from PySide6.QtCore import Qt, QAbstractTableModel, QModelIndex, QRectF, Signal, QSignalBlocker, QItemSelectionModel, QIODevice, QSaveFile
from PySide6.QtGui import QColor, QPainter, QPixmap, QTextOption
from PySide6.QtWidgets import (QDialog, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QComboBox, QTabWidget, QTableView, QPlainTextEdit, QFileDialog,
    QMessageBox, QCheckBox, QScrollArea, QDialogButtonBox, QInputDialog, QBoxLayout,
    QFrame, QLineEdit, QMenu, QSizePolicy, QTextEdit)
from ..desktop_exam_data import (read_xlsx, analyse, local_student_advice, ExamStore, ExamError, digest)
from ..desktop_exam_mapping_profiles import ExamMappingProfileStore
from ..desktop_exam_ai import load_paper, model_payload, generate_advice, advice_text
from ..desktop_exam_report import number, percent, brief, html_report, student_status
from .exam_import_dialog import ExamImportDialog
from . import exam_followup_panel
from ..desktop_exam_followup import create_followup
from ..desktop_student_roster import attach_roster, set_exam_status, empty_roster_exam
from ..desktop_student_roster_identity_actions import bind_exam_identity, unbind_exam_identity, undo_identity_action
from .student_roster_dialog import StudentRosterDialog, ExamRosterBindingDialog, ExamAttendanceDialog, ExamIdentityActionDialog


def _save_export(path, content):
    """Publish only a complete document, keeping any existing file on failure."""
    target = QSaveFile(str(path))
    target.setDirectWriteFallback(False)
    if not target.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(target.errorString())
    if target.write(content) != len(content):
        target.cancelWriting()
        raise OSError("Incomplete export")
    if not target.commit():
        raise OSError(target.errorString())


class ExamTable(QAbstractTableModel):
    def __init__(self, headers, rows, rates=None, parent=None):
        super().__init__(parent);self.headers=headers;self.rows=rows;self.rates=rates or {}
    def rowCount(self, parent=QModelIndex()):return 0 if parent.isValid() else len(self.rows)
    def columnCount(self, parent=QModelIndex()):return 0 if parent.isValid() else len(self.headers)
    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role==Qt.ItemDataRole.DisplayRole:
            return self.headers[section] if orientation==Qt.Orientation.Horizontal else str(section+1)
    def data(self,index,role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():return None
        if role in (Qt.ItemDataRole.DisplayRole,Qt.ItemDataRole.ToolTipRole):
            value = str(self.rows[index.row()][index.column()])
            return f'<p>{escape(value)}</p>' if role == Qt.ItemDataRole.ToolTipRole else value
        if role==Qt.ItemDataRole.BackgroundRole and (index.row(),index.column()) in self.rates:
            v=self.rates[(index.row(),index.column())]
            if v is None:return QColor('#eef0f2')
            # Sequential tint: labels contain exact score, color is supplementary.
            return QColor.fromRgbF(.94-.36*v,.96-.16*v,.94-.24*v)


class _ExamTableView(QTableView):
    """Keep readable column widths, spreading spare room across the whole table."""
    def __init__(self):
        super().__init__()
        self._widths = []
        self.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.horizontalHeader().setStyleSheet('QHeaderView::section { padding: 7px 4px; }')
        self.verticalHeader().hide()
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)

    def fit_columns(self):
        self.verticalHeader().setDefaultSectionSize(max(30, self.fontMetrics().height() + 10))
        self.resizeColumnsToContents()
        self._widths = [min(340, max(58, self.columnWidth(i) + 8)) for i in range(self.model().columnCount())]
        self._spread()

    def _spread(self):
        if not self._widths:
            return
        extra = max(0, self.viewport().width() - sum(self._widths)) // len(self._widths)
        for i, width in enumerate(self._widths):
            self.setColumnWidth(i, width + extra)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._spread()


class BarChart(QWidget):
    """Native painter uses current UI font. Never execute generated HTML or JavaScript."""
    def __init__(self,title,rows=(),ceiling=100,unit='',parent=None):
        super().__init__(parent);self.title=title;self.rows=list(rows);self.ceiling=ceiling;self.unit=unit
        self.setMinimumHeight(120)
    def set_rows(self,rows,ceiling=100,unit=''):
        self.rows=list(rows);self.ceiling=ceiling;self.unit=unit
        self.setMinimumHeight(max(120,58+len(self.rows)*32));self.update()
    def paintEvent(self,event):
        p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),QColor('white'));p.setPen(QColor('#263c32'))
        font=p.font();font.setBold(True);p.setFont(font)
        p.drawText(QRectF(10,2,self.width()-20,42),Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter,self.title)
        font.setBold(False);p.setFont(font)
        if not self.rows:
            p.drawText(QRectF(12,45,self.width()-24,50),Qt.TextFlag.TextWordWrap,'暂无可计算数据；请核对成绩与题目映射。');p.end();return
        fm=p.fontMetrics()
        left = min(200, max(84, int(self.width() * .27)))
        right = max(fm.horizontalAdvance(number(v, self.unit)) for _, v in self.rows) + 16
        span = max(1, self.width() - left - right)
        for i,(label,value) in enumerate(self.rows):
            y=45+i*32
            p.setPen(QColor('#263c32'));p.drawText(QRectF(8,y,left-12,24),Qt.AlignmentFlag.AlignVCenter,
                fm.elidedText(str(label),Qt.TextElideMode.ElideRight,left-12))
            p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor('#edf3ef'));p.drawRoundedRect(QRectF(left,y,span,23),4,4)
            if value is not None:
                p.setBrush(QColor('#3c806c'));p.drawRoundedRect(QRectF(left,y,span*max(0,value)/max(1,self.ceiling),23),4,4)
            p.setPen(QColor('#263c32'));p.drawText(QRectF(left+span+8,y,right-8,24),Qt.AlignmentFlag.AlignVCenter,number(value,self.unit))
        p.end()


def scroll_widget(widget):
    s=QScrollArea();s.setWidgetResizable(True);s.setWidget(widget);return s


class _ExamMessage(QTextEdit):
    """Keep long filenames and status messages readable without widening the page."""
    def __init__(self, text):
        super().__init__()
        self.setAcceptRichText(False)
        self.setPlainText(text)
        self.setReadOnly(True)
        self.setTabChangesFocus(True)
        # Long workbook identifiers have no word breaks. Wrap inside the
        # visible viewport even when Fusion adds a vertical scrollbar.
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet('QTextEdit { padding: 0; border: 0; background: transparent; '
                           'font-size: 10pt; color: #526872; }')
        self.document().setDocumentMargin(1)
        self.setFixedHeight(44)

    def setText(self, text):
        self.setPlainText(text)

    def text(self):
        return self.toPlainText()


def _action_menu(label, buttons):
    """Use the existing actions and their availability, including busy/roster checks."""
    toggle = QPushButton(label)
    toggle.setObjectName('QuietButton')
    toggle.setAutoDefault(False)
    menu = QMenu(toggle)
    # The workbench's generic QWidget background is transparent.
    menu.setStyleSheet(
        'QMenu { background: white; border: 1px solid #d7e2e6; padding: 4px; }'
        'QMenu::item { padding: 7px 12px; }'
        'QMenu::item:selected { background: #e1f3f0; color: #09574f; }'
        'QMenu::item:disabled { color: #697b83; }'
    )
    toggle.setMenu(menu)
    for button in buttons:
        action = menu.addAction(button.text())
        action.triggered.connect(button.click)

    def refresh():
        for action, button in zip(menu.actions(), buttons, strict=True):
            action.setEnabled(button.isEnabled())

    menu.aboutToShow.connect(refresh)
    return toggle


class _TableSearch(QWidget):
    """Hide rows in the view only. Score and roster dialogs use the original row index."""
    filtered = Signal()

    def __init__(self, view, hint, unit):
        super().__init__()
        self.view = view
        self.unit = unit
        self._keys = []
        self.input = QLineEdit()
        self.input.setMinimumWidth(100)
        self.input.setPlaceholderText(hint)
        self.input.setAccessibleName('本地检索' + hint)
        self.input.setClearButtonEnabled(True)
        self.input.setToolTip('仅筛选此表，统计和导出仍按班级范围。按回车定位第一条匹配记录。')
        self.count = QLabel()
        self.count.setObjectName('DeskMeta')
        self.count.setWordWrap(True)
        self.count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        outer.addLayout(row, 1)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.input, 1)
        row.addWidget(self.count)
        self.input.textChanged.connect(self.apply)
        self.input.returnPressed.connect(self.focus_match)
        self.set_keys([])

    def set_keys(self, rows):
        self._keys = [' '.join(map(str, fields)).casefold() for fields in rows]
        self.input.setEnabled(bool(self._keys))
        self.apply()

    def apply(self):
        terms = self.input.text().casefold().split()
        count = 0
        for i, key in enumerate(self._keys):
            visible = all(word in key for word in terms)
            if self.view.isRowHidden(i) == visible:
                self.view.setRowHidden(i, not visible)
            count += int(visible)
        current = self.view.currentIndex()
        selection = self.view.selectionModel()
        if selection and any(self.view.isRowHidden(i.row()) for i in selection.selectedRows()):
            self.view.clearSelection()
        if current.isValid() and self.view.isRowHidden(current.row()):
            remaining = selection.selectedRows()
            if remaining:
                selection.setCurrentIndex(remaining[0], QItemSelectionModel.SelectionFlag.NoUpdate)
            else:
                selection.clear()
        self.count.setText(f'{count} / {len(self._keys)} {self.unit}' if count or not terms else '无匹配')
        self.filtered.emit()

    def focus_match(self):
        for row in range(len(self._keys)):
            if not self.view.isRowHidden(row):
                self.view.setCurrentIndex(self.view.model().index(row, 0))
                self.view.setFocus()
                return


class _DashboardFollowupPanel(exam_followup_panel.ExamFollowupPanel):
    """Disambiguate identical imported labels without preselecting any targets."""

    def new_task(self):
        question = self.question.currentData()
        exam = self.d.exam
        if not exam or question is None:
            return
        scope = self.d.classes.currentData()
        selected = self.d.selected_student_id()
        options = []
        for row in self.d.report['students']:
            score = row['scores'].get(question)
            if row['absent'] or score is None:
                continue
            label = row['local_label']
            alias = row.get('local_alias')
            if alias and alias != label:
                label = f'{alias}（原标识 {label}）'
            mark = '（表中选中）' if row['id'] == selected else ''
            options.append((row['id'], f"{row['id']}{mark} · {row['class']} · {label} · 本题 {number(score)} 分"))
        if not options:
            self.d.status.setText('当前班级没有本题有效得分，请先核对题目、出勤和成绩。')
            return
        keys = exam_followup_panel.checked_rows('选择本次复练学生（按班级范围，请明确勾选）', options, self)
        if not keys:
            return
        goal, ok = QInputDialog.getText(self, '复练目标', '写出一个可以检查的任务，例如：依据数据写出平衡常数表达式')
        if not ok:
            return
        due, ok = QInputDialog.getText(self, '计划日期', '年-月-日', text=(date.today() + timedelta(days=7)).isoformat())
        if not ok:
            return
        if (self.d.exam is not exam or self.d.classes.currentData() != scope
                or self.question.currentData() != question or not set(keys).issubset(dict(options))):
            self.d.status.setText('成绩、班级范围或题目已变化，请重新选择复练学生。')
            return
        try:
            self.store(create_followup(exam, question, keys, goal, due))
        except ExamError as error:
            self.d.status.setText(error.message_zh)


class _ExamDashboardBase(QDialog):
    preparation_requested=Signal(str)
    def __init__(self,facade,tasks,parent=None):
        super().__init__(parent);self.facade=facade;self.tasks=tasks
        self.store=ExamStore(facade.paths.state_root)
        self.exam=None;self.paper={'text':'','pages':[],'warnings':[]};self.result=None;self.result_scope=None
        self.followups=[];self.pending_handoff=None;self._saved_revision=None
        self.report=None;self._task=None;self._closed=False;self.dirty=False;self._rendering=False
        self.setWindowTitle('考试分析 · 成绩、试卷与讲评')
        self.setMinimumSize(260, 400)
        self.resize(1320, 860)
        if parent is not None and parent.window().isVisible():
            self.resize(self.size().boundedTo(parent.window().size()))
        root=QVBoxLayout(self);root.setContentsMargins(14,12,14,12);root.setSpacing(8)
        title=QLabel('考试数据分析');title.setObjectName('PageTitle');root.addWidget(title)
        self.page_title = title
        sub=QLabel('本地统计 → 逐题核对 → API讲评草稿 → 教师安排复练。数字由本地计算，缺失不记零分。');sub.setWordWrap(True);root.addWidget(sub)
        self.workflow_hint=sub
        title.setToolTip(sub.text())
        toolbar=QWidget();bar=QGridLayout(toolbar);bar.setContentsMargins(0,0,0,0)
        self.import_button=QPushButton('导入成绩Excel');self.history_button=QPushButton('打开历史分析')
        self.template_button=QPushButton('保存Excel示例');self.save_button=QPushButton('保存分析');self.export_button=QPushButton('导出可视化报告')
        for i,b in enumerate((self.import_button,self.history_button,self.template_button,self.save_button,self.export_button)):bar.addWidget(b,i//3,i%3)
        root.addWidget(toolbar);self.toolbar=toolbar;self.toolbar_layout=bar
        self._toolbar_buttons=(self.import_button,self.history_button,self.template_button,self.save_button,self.export_button);self._toolbar_columns=3
        self.roster_button=QPushButton('本地班级名册');self.empty_roster_button=QPushButton('从名册建立待录入考试')
        bar.addWidget(self.roster_button,1,2);bar.addWidget(self.empty_roster_button,2,0)
        self._toolbar_buttons += (self.roster_button,self.empty_roster_button)
        self.more_button = _action_menu('更多', (
            self.history_button, self.save_button, self.template_button,
            self.roster_button, self.empty_roster_button,
        ))
        self.more_button.setParent(toolbar)
        self.more_button.hide()
        roster_available=callable(getattr(facade,'student_roster_store',None))
        self.roster_button.setEnabled(roster_available);self.empty_roster_button.setEnabled(roster_available)
        self.roster_button.clicked.connect(self.open_local_roster);self.empty_roster_button.clicked.connect(self.new_empty_roster_exam)
        self.import_button.clicked.connect(self.import_excel);self.history_button.clicked.connect(self.open_history)
        self.template_button.clicked.connect(self.template);self.save_button.clicked.connect(self.save_current);self.export_button.clicked.connect(self.export)
        filters = QHBoxLayout()
        self.scope_label = QLabel('统计范围')
        filters.addWidget(self.scope_label)
        self.classes = QComboBox()
        self.classes.addItem('全部导入班级', None)
        self.classes.setAccessibleName('统计和导出的班级范围')
        self.classes.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.classes.setMaximumWidth(300)
        filters.addWidget(self.classes, 2)
        self.summary_label = QLabel('尚未导入成绩')
        self.summary_label.setTextFormat(Qt.TextFormat.PlainText)
        self.summary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        filters.addWidget(self.summary_label, 4)
        root.addLayout(filters)
        self.classes.currentIndexChanged.connect(self.render)
        self.page_picker = QComboBox()
        self.page_picker.setAccessibleName('选择考试分析页面')
        root.addWidget(self.page_picker)
        self.tabs=QTabWidget();root.addWidget(self.tabs,1)
        self.tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        overview = QWidget()
        ov = QVBoxLayout(overview)
        self.start_panel = QFrame()
        self.start_panel.setObjectName('HeroCard')
        start = QVBoxLayout(self.start_panel)
        intro = QLabel('从一份成绩表开始')
        intro.setObjectName('StartTitle')
        intro.setWordWrap(True)
        start.addWidget(intro)
        steps = QLabel('导入 .xlsx 后，核对工作表、学生列与满分。只有总分也能看分布。'
                       '逐题分析需要题号与分值，缺失不记零分。')
        steps.setWordWrap(True)
        start.addWidget(steps)
        self.start_history = QPushButton('打开历史分析')
        self.start_example = QPushButton('保存合成 Excel 示例')
        for button, source in ((self.start_history, self.history_button), (self.start_example, self.template_button)):
            button.setObjectName('QuietButton')
            button.clicked.connect(source.click)
            start.addWidget(button)
        ov.addWidget(self.start_panel, 0, Qt.AlignmentFlag.AlignTop)
        cards = QWidget()
        grid = QGridLayout(cards)
        grid.setContentsMargins(0, 0, 0, 0)
        self.kpi_grid = grid
        self.kpis = []
        self.kpi_boxes = []
        for i, label in enumerate(('有效总分 / 统计成员','平均分 / 满分','中位数 / 总体标准差',
                                   '达标人数 / 有效人数','高分人数 / 有效人数','缺考 / 总分缺失或冲突')):
            box = QWidget()
            layout = QVBoxLayout(box)
            layout.setSpacing(3)
            caption = QLabel(label)
            caption.setObjectName('MetricTitle')
            layout.addWidget(caption)
            value = QLabel('—')
            value.setObjectName('CardTitle')
            value.setWordWrap(True)
            layout.addWidget(value)
            box.setStyleSheet('background:#edf3ef;border-radius:6px;')
            grid.addWidget(box, i // 3, i % 3)
            self.kpis.append(value)
            self.kpi_boxes.append(box)
        ov.addWidget(cards)
        self.distribution = BarChart('成绩分布 · 满分百分比分段')
        ov.addWidget(self.distribution)
        self.class_table=_ExamTableView();self.class_table.setMinimumHeight(160);ov.addWidget(self.class_table)
        self.overview_note=QLabel('');self.overview_note.setWordWrap(True);ov.addWidget(self.overview_note)
        self.summary_widgets = (cards, self.distribution, self.class_table, self.overview_note)
        self.overview_scroll = scroll_widget(overview)
        self.tabs.addTab(self.overview_scroll, '总览')
        items = QWidget()
        it = QVBoxLayout(items)
        self.items_table = _ExamTableView()
        self.items_table.setMinimumHeight(204)
        self.item_search = _TableSearch(self.items_table, '题号、知识点、章节', '题')
        it.addWidget(self.item_search)
        self.item_hint = QLabel()
        self.item_hint.setWordWrap(True)
        self.item_hint.setObjectName('DeskMeta')
        it.addWidget(self.item_hint)
        it.addWidget(self.items_table)
        self.item_chart = BarChart('得分率从低到高 · 最多20题')
        it.addWidget(self.item_chart)
        self.knowledge_chart = BarChart('主知识点 · 按有效作答分值加权')
        it.addWidget(self.knowledge_chart)
        it.addStretch()
        self.items_scroll = scroll_widget(items)
        self.tabs.addTab(self.items_scroll, '题目与知识点')
        students = QWidget()
        sv = QVBoxLayout(students)
        self.student_table = _ExamTableView()
        self.student_table.setMinimumHeight(188)
        self.student_search = _TableSearch(self.student_table, '姓名、代号、班级、状态', '行')
        sv.addWidget(self.student_search)
        self.student_search.filtered.connect(self._student_actions)
        self.identity_tools=QWidget();identity_bar=QGridLayout(self.identity_tools);identity_bar.setContentsMargins(0,0,0,0)
        self.attach_roster_button=QPushButton('确认本次班级名册');self.bind_student_button=QPushButton('绑定成绩行与原档案');self.attendance_button=QPushButton('核对学生／整班状态')
        self.identity_history_button=QPushButton('查看身份与状态核对记录')
        self.unbind_student_button=QPushButton('独立解除本行身份');self.undo_identity_button=QPushButton('核对并撤销身份动作')
        self.identity_buttons = (self.attach_roster_button, self.bind_student_button, self.unbind_student_button,
                                 self.undo_identity_button, self.attendance_button, self.identity_history_button)
        for i,button in enumerate(self.identity_buttons):
            identity_bar.addWidget(button,i//2,i%2);button.setAutoDefault(False)
        self.attach_roster_button.clicked.connect(self.attach_local_roster);self.bind_student_button.clicked.connect(self.open_identity_binding);self.attendance_button.clicked.connect(self.open_attendance)
        self.identity_history_button.clicked.connect(self.show_identity_history)
        self.unbind_student_button.clicked.connect(lambda:self.open_identity_action('unbind'))
        self.undo_identity_button.clicked.connect(lambda:self.open_identity_action('undo'))
        self.identity_tools.setParent(students)
        self.identity_tools.hide()
        self.student_table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.student_table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.student_hint = QLabel('只筛选本表，统计和导出仍按班级。选中学生查看复核建议。')
        self.student_hint.setWordWrap(True)
        self.student_hint.setObjectName('DeskMeta')
        sv.addWidget(self.student_hint)
        sv.addWidget(self.student_table, 1)
        self.student_note = QPlainTextEdit()
        self.student_note.setReadOnly(True)
        self.student_note.setFixedHeight(120)
        sv.addWidget(self.student_note)
        self.student_scroll = scroll_widget(students)
        self.tabs.addTab(self.student_scroll, '学生得分与行动')
        ai=QWidget();al=QVBoxLayout(ai)
        paperbar=QHBoxLayout();self.paper_button=QPushButton('添加 / 替换试卷');self.preview_button=QPushButton('查看试卷图');self.clear_paper_button=QPushButton('清除试卷')
        for b in (self.paper_button,self.preview_button,self.clear_paper_button):paperbar.addWidget(b)
        al.addLayout(paperbar)
        self.paper_label = _ExamMessage('可先分析成绩，再添加DOCX / PDF / 图片。')
        al.addWidget(self.paper_label)
        self.paper_text=QPlainTextEdit();self.paper_text.setPlaceholderText('试卷正文与公共材料。可粘贴已核对文字；图片内的公式/结构不凭空转写。')
        self.notes=QPlainTextEdit();self.notes.setPlaceholderText('教学进度、最近已练内容、希望解决的问题。勿填不必要的个人信息。')
        self.paper_inputs = QTabWidget()
        self.paper_inputs.addTab(self.paper_text, '试卷文字（可核对）')
        self.paper_inputs.addTab(self.notes, '教师说明')
        self.paper_inputs.setMinimumHeight(154)
        self.paper_inputs.setMaximumHeight(175)
        al.addWidget(self.paper_inputs)
        row=QHBoxLayout();self.model=QComboBox();self.model.setMinimumWidth(120);self.refresh_models_button=QPushButton('刷新模型')
        row.addWidget(QLabel('API模型'));row.addWidget(self.model,1);row.addWidget(self.refresh_models_button);al.addLayout(row)
        choices=QHBoxLayout();self.send_images=QCheckBox('发送已选试卷图（需视觉能力）');self.send_students=QCheckBox('附匿名逐人成绩（最多100名）')
        choices.addWidget(self.send_images);choices.addWidget(self.send_students);al.addLayout(choices)
        self.ai_button=QPushButton('确认资料并生成讲评建议');self.to_prep_button=QPushButton('带入备课材料')
        actions=QHBoxLayout();actions.addWidget(self.ai_button);actions.addWidget(self.to_prep_button);al.addLayout(actions)
        self.paper_rows = (paperbar, row, choices, actions)
        self.model.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.ai_result=QPlainTextEdit();self.ai_result.setReadOnly(True);al.addWidget(self.ai_result,1)
        self.ai_result.setMinimumHeight(170)
        self.ai_scroll=scroll_widget(ai);self.tabs.addTab(self.ai_scroll,'试卷与API建议')
        problems = QWidget()
        pl = QVBoxLayout(problems)
        self.problem_table = _ExamTableView()
        self.problem_table.setMinimumHeight(176)
        self.problem_search = _TableSearch(self.problem_table, 'Excel 行、字段、问题', '项')
        pl.addWidget(self.problem_search)
        self.problem_hint = QLabel()
        self.problem_hint.setWordWrap(True)
        self.problem_hint.setObjectName('DeskMeta')
        pl.addWidget(self.problem_hint)
        pl.addWidget(self.problem_table, 1)
        self.problem_note = _ExamMessage('')
        self.problem_note.setAccessibleName('数据核对说明与版本状态')
        self.problem_note.setFixedHeight(144)
        pl.addWidget(self.problem_note)
        self.problem_scroll = scroll_widget(problems)
        self.tabs.addTab(self.problem_scroll, '数据核对')
        self.status = _ExamMessage('成绩统计在本机完成。发送试卷或成绩给模型前需另行确认。')
        self.status.setAccessibleName('考试分析状态')
        foot=QHBoxLayout();self.stop_button=QPushButton('停止等待');self.stop_button.setEnabled(False)
        self.close_button=QPushButton('返回工作台');foot.addWidget(self.stop_button);foot.addWidget(self.status,1);foot.addWidget(self.close_button);root.addLayout(foot)
        self.close_button.clicked.connect(self.close);self.stop_button.clicked.connect(self.cancel)
        self.paper_button.clicked.connect(self.add_paper);self.preview_button.clicked.connect(self.view_paper);self.clear_paper_button.clicked.connect(self.clear_paper)
        self.refresh_models_button.clicked.connect(self.refresh_models);self.ai_button.clicked.connect(self.request_ai);self.to_prep_button.clicked.connect(self.to_preparation)
        self.paper_text.textChanged.connect(self.input_changed);self.notes.textChanged.connect(self.input_changed)
        self.tasks.task_finished.connect(self.task_finished)
        if hasattr(self.tasks, 'task_cancelled_detail'):
            self.tasks.task_cancelled_detail.connect(self.task_cancelled)
        self._close_when_finished=False
        self.refresh_models();self.render()
        for button in self.findChildren(QPushButton):button.setAutoDefault(False)
        for button in (self.history_button,self.template_button,self.save_button,self.export_button,
                       self.preview_button,self.clear_paper_button,self.refresh_models_button,self.to_prep_button,self.close_button):
            button.setObjectName('QuietButton')

        self.followup_panel = _DashboardFollowupPanel(self)
        # Keep the panel itself as tab 5 for saved-task navigation.
        followup_content = QWidget()
        followup_content.setLayout(self.followup_panel.layout())
        self.followup_state_row = next(
            row for row in followup_content.findChildren(QHBoxLayout) if row.indexOf(self.followup_panel.record) >= 0
        )
        self.followup_scroll = scroll_widget(followup_content)
        layout = QVBoxLayout(self.followup_panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.followup_scroll)
        for combo in (self.followup_panel.question, self.followup_panel.tasks):
            combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.tabs.addTab(self.followup_panel,'复练与复测')
        self.page_picker.addItems([self.tabs.tabText(i) for i in range(self.tabs.count())])
        self.page_picker.currentIndexChanged.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self.page_picker.setCurrentIndex)

    def open_saved(self, identity, task_id=None):
        bundle=self.store.load(identity)
        self.accept_exam(bundle['exam'],persist=False)
        self.paper=bundle.get('paper',{'text':'','pages':[],'warnings':[]})
        self._rendering=True
        self.paper_text.setPlainText(self.paper.get('text',''));self.notes.setPlainText(bundle.get('notes',''))
        self._rendering=False;self.result=bundle.get('advice');self.result_scope=bundle.get('advice_scope')
        self.followups=bundle.get('followups',[]);self._saved_revision=digest(bundle);self.dirty=False
        target=self.classes.findData(self.result_scope)
        if target>=0:self.classes.setCurrentIndex(target)
        self.render();self.followup_panel.refresh(task_id)
        if task_id:self.tabs.setCurrentWidget(self.followup_panel)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, 'student_actions_button'):
            return
        w, h = event.size().width(), event.size().height()
        compact = w < 720 or h < 620
        narrow = w < 465
        columns = 5 if w >= 1050 else 3
        kpi_columns = 3 if w >= 630 else 2 if w >= 440 else 1
        mode = (compact, narrow, columns, kpi_columns, w < 550, w < 720, h >= 760, w < 360, w < 320)
        if mode == getattr(self, '_layout_mode', None):
            return
        self._layout_mode = mode
        margin = 6 if compact else 14
        self.layout().setContentsMargins(margin, margin, margin, margin)
        self.layout().setSpacing(5 if compact else 8)
        self.page_title.setVisible(not compact)
        self.start_example.setVisible(compact)
        self.start_history.setVisible(compact)
        self.workflow_hint.setVisible(not compact and h >= 760)
        self._toolbar_columns = columns
        for button in (*self._toolbar_buttons, self.more_button):
            self.toolbar_layout.removeWidget(button)
            button.hide()
        buttons = (self.import_button, self.export_button, self.more_button) if compact else self._toolbar_buttons
        self.import_button.setText('导入' if narrow else '导入成绩Excel')
        self.export_button.setText('导出' if narrow else '导出可视化报告')
        for i, button in enumerate(buttons):
            self.toolbar_layout.addWidget(button, i // columns, i % columns)
            button.show()
        self.page_picker.setVisible(w < 720)
        self.tabs.tabBar().setVisible(w >= 720)
        self.summary_label.setVisible(not narrow)
        self.status.setFixedHeight(48 if narrow else 42)
        self.stop_button.setVisible(bool(self._task))
        self.stop_button.setText('停止' if narrow else '停止等待')
        self.close_button.setText('返回' if narrow else '返回工作台')
        for i, box in enumerate(self.kpi_boxes):
            self.kpi_grid.removeWidget(box)
            self.kpi_grid.addWidget(box, i // kpi_columns, i % kpi_columns)
        self.score_tools.setVisible(w >= 720)
        self.student_actions_button.setVisible(w < 720)
        self.student_actions_button.setText('操作' if 320 <= w < 465 else '改分与名册')
        self.student_search.input.setPlaceholderText('学生、状态' if narrow else '姓名、代号、班级、状态')
        self.student_search.layout().setDirection(QBoxLayout.Direction.TopToBottom if w < 320
                                                  else QBoxLayout.Direction.LeftToRight)
        self.paper_inputs.setTabText(0, '试卷文字' if narrow else '试卷文字（可核对）')
        for row in self.paper_rows:
            row.setDirection(QBoxLayout.Direction.TopToBottom if w < 550 else QBoxLayout.Direction.LeftToRight)
        self.send_images.setText('发送试卷图（需视觉能力）' if w < 360 else '发送已选试卷图（需视觉能力）')
        self.send_students.setText('附匿名成绩（最多100名）' if w < 360 else '附匿名逐人成绩（最多100名）')
        self.followup_state_row.setDirection(
            QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        )

    def set_table(self,view,headers,rows,rates=None):
        previous, selection = view.model(), view.selectionModel()
        view.setModel(ExamTable(headers,rows,rates,view))
        if selection:
            selection.deleteLater()
        if previous:
            previous.deleteLater()
        view.fit_columns()
        header = view.horizontalHeader()
        if view is self.student_table:
            header.moveSection(header.visualIndex(3), 1)
            header.moveSection(header.visualIndex(4), 2)
        elif view is self.items_table:
            header.moveSection(header.visualIndex(5), 1)

    def _busy(self,yes):
        for w in (self.toolbar,self.classes,self.paper_button,self.clear_paper_button,self.paper_text,self.notes,self.model,
                  self.refresh_models_button,self.send_images,self.send_students,self.ai_button,self.to_prep_button):w.setEnabled(not yes)
        self.stop_button.setVisible(yes)
        self.stop_button.setEnabled(yes and getattr(self,'_can_cancel',True))
        self._update_actions(yes)
        if hasattr(self,'followup_panel'):self.followup_panel.setEnabled(not yes)

    def run(self,label,fn,callback,*,cancellable=True,external_request=False):
        if self._task:return
        self._can_cancel=cancellable
        self._external_request=external_request
        self._busy(True);self.status.setText(label+'…')
        def success(value):
            if not self._closed:
                try:callback(value)
                except Exception as e:self.status.setText(getattr(e,'message_zh','操作未完成，请核对文件与数据。'))
        def failure(message):
            if not self._closed:self.status.setText(message)
        def operation(report,cancelled):
            if cancellable:return fn(report,cancelled)
            from ..reader_cancellation import publication_guard
            with publication_guard():return fn(report,cancelled)
        self._task=self.tasks.submit_progress(label,operation,on_success=success,on_failure=failure)

    def task_finished(self,identity):
        if identity==self._task:
            self._task=None
            if not self._closed:self._busy(False)
            if self._close_when_finished:
                self._close_when_finished=False
                self.close()

    def task_cancelled(self,identity,_label,message):
        if identity==self._task and not self._closed:
            self.status.setText(message+(' 已发给服务商的调用仍可能计费。' if self._external_request else ''))

    def cancel(self):
        if self._task:
            if not self._can_cancel:
                if self._close_when_finished:self.status.setText('正在保存确认，完成后返回。')
                return
            if self.tasks.cancel(self._task) is False:return
            self.stop_button.setEnabled(False)
            self.status.setText('正在停止本次任务；已有题集与输出保留，等待清理状态…'+
                (' 已发给服务商的调用仍可能计费。' if self._external_request else ''))

    def import_excel(self):
        path,_=QFileDialog.getOpenFileName(self,'选择成绩Excel','','Excel工作簿 (*.xlsx)')
        if not path:return
        if not self.flush_or_discard():return
        self.run('读取成绩Excel',lambda report,cancelled:read_xlsx(path),self.map_excel)

    def map_excel(self,book):
        dialog=ExamImportDialog(book,self,mapping_profiles=ExamMappingProfileStore(self.facade.paths.state_root))
        if dialog.exec()==QDialog.DialogCode.Accepted:self.accept_exam(dialog.exam)
        dialog.deleteLater()

    def accept_exam(self,exam,*,persist=True):
        # S codes can be reused by a different exam.
        self.student_table.clearSelection()
        for search in (self.student_search, self.item_search, self.problem_search):
            with QSignalBlocker(search.input):
                search.input.clear()
        self.followups=[];self.pending_handoff=None;self._saved_revision=None
        if hasattr(self,'followup_panel'):
            self.followup_panel.preview=None;self.followup_panel.approved=False
        self.exam=exam;self.result=None;self.result_scope=None;self.dirty=True
        self._rendering=True;self.paper={'text':'','pages':[],'warnings':[]};self.paper_text.clear();self.notes.clear();self.paper_label.setText('尚未添加试卷；题号与知识点来自成绩导入时的映射。');self._rendering=False
        self.classes.blockSignals(True);self.classes.clear();self.classes.addItem('全部导入班级',None)
        for c in sorted({s['class'] for s in exam['students']}):self.classes.addItem(c,c)
        self.classes.blockSignals(False);self.render()
        if persist and not self.save_current():
            return
        self.status.setText(f"已载入 {len(exam['students'])} 条记录，{len(exam['issues'])} 项需核对。缺失不记零分。")

    def template(self):
        from ..desktop_exam_template import template_bytes
        path,_=QFileDialog.getSaveFileName(self,'保存合成成绩示例','成绩导入示例.xlsx','Excel (*.xlsx)')
        if not path:
            return
        try:
            _save_export(path, template_bytes())
        except OSError:
            self.status.setText('文件未能保存，请选择可写位置。')
            return
        self.status.setText('示例已保存，含合成成绩、题目映射和使用说明。')

    def _update_actions(self, busy):
        ready = self.exam is not None and not busy
        roster = callable(getattr(self.facade, 'student_roster_store', None)) and not busy
        self.identity_tools.setEnabled(ready and roster)
        self.roster_button.setEnabled(roster)
        self.empty_roster_button.setEnabled(roster)
        self.start_panel.setEnabled(not busy)
        if hasattr(self, 'student_actions_button'):
            self.student_actions_button.setEnabled(ready)
            self.identity_menu.setEnabled(ready and roster)
        for button in (self.save_button, self.export_button, self.paper_button, self.ai_button, self.to_prep_button):
            button.setEnabled(ready)

    def render(self):
        self._update_actions(bool(self._task))
        self.start_panel.setVisible(self.exam is None)
        for widget in self.summary_widgets:
            widget.setVisible(self.exam is not None)
        if self.exam is None:
            self.ai_result.setPlainText(advice_text(None));return
        selected = self.selected_student_id()
        self.report=analyse(self.exam,self.classes.currentData());s=self.report['overall'];n=s['n']
        self.summary_label.setText(self.exam['title'])
        self.setWindowTitle('考试分析 · ' + self.exam['title'])
        self.classes.setToolTip('<p>' + escape(self.report['scope']) + '</p>')
        values = [
            f"{n} / {s['enrolled']}", f"{number(s['mean'])} / {number(self.exam['maximum'])}",
            f"{number(s['median'])} / {number(s['sd'])}",
            f"{s['pass_n']} / {n} · {percent(s['pass_rate'])}" if n else '—',
            f"{s['high_n']} / {n} · {percent(s['high_rate'])}" if n else '—',
            f"{s['absent']} / {s['unavailable']}",
        ]
        for label, value in zip(self.kpis, values, strict=True):
            label.setText(value)
        self.distribution.set_rows([(r['label'],r['n']) for r in self.report['distribution']] if n else [],max((r['n'] for r in self.report['distribution']),default=1),'人')
        self.set_table(self.class_table,['班级','有效总分人数','均分','中位数','最低分','最高分'],[(c['class'],c['n'],number(c['mean']),number(c['median']),number(c['min']),number(c['max'])) for c in self.report['classes']])
        self.overview_note.setText(
            f"应到 {s['expected']} 人，实到 {s['present']} 人，缺考 {s['absent']} 人，"
            f"免考 {s['exempt']} 人，未录入 {s['not_entered']} 人。未绑定导入行 {s['unbound']} 条。\n"
            f"自定达标线 {number(self.exam['pass_score'])} 分，高分线 {number(self.exam['excellent_score'])} 分。"
            "分布区间左闭右开，最后一区间含满分。\n"
            "均分、达标率和高分率只计有效总分。总分缺失或冲突含未录入，已评分的小题仍按题统计。"
            "附名册后未绑定的导入行保留原分数，暂不参与统计。单次数据不能证明已进步。"
        )
        qs = self.report['items']
        ordered = sorted((q for q in qs if q['rate'] is not None), key=lambda q: q['rate'])
        self.item_chart.set_rows([(q['question'], q['rate'] * 100) for q in ordered[:20]], 100, '%')
        self.item_hint.setText(
            '只筛选明细表，图表和导出仍按班级。每题单独计算有效人数，缺失不含缺考和免考。'
            if qs else '没有逐题映射，不能从总分推断逐题表现。'
        )
        self.items_table.setVisible(bool(qs))
        self.item_chart.setVisible(bool(ordered))
        self.set_table(
            self.items_table, ['题号', '满分', '有效人数', '缺失', '均分', '得分率', '主知识点', '章节'],
            [(q['question'], number(q['max_score']), q['n'], q['missing'], number(q['mean']),
              percent(q['rate']), q['knowledge'] or '待映射', q['chapter'] or '待映射') for q in qs],
        )
        self.item_search.set_keys((q['question'], q['knowledge'] or '待映射', q['chapter'] or '待映射') for q in qs)
        self.knowledge_chart.setVisible(bool(self.report['knowledge']))
        self.knowledge_chart.set_rows([(k['label'], None if k['rate'] is None else k['rate'] * 100)
                                       for k in self.report['knowledge']], 100, '%')
        rows, rates, keys = [], {}, []
        for i, st in enumerate(self.report['students']):
            alias = st.get('local_alias', st['local_label'])
            status = student_status(st)
            keys.append((alias, st['local_label'], st['id'], st['class'], status))
            rows.append([alias, st['id'], st['class'], number(st['total']), status]
                        + [number(st['scores'].get(q['question'])) for q in qs])
            for j, q in enumerate(qs, 5):
                val = st['scores'].get(q['question'])
                rates[(i, j)] = val / q['max_score'] if val is not None else None
        self.set_table(self.student_table, ['学生', '本次代号', '班级', '总分', '状态']
                       + [q['question'] for q in qs], rows, rates)
        self.student_table.selectionModel().selectionChanged.connect(self._student_selection_changed)
        self.student_search.set_keys(keys)
        if selected is not None:
            for i, student in enumerate(self.report['students']):
                if student['id'] == selected and not self.student_table.isRowHidden(i):
                    self.student_table.setCurrentIndex(self.student_table.model().index(i, 0))
                    break
        self.problem_note.setText('\n'.join(self.report['warnings']))
        issues = [(i['row'] if i['row'] is not None else '—', i['field'], i['detail']) for i in self.report['issues']]
        self.problem_hint.setText('只筛选此表，导出保留所选班级的全部核对项。' if issues else
                                  '当前范围没有记录待核对的数据项。')
        self.problem_table.setVisible(bool(issues))
        self.set_table(self.problem_table, ['Excel行', '字段', '需核对内容'], issues)
        self.problem_search.set_keys(issues)
        self.ai_result.setPlainText(advice_text(self.current_result()))
        if hasattr(self,'followup_panel'):self.followup_panel.refresh()

    def _selected_student_index(self):
        table = self.student_table
        selection = table.selectionModel()
        rows = selection.selectedRows(1) if selection else []  # Logical column 1 holds the exam code.
        if len(rows) == 1 and not table.isRowHidden(rows[0].row()):
            return rows[0]
        return QModelIndex()

    def selected_student_id(self):
        return self._selected_student_index().data()

    def _student_selection_changed(self):
        self.select_student(self._selected_student_index())

    def _prepare_student_action(self):
        """Dialogs use currentIndex(), which can differ from the selected row."""
        if not self.exam or self._task:
            return False
        selection = self.student_table.selectionModel()
        index = self._selected_student_index()
        if not index.isValid() and self.student_search.input.text().strip():
            self.status.setText('请先选中匹配的学生，或按回车定位第一条匹配记录。')
            return False
        if selection.currentIndex().row() != index.row():
            # Keep the name in view on narrow screens instead of scrolling to the ID column.
            selection.setCurrentIndex(index.siblingAtColumn(0), QItemSelectionModel.SelectionFlag.NoUpdate)
        return True

    def _student_actions(self):
        selected = self.selected_student_id() is not None
        filtered = bool(self.student_search.input.text().strip())
        if hasattr(self, 'correct_button'):
            for button in (self.correct_button, self.bind_student_button, self.unbind_student_button,
                           self.undo_identity_button):
                button.setEnabled(selected or not filtered)
        if not selected:
            self.student_note.setPlainText(
                '请选中匹配的学生再核对成绩或身份。按回车可定位第一条匹配记录。' if filtered else
                '选中学生查看复核提示。— 表示无有效得分，0 表示明确的零分。S 代号仅本次有效。'
            )

    def select_student(self, index):
        self._student_actions()
        if (self.report and index.isValid() and index.model() is self.student_table.model()
                and not self.student_table.isRowHidden(index.row())):
            student = self.report['students'][index.row()]
            binding = student.get('identity_binding') or {}
            detail = (f"本地成员：{binding['member_id']}；原档案：{binding.get('profile_student_id') or '未绑定'}；"
                      f"原作答：{binding.get('submission_id') or '未关联'}" if binding else '尚未明确绑定本地名册与原档案。')
            original = next(r for r in self.exam['students'] if r['id'] == student['id'])
            self.student_note.setPlainText(
                f"{student.get('local_alias', student['local_label'])} · {student['id']} · {student_status(student)}"
                f" · 总分 {number(student['total'])}\n{local_student_advice(student, self.report)}\n"
                f"原导入标识：{original['local_label']}；本机记录总分：{number(original['total'])}\n{detail}"
            )


    def open_local_roster(self):
        if self._task:return
        try:
            dialog=StudentRosterDialog(self.facade,self);dialog.exec();dialog.deleteLater()
            self.status.setText('本地名册仅用于教师识别；已保存考试快照与旧绑定不会自动替换。')
        except Exception as error:self.status.setText(getattr(error,'message_zh','本地名册暂时无法读取。'))

    def _choose_roster(self):
        rosters=self.facade.student_roster_store().entries()
        if not rosters:raise ExamError('请先在“本地班级名册”创建成员、明确绑定匿名档案并保存。')
        choices=[f"{r['label']} · {len(r['members'])}人 · {r['id'][:8]}" for r in rosters]
        value,ok=QInputDialog.getItem(self,'明确选择本地名册','本次采用的名册（不按班级名匹配）',choices,0,False)
        return rosters[choices.index(value)] if ok else None

    def attach_local_roster(self):
        if not self.exam or self._task:return
        try:
            expected=digest(self.bundle());roster=self._choose_roster()
            if roster is None:return
            choices=sorted({s['class'] for s in self.exam['students']})
            exam_class,ok=QInputDialog.getItem(self,'确认名册对应范围','明确选择本次Excel班级',choices,0,False)
            if not ok:return
            reason,ok=QInputDialog.getText(self,'确认本次名册','核对名册版本与本次考试班级的依据')
            if not ok:return
            proposed=attach_roster(self.exam,roster,exam_class=exam_class,reason=reason)
            self.commit_identity_change(proposed,expected=expected)
        except Exception as error:self.status.setText(getattr(error,'message_zh','名册未附入考试，请核对当前输入。'))

    def new_empty_roster_exam(self):
        if self._task or not self.flush_or_discard():return
        try:
            roster=self._choose_roster()
            if roster is None:return
            dialog=QDialog(self);dialog.setWindowTitle('建立整班待录入考试');box=QVBoxLayout(dialog)
            from PySide6.QtWidgets import QFormLayout,QLineEdit,QDoubleSpinBox
            form=QFormLayout();title=QLineEdit();maximum=QDoubleSpinBox();passed=QDoubleSpinBox();high=QDoubleSpinBox();reason=QLineEdit()
            for widget,value in ((maximum,100),(passed,60),(high,85)):widget.setRange(0,10000);widget.setValue(value)
            for label,widget in [('考试名称',title),('试卷满分',maximum),('自定达标线',passed),('自定高分线',high),('确认名册依据',reason)]:form.addRow(label,widget)
            box.addLayout(form);message=QLabel('全班初始为未录入；尚无Excel来源或成绩，不记零分。');message.setWordWrap(True);box.addWidget(message)
            buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel);box.addWidget(buttons);buttons.rejected.connect(dialog.reject)
            buttons.button(QDialogButtonBox.StandardButton.Save).setText('建立并保存本次考试');buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
            def create():
                try:
                    exam=empty_roster_exam(roster,title=title.text(),maximum=maximum.value(),pass_score=passed.value(),excellent_score=high.value(),reason=reason.text())
                    bundle={'exam':exam,'paper':{'text':'','pages':[],'warnings':[]},'notes':'','advice':None,'advice_scope':None,'followups':[],'advice_history':[]}
                    self.store.save(bundle,expected_revision=None);self.open_saved(exam['id']);dialog.accept()
                except ExamError as error:message.setText(error.message_zh)
            buttons.accepted.connect(create);self._empty_roster_dialog=dialog;dialog.open()
        except Exception as error:self.status.setText(getattr(error,'message_zh','待录入考试未能创建。'))

    def open_identity_binding(self):
        if not self._prepare_student_action():
            return
        try:
            if not self.exam.get('roster_snapshots'):raise ExamError('请先明确确认本次班级名册。')
            self.check_disk_current();self._identity_dialog=ExamRosterBindingDialog(self);self._identity_dialog.open()
        except ExamError as error:self.status.setText(error.message_zh)

    def open_attendance(self):
        if not self.exam or self._task:return
        try:self.check_disk_current();self._attendance_dialog=ExamAttendanceDialog(self);self._attendance_dialog.open()
        except ExamError as error:self.status.setText(error.message_zh)

    def open_identity_action(self,mode):
        if not self._prepare_student_action():
            return
        try:
            self.check_disk_current();self._identity_action_dialog=ExamIdentityActionDialog(self,mode);self._identity_action_dialog.open()
        except ExamError as error:self.status.setText(error.message_zh)

    def show_identity_history(self):
        if not self.exam:return
        dialog=QDialog(self);dialog.setWindowTitle('本机身份与状态核对记录');dialog.resize(760,560)
        box=QVBoxLayout(dialog);notice=QLabel('包含本机身份信息，仅供教师追溯；不是匿名导出。原Excel、原分数与历史复测不改写。');notice.setWordWrap(True);box.addWidget(notice)
        view=QPlainTextEdit();view.setReadOnly(True)
        view.setPlainText(json.dumps({'roster_snapshots':self.exam.get('roster_snapshots',[]),'identity_history':self.exam.get('identity_history',[])},ensure_ascii=False,indent=2))
        box.addWidget(view,1);close=QPushButton('返回');close.clicked.connect(dialog.accept);box.addWidget(close)
        self._identity_history_dialog=dialog;dialog.open()

    def commit_identity_change(self, proposed, *, expected):
        if not self.exam or self._task or self._closed:raise ExamError('当前窗口不能修改学生身份或状态。')
        if digest(self.bundle())!=expected:raise ExamError('确认期间考试数据已变化，请重新读取后核对；输入未写入。')
        self.check_disk_current();bundle=self.bundle();bundle['exam']=proposed
        self.store.save(bundle,expected_revision=self._saved_revision)
        self.exam=proposed;self._saved_revision=digest(bundle);self.dirty=False
        if hasattr(self,'followup_panel'):self.followup_panel.preview=None;self.followup_panel.approved=False
        self.render();self.status.setText('身份／状态核对已保存，原分数与历史复测保留；旧建议和受影响复练须按新依据核对。')

    def apply_identity_binding(self, student_id, member_id, submission_id, reason, *, expected):
        proposed=bind_exam_identity(self.exam,student_id,member_id,store=self.facade.student_roster_store(),submission_id=submission_id,reason=reason)
        self.commit_identity_change(proposed,expected=expected)

    def apply_identity_unbinding(self,student_id,reason,*,expected,expected_binding_sha256):
        proposed=unbind_exam_identity(self.exam,student_id,expected_binding_sha256=expected_binding_sha256,reason=reason,store=self.facade.student_roster_store())
        self.commit_identity_change(proposed,expected=expected)

    def apply_identity_undo(self,action_id,reason,*,expected,expected_action_sha256,expected_binding_sha256):
        proposed=undo_identity_action(self.exam,action_id,expected_action_sha256=expected_action_sha256,
            expected_binding_sha256=expected_binding_sha256,reason=reason,store=self.facade.student_roster_store())
        self.commit_identity_change(proposed,expected=expected)

    def apply_attendance_status(self, target, status, reason, *, expected):
        rows=[target] if target is not None else [r['id'] for r in self.report['students'] if r.get('identity_binding')]
        if not rows:raise ExamError('当前范围没有已确认的名册成员，请先附名册并核对。')
        proposed=self.exam
        for identity in rows:proposed=set_exam_status(proposed,identity,status,reason=reason)
        self.commit_identity_change(proposed,expected=expected)

    def input_changed(self):
        if self._rendering:return
        self.paper['text']=self.paper_text.toPlainText();self.result=None;self.dirty=True
        self.ai_result.setPlainText(advice_text(None))

    def current_result(self):
        return self.result if self.result_scope==self.classes.currentData() else None

    def add_paper(self):
        path,_=QFileDialog.getOpenFileName(self,'选择完整试卷或相关完整主题','','试卷 (*.docx *.pdf *.png *.jpg *.jpeg *.bmp)')
        if path:self.run('读取试卷',lambda report,cancelled:load_paper(path),self.accept_paper)

    def accept_paper(self,paper):
        self.paper=paper;self._rendering=True;self.paper_text.setPlainText(paper['text']);self._rendering=False
        self.paper_label.setText(paper['name']+f" · {len(paper['pages'])}幅图；文字/图片可先查看。")
        self.result=None;self.dirty=True;self.ai_result.setPlainText(advice_text(None));self.status.setText('\n'.join(paper['warnings']) or '试卷文字已读取，原文件不改写。')

    def clear_paper(self):
        self.paper={'text':'','pages':[],'warnings':[]};self.paper_text.clear();self.paper_label.setText('试卷已清除，成绩保留。');self.dirty=True

    def view_paper(self):
        pages=self.paper.get('pages',[])
        if not pages:self.status.setText('没有可查看的试卷图片；DOCX正文可在文字框核对。');return
        d=QDialog(self);d.setWindowTitle('试卷图片 · 发送前核对隐私及公式');d.resize(950,760);layout=QVBoxLayout(d)
        picker=QComboBox();layout.addWidget(picker);label=QLabel();label.setAlignment(Qt.AlignmentFlag.AlignTop|Qt.AlignmentFlag.AlignHCenter)
        sc=QScrollArea();sc.setWidget(label);layout.addWidget(sc,1)
        for p in pages:picker.addItem(p['label'])
        def show(i):
            pix=QPixmap();pix.loadFromData(base64.b64decode(pages[i]['data']));label.setPixmap(pix);label.resize(pix.size())
        picker.currentIndexChanged.connect(show);show(0)
        close=QPushButton('返回');close.clicked.connect(d.accept);layout.addWidget(close);d.exec();d.deleteLater()

    def refresh_models(self):
        self.model.clear()
        try:
            for p in self.facade.list_provider_profiles():
                if p.key_saved and 'text' in p.capabilities:self.model.addItem(p.provider_name+' / '+p.model_id,p)
        except Exception:pass
        if not self.model.count():self.model.addItem('先在工作台设置中配置API',None)

    def request_ai(self):
        if not self.exam or self._task:return
        try:
            self.check_disk_current(); self.render()
        except ExamError as error:self.status.setText(error.message_zh);return
        request_stamp=self.advice_input_stamp(); expected_disk=self._saved_revision
        profile=self.model.currentData()
        if profile is None:self.status.setText('请先在工作台“设置”保存API连接，再点击刷新模型。');return
        try:
            payload=model_payload(self.report,self.paper,self.notes.toPlainText(),self.send_students.isChecked())
            pages=deepcopy(self.paper.get('pages',[])) if self.send_images.isChecked() else []
            if self.send_images.isChecked() and not pages:raise ExamError('没有试卷图片可发送，请先添加试卷，或取消发图。')
        except ExamError as e:self.status.setText(e.message_zh);return
        d=QDialog(self);d.setWindowTitle('确认发送给API的资料');d.resize(800,670);box=QVBoxLayout(d)
        msg=QLabel(f"接收方：{profile.provider_name} / {profile.model_id}\n本次发送匿名成绩汇总、教师已确认的题目映射/试卷文字/说明，及{len(pages)}幅试卷图。"
                   f"\n匿名逐人成绩：{len(payload['students'])}名；不发送Excel文件、姓名、班级名称或学号列。"
                   '\n自由文字和图片内的个人信息不会自动擦除，请先核对。API可能收费；结果仅为讲评草稿，不是成绩判定。')
        msg.setWordWrap(True);box.addWidget(msg)
        preview=QPlainTextEdit();preview.setReadOnly(True);preview.setPlainText(json.dumps(payload,ensure_ascii=False,indent=2)+'\n试卷图：\n'+'\n'.join(p['label'] for p in pages));box.addWidget(preview,1)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel);buttons.button(QDialogButtonBox.StandardButton.Ok).setText('确认发送并生成')
        buttons.accepted.connect(d.accept);buttons.rejected.connect(d.reject);box.addWidget(buttons)
        accepted=d.exec()==QDialog.DialogCode.Accepted;d.deleteLater()
        if not accepted:return
        scope=self.classes.currentData()
        if request_stamp!=self.advice_input_stamp():
            self.status.setText('确认期间资料已变化，请重新核对发送内容。');return
        def done(result):
            self.accept_advice_result(result,scope,request_stamp,expected_disk)
        self.run('API生成讲评草稿',lambda report,cancelled:generate_advice(self.facade,profile.profile_id,profile.revision,payload,pages,confirmed=True,cancelled=cancelled,transport=getattr(self.facade,"_exam_transport",None)),done,external_request=True)

    def bundle(self):
        return {'exam':self.exam,'paper':self.paper,'notes':self.notes.toPlainText(),'advice':self.result,'advice_scope':self.result_scope,'followups':deepcopy(self.followups)}

    def save_current(self):
        if not self.exam:return True
        try:
            bundle=self.bundle();self.store.save(bundle,expected_revision=self._saved_revision);self._saved_revision=digest(bundle);self.dirty=False;self.status.setText('已保存本机分析快照；原Excel/试卷不变，未调用API。');return True
        except ExamError as e:self.status.setText(e.message_zh);return False

    def open_history(self):
        if not self.flush_or_discard():return
        entries=self.store.entries()
        if not entries:self.status.setText('尚无已保存的考试分析。');return
        choices=[f'{i+1}. {title}' for i,(_,title) in enumerate(entries)]
        value,ok=QInputDialog.getItem(self,'打开历史考试分析','已保存记录',choices,0,False)
        if not ok:return
        try:
            b=self.store.load(entries[choices.index(value)][0]);self.accept_exam(b['exam'],persist=False)
            self.paper=b.get('paper',{'text':'','pages':[],'warnings':[]});self._rendering=True
            self.paper_text.setPlainText(self.paper.get('text',''));self.notes.setPlainText(b.get('notes',''));self._rendering=False
            self.result=b.get('advice');self.result_scope=b.get('advice_scope');self.followups=b.get('followups',[]);self._saved_revision=digest(b);self.dirty=False
            target=self.classes.findData(self.result_scope)
            if target>=0:self.classes.setCurrentIndex(target)
            self.paper_label.setText(self.paper.get('name','未附试卷'));self.render()
        except ExamError as e:self.status.setText(e.message_zh)

    def to_preparation(self):
        if self.report:self.preparation_requested.emit(brief(self.report)+'\n\n'+advice_text(self.current_result()));self.status.setText('已请求追加讲评材料；未自动生成教案/PPT，请到备课页核对并保存。')

    def flush_or_discard(self):
        if not self.dirty or not self.exam:return True
        answer=QMessageBox.question(self,'保存当前考试分析','保存当前试卷说明与分析结果后再继续？',QMessageBox.StandardButton.Save|QMessageBox.StandardButton.Discard|QMessageBox.StandardButton.Cancel,QMessageBox.StandardButton.Save)
        if answer==QMessageBox.StandardButton.Cancel:return False
        return self.save_current() if answer==QMessageBox.StandardButton.Save else True

    def reject(self):
        self.close()

    def closeEvent(self,event):
        if self._task:
            self._close_when_finished=True;self.cancel();event.ignore();return
        if not self.flush_or_discard():event.ignore();return
        self._closed=True;event.accept()


from .exam_revision_ui import ExamRevisionMixin


class ExamDashboard(ExamRevisionMixin, _ExamDashboardBase):
    """Existing exam dashboard with explicit local evidence-version support."""

    def __init__(self, facade, tasks, parent=None):
        super().__init__(facade, tasks, parent)
        # Reuse the revision mixin's real buttons and callbacks at every size.
        self.identity_menu = _action_menu('名册与状态', self.identity_buttons)
        self.score_tools.layout().addWidget(self.identity_menu)
        self.student_actions_button = _action_menu(
            '改分与名册',
            (self.correct_button, self.recalculate_button, self.revision_history_button, *self.identity_buttons),
        )
        self.student_search.layout().addWidget(self.student_actions_button)
        self._update_actions(False)

    def open_score_correction(self):
        if self._prepare_student_action():
            super().open_score_correction()

    def _export_basis(self):
        return digest((self.classes.currentData(), self.exam, self.followups, self.current_result(),
                       self.freshness_text()))

    def export(self):
        """Use one identity mapping for the report, current advice and class-scoped retests."""
        if not self.report or self._task or self._closed:
            return
        self.render()
        basis = self._export_basis()
        path, _ = QFileDialog.getSaveFileName(self, '导出离线可视化报告', '考试分析.html', 'HTML报告 (*.html)')
        if not path:
            return
        answer = QMessageBox.question(
            self, '学生标识', '导出中保留本机学生和班级标识吗？选择“否”则使用临时代号。自由文字仍需自行核对。',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.No,
        )
        if answer not in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No):
            return
        # File selection and the identity prompt each run a nested Qt event loop.
        # Do not apply a teacher's choice to a different class or result revision.
        if self._closed or self._task or not self.exam or basis != self._export_basis():
            self.status.setText('导出期间考试范围或数据已变化，请核对后重新导出。原文件未修改。')
            return
        try:
            html = html_report(
                self.report, self.current_result(), include_names=answer == QMessageBox.StandardButton.Yes,
                exam=self.exam, followups=self.followups, version_note=self.freshness_text(),
            )
            _save_export(path, html.encode('utf-8'))
            self.status.setText('已导出当前统计、版本状态和范围内的复测记录。过期建议未带入，分享前请核对自由文字。')
        except OSError:
            self.status.setText('导出未成功，请选择可写目录。')
