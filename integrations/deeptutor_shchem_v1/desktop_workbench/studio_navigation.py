"""Quick commands, native vector icons and task-oriented in-app help."""
import unicodedata

from PySide6.QtCore import QByteArray, QEvent, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout
from ..desktop_studio import TEMPLATES
from .components import section_title
from .teacher_help import TeacherHelpDialog

HelpDialog = TeacherHelpDialog

COMMANDS = (
    ("exam-analysis", "考试分析", "Excel成绩 / 试卷 / 可视化 / 班级讲评 / 月考后先讲什么"),
    ("home", "首页", "最近备课 / 继续编辑 / 选题篮"), ("library", "题库", "教材 / 知识点 / 原题 / 跨来源找题"),
    ("paper", "组卷", "题篮 / 学生版 / 教师版 / 出一份练习卷 / 打印"),
    ("student", "学生分析", "作答 / 诊断 / 练习 / 复核作业 / 批改 / 复练 / 改分"),
    ("preparation", "备课", "PPT / 教案 / 学习单 / 明天讲一节新课"),
    ("textbooks", "教材", "五册速查 / 教材速查 / 原书 / 印刷页 / PDF 页 / 章节 / 知识摘要 / 图表 / 实验 / 从教材选参考"),
    ("templates", "教学模板", "场景 / 收藏 / 学习路径"),
    ("classroom", "课堂工具", '倒计时 / 点名 / 分组 / 动态平衡 / 随堂反馈'),
    ("backup", "备份与恢复", "备课作品 / 独立目录恢复 / 补回原图"),
    ("mywork", "我的备课", "草稿 / 历史 / 归档 / 回收站 / 找回作品 / 交付"),
    ("import", "导入资料", "Word / PDF / 图片"), ("settings", "模型设置", "API / 能力 / 预算"),
    ("environment", "本机检查", "版本 / 依赖 / 图标 / Office / 无网络检查"),
    ("progress", "题库进度", "标签 / 材料缺口"),
    ("help", "使用帮助", "教师使用手册 / 入门 / 快捷键 / 操作清单"),
) + tuple(("template:" + item.key, item.title, "教学模板 · " + " / ".join(item.tags)) for item in TEMPLATES)

ICON_PATHS = {
    "back": '<path d="M14.5 5 7.5 12l7 7"/>',
    "forward": '<path d="m9.5 5 7 7-7 7"/>',
    "brand": '<path d="M9 3h6m-5 0v6L4 19q-.8 2 2 2h12q2.8 0 2-2L14 9V3M7.5 13h9"/><circle cx="10" cy="17" r=".6"/><circle cx="14.5" cy="18" r=".5"/><path d="M18 4h4m-2-2v4"/>',
    "search": '<circle cx="10.5" cy="10.5" r="7"/><path d="m16 16 5 5"/>',
    "import": '<path d="M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.7 2.7 0 1 1 4 2.3c-1.5.9-1.5 1-1.5 2.4M12 17h.01"/>',
    "backup": '<path d="M3 10a9 9 0 1 1 2 8M3 4v6h6M12 7v5l3 2"/>',
    "exam-analysis": '<path d="M4 4v16h17M8 16v-4m5 4V6m5 10V9"/>',
    "refresh": '<path d="M4 11a8 8 0 1 1 2 6M4 5v6h6"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "draft": '<path d="M14 3H5v18h14v-8M9 15l.8-3L18 4a2 2 0 0 1 2.8 2.8L12.5 15zM8 7h4"/>',
    "basket": '<path d="M3 9h18l-2 11H5zM7 9l4-6m6 6-4-6M9 13v3m6-3v3"/>',
    "home": '<path d="M3 11 12 3l9 8M6 10v11h12V10M10 21v-7h4v7"/>',
    "library": '<rect x="4" y="3" width="5" height="18" rx="1"/><rect x="10" y="3" width="5" height="18" rx="1"/><path d="m17 4 4 16M5 7h3m3 0h3"/>',
    "paper": '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
    "student": '<circle cx="12" cy="7" r="4"/><path d="M4 21v-3a8 8 0 0 1 16 0v3M8 18h8"/>',
    "preparation": '<path d="M3 4h18v13H3zM8 22l4-5 4 5M8 9h8M8 13h5"/>',
    "textbooks": '<path d="M12 5v16M3 4c4-1 6-1 9 1 3-2 5-2 9-1v16c-4-1-6-1-9 1-3-2-5-2-9-1zM6 8h3m6 0h3"/>',
    "templates": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    "classroom": '<circle cx="12" cy="13" r="8"/><path d="M12 8v5l3 2M9 2h6M12 2v3"/>',
    "mywork": '<path d="M3 6h7l2 3h9v11H3zM3 6V4h7l2 2h7v3"/>',
    "settings": '<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="8" cy="6" r="2" fill="white"/><circle cx="16" cy="12" r="2" fill="white"/><circle cx="10" cy="18" r="2" fill="white"/>',
}


def studio_icon(key, size=22, *, color="#08776C", tile=None):
    drawing = ICON_PATHS.get(key, ICON_PATHS["templates"])
    backdrop = f'<rect x="0" y="0" width="24" height="24" rx="6" fill="{tile}"/>' if tile else ""
    transform = "translate(5 5) scale(.58)" if tile else ""
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">{backdrop}<g transform="{transform}" fill="none" stroke="{color}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">{drawing}</g></svg>'
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def matching_commands(query):
    """Prioritize exact titles, then title matches, retaining menu order on ties."""
    normalized = _normalized(query)
    words = normalized.split()
    ranked = []
    for key, title, tags in COMMANDS:
        heading = _normalized(title)
        if all(word in heading + " " + _normalized(tags) for word in words):
            priority = 0 if heading == normalized else 1 if all(w in heading for w in words) else 2
            ranked.append((priority, (key, title, tags)))
    return [row for _, row in sorted(ranked, key=lambda row: row[0])]


class CommandPalette(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.command = None
        self.setWindowTitle("快捷入口 · Ctrl+K")
        self.resize(640, 500)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.addWidget(section_title("搜索功能", "搜索功能或教学模板，按Enter打开；Esc返回。"))
        self.query = QLineEdit()
        self.query.setPlaceholderText("例如：出一份练习卷、讲评、改分、分组")
        self.query.setAccessibleName("快捷入口搜索")
        root.addWidget(self.query)
        self.results = QListWidget()
        self.results.setWordWrap(True)
        root.addWidget(self.results, 1)
        self.query.setClearButtonEnabled(True)
        self.query.installEventFilter(self)
        self.results.setAccessibleName("匹配的功能和教学模板")
        self.results.setIconSize(QSize(22, 22))
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("MutedLabel")
        self.status.setAccessibleName("功能搜索提示")
        root.addWidget(self.status)
        self.query.textChanged.connect(self.search)
        self.query.returnPressed.connect(self.choose)
        self.results.itemActivated.connect(lambda *_: self.choose())
        self.search("")
        self.query.setFocus()

    def eventFilter(self, watched, event):
        if watched is self.query and event.type() == QEvent.Type.KeyPress:
            step = {Qt.Key.Key_Down: 1, Qt.Key.Key_Up: -1}.get(event.key())
            if step and self.results.count():
                self.results.setCurrentRow((self.results.currentRow() + step) % self.results.count())
                return True
        return super().eventFilter(watched, event)

    def search(self, query):
        self.results.clear()
        for key, title, tags in matching_commands(query):
            item = QListWidgetItem(studio_icon(key), title + "  ·  " + tags)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(title + "\n" + tags)
            self.results.addItem(item)
        if self.results.count():
            self.results.setCurrentRow(0)
            self.status.setText(f"{self.results.count()} 个结果    ↑ ↓ 选择    Enter 打开    Esc 返回")
        else:
            self.status.setText("未找到匹配的功能。试试“讲评”“分组”或“备份”。")

    def choose(self):
        item = self.results.currentItem()
        if item:
            self.command = item.data(Qt.ItemDataRole.UserRole)
            self.accept()
