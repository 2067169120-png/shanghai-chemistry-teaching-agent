"""Synthetic, offline regression checks for score review and printable class reports."""
from copy import deepcopy
from datetime import date
from html.parser import HTMLParser

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import QItemSelectionModel, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from integrations.deeptutor_shchem_v1.desktop_exam_data import ExamError, analyse, build_exam
from integrations.deeptutor_shchem_v1.desktop_exam_fixture import candidate
from integrations.deeptutor_shchem_v1.desktop_exam_followup import create_followup, record_attempt
from integrations.deeptutor_shchem_v1.desktop_exam_report import html_report
from integrations.deeptutor_shchem_v1.desktop_student_roster import (
    DesktopStudentRosterStore, attach_roster, new_member, new_roster, set_exam_status,
)
from integrations.deeptutor_shchem_v1.desktop_workbench.exam_dashboard import ExamDashboard
from integrations.deeptutor_shchem_v1.desktop_workbench.studio_style import WORKBENCH_STYLE
from test_desktop_studio_ui import settle
import test_exam_dashboard_ui

desk = test_exam_dashboard_ui.desk


def _visible_rows(table):
    return [i for i in range(table.model().rowCount()) if not table.isRowHidden(i)]


def test_compact_start_opens_existing_analysis_and_saves_only_a_synthetic_template(
    desk, tmp_path, monkeypatch,
):
    parent, app, _ = desk
    d = ExamDashboard(parent.facade, parent.tasks, parent)
    d.resize(266, 463)
    d.setStyleSheet(WORKBENCH_STYLE)
    d.show()
    try:
        settle(app)
        assert d.start_panel.isVisible() and not d.export_button.isEnabled()
        assert d.start_example.isVisible() and d.start_history.isVisible()
        example = tmp_path / 'example-output.xlsx'
        monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(example), ''))
        d.start_example.click()
        assert example.read_bytes().startswith(b'PK') and d.exam is None
        monkeypatch.setattr(QInputDialog, 'getItem', lambda *args: (args[3][0], True))
        d.start_history.click()
        settle(app)
        assert not d.start_panel.isVisible() and d.export_button.isEnabled()
        assert d.report == parent.report and d.kpis[0].isVisible()
    finally:
        d.close()
        d.deleteLater()
        app.processEvents()


def test_search_preserves_row_for_keyboard_review_correction_and_class_scope(desk):
    d, app, _ = desk
    before = deepcopy(d.bundle())
    report = deepcopy(d.report)
    d.tabs.setCurrentIndex(2)
    d.student_search.input.setText('s0008 合成班b')
    assert _visible_rows(d.student_table) == [7]
    assert d.student_search.count.text() == '1 / 12 行'
    QTest.keyClick(d.student_search.input, Qt.Key.Key_Return)
    assert d.student_table.currentIndex().row() == 7
    assert 'S0008' in d.student_note.toPlainText() and '总分 96' in d.student_note.toPlainText()
    d.correct_button.click()
    settle(app)
    assert d._score_dialog.student.currentData() == 'S0008'
    d._score_dialog.reject()
    d.student_search.input.setText('缺考')
    assert not d.student_table.currentIndex().isValid()
    assert not d.correct_button.isEnabled() and 'S0008' not in d.student_note.toPlainText()
    assert _visible_rows(d.student_table) == [4]
    d.student_search.input.setText('总分待核对')
    assert _visible_rows(d.student_table) == [5]
    d.student_search.input.setText('示例08')
    assert d.report == report and d.bundle() == before
    assert d.store.load(d.exam['id']) == before
    d.classes.setCurrentIndex(d.classes.findData('合成班A'))
    assert not _visible_rows(d.student_table)
    assert d.student_search.count.text() == '无匹配'
    assert d.report['overall']['n'] == 4
    d.student_search.input.clear()
    assert _visible_rows(d.student_table) == list(range(6))


def test_question_and_issue_search_change_only_the_tables_and_reset_on_new_exam(desk):
    d, _, (book, config, _) = desk
    before = deepcopy(d.report)
    chart = list(d.item_chart.rows)
    d.item_search.input.setText('实验 合成范围3')
    d.problem_search.input.setText('7 总分')
    assert _visible_rows(d.items_table) == [2]
    assert _visible_rows(d.problem_table) == [1]
    assert d.items_table.model().index(2, 2).data() == '10'
    assert d.items_table.model().index(2, 3).data() == '1'
    assert d.item_chart.rows == chart and d.report == before and not d.dirty
    d.student_search.input.setText('示例')
    d.accept_exam(build_exam(book, {**config, 'questions': []}))
    assert not any(s.input.text() for s in (d.student_search, d.item_search, d.problem_search))
    assert not d.item_search.input.isEnabled() and d.items_table.isHidden()
    assert d.item_chart.isHidden() and d.knowledge_chart.isHidden()
    assert d.report['overall']['n'] == 10
    assert '没有逐题映射' in html_report(d.report)


def test_anon_export_respects_class_not_search_and_inserts_version_and_retest_inside_body(
    desk, tmp_path, monkeypatch,
):
    d, _, _ = desk
    today = date.today().isoformat()
    task = create_followup(d.exam, '2', ['S0002', 'S0008'], '合成目标 <核对>', today)
    task = record_attempt(task, 'S0002', today, 'missing', note='本班记录')
    task = record_attempt(task, 'S0008', today, 'not_attempted', note='另一班记录')
    assert d.followup_panel.store(task)
    d.classes.setCurrentIndex(d.classes.findData('合成班A'))
    d.student_search.input.setText('S0001')
    before = deepcopy(d.bundle())
    path = tmp_path / 'report.html'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(path), ''))
    defaults = []

    def confirm(*args):
        defaults.append(args[-1])
        return args[-1]

    monkeypatch.setattr(QMessageBox, 'question', confirm)
    d.export_button.click()
    assert defaults == [QMessageBox.StandardButton.No]
    text = path.read_text(encoding='utf-8')
    assert text.count('</body>') == 1 and text.endswith('</section></body></html>')
    assert text.index('结果版本与复练依据') < text.index('复练与实际复测') < text.index('</body>')
    assert 'S0002' in text and 'S0006' in text and '本班记录' in text
    assert '合成目标 &lt;核对&gt;' in text
    assert not any(x in text for x in ('示例01', '合成班A', 'S0008', '另一班记录'))
    assert d.bundle() == before and _visible_rows(d.student_table) == [0]


def test_export_does_not_apply_identity_confirmation_to_another_class(desk, tmp_path, monkeypatch):
    d, _, _ = desk
    path = tmp_path / "report.html"
    path.write_text("保留之前的报告", encoding="utf-8")
    d.classes.setCurrentIndex(d.classes.findData("合成班A"))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))

    def confirm(*args):
        d.classes.setCurrentIndex(d.classes.findData("合成班B"))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    d.export()
    assert path.read_text(encoding="utf-8") == "保留之前的报告"
    assert "重新导出" in d.status.text()


def test_short_write_preserves_existing_report_and_removes_partial_output(desk, tmp_path, monkeypatch):
    from integrations.deeptutor_shchem_v1.desktop_workbench import exam_dashboard

    d, _, _ = desk
    path = tmp_path / "report.html"
    path.write_text("已核对的报告", encoding="utf-8")
    files = set(tmp_path.iterdir())

    class ShortWrite(exam_dashboard.QSaveFile):
        def write(self, data):
            return super().write(data[:12])

    monkeypatch.setattr(exam_dashboard, "QSaveFile", ShortWrite)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    d.export()
    assert "未成功" in d.status.text()
    assert path.read_text(encoding="utf-8") == "已核对的报告"
    assert set(tmp_path.iterdir()) == files


class _ReportAudit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []
        self.links = []
        self.targets = set()

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for key, value in attrs:
            if key in {'src', 'href', 'action'}:
                self.links.append(value)
            if key == 'id':
                self.targets.add(value)
            assert not key.startswith('on')


def test_offline_report_escapes_user_fields_and_keeps_denominators_and_full_labels(desk):
    d, _, _ = desk
    report = deepcopy(d.report)
    report['title'] = '<script>示例</script>'
    report['students'][0]['local_alias'] = '本机别名<甲>'
    report['items'][0]['question'] = '完整题号' * 9 + '<题尾>'
    report['items'][0]['chapter'] = '章节<img src="x">'
    report['issues'][0]['detail'] = '<iframe>核对</iframe>'
    report['warnings'].append('公式 & 单元格')
    advice = candidate()
    advice['summary'] = '</pre><script>草稿</script>'
    before = deepcopy(report)
    output = html_report(report, {'candidate': advice})
    audit = _ReportAudit()
    audit.feed(output)
    assert 'svg' in audit.tags and 'table' in audit.tags
    assert not {'script', 'img', 'iframe', 'link', 'object'} & set(audit.tags)
    assert audit.links and all(h.startswith('#') and h[1:] in audit.targets for h in audit.links)
    assert '@media print' in output and '@page' in output and 'table-header-group' in output
    assert '10 / 12' in output and '70%（7/10）' in output and '30%（3/10）' in output
    assert '&lt;题尾&gt;（11 人）' in output and '3（10 人）' in output
    assert '&lt;script&gt;草稿' in output and '公式 &amp; 单元格' in output
    assert '本机别名' not in output and '合成班A' not in output
    named = html_report(report, include_names=True)
    assert '本机别名&lt;甲&gt;' in named and '合成班A' in named
    assert report == before


def test_roster_unbound_zero_population_skips_rates_and_preserves_scores_and_aliases(desk, tmp_path):
    d, _, (_, _, original) = desk
    store = DesktopStudentRosterStore(tmp_path / 'exam-roster')
    roster = new_roster('合成班A')
    roster['members'] = [new_member('隐藏甲'), new_member('隐藏乙')]
    attached = attach_roster(original, store.save(roster), reason='教师确认本次名册')
    d.accept_exam(attached, persist=False)
    d.classes.setCurrentIndex(d.classes.findData('合成班A'))
    d.student_search.input.setText('未绑定名册')
    assert _visible_rows(d.student_table) == list(range(6))
    assert d.student_table.model().index(0, 3).data() == '—'
    assert d.kpis[0].text() == '0 / 2'
    assert not d.distribution.rows and not d.item_chart.rows
    text = html_report(d.report)
    assert '没有有效总分' in text and '0/0' not in text and '<svg' not in text
    assert '未绑定名册的导入行 6 条' in text
    assert '未录入 2 人' in text and '隐藏甲' not in text and '示例01' not in text
    assert d.exam['students'][0]['total'] == original['students'][0]['total'] == 81


def test_explicit_zero_and_distinct_absence_exemption_and_pending_status(desk):
    d, _, (book, config, _) = desk
    book['sheets'][0]['rows'][1][3] = 0
    exam = build_exam(book, {**config, 'questions': []})
    exam = set_exam_status(exam, 'S0002', 'exempt', reason='教师核对免考')
    exam = set_exam_status(exam, 'S0003', 'not_entered', reason='等待成绩资料')
    d.accept_exam(exam)
    d.classes.setCurrentIndex(d.classes.findData('合成班A'))
    assert d.report == analyse(exam, '合成班A')
    assert d.student_table.model().index(0, 3).data() == '0'
    assert d.student_table.model().index(1, 3).data() == '—'
    for status, index in [('免考', 1), ('未录入', 2), ('缺考', 4)]:
        d.student_search.input.setText(status)
        assert index in _visible_rows(d.student_table)
        assert d.student_table.model().index(index, 4).data() == status
    text = html_report(d.report)
    assert 'data-label="总分">0</td>' in text and '免考 1 人' in text and '缺考 1 人' in text


@pytest.mark.parametrize('width,height', [(266, 463), (360, 560), (542, 523), (810, 623), (1226, 803)])
def test_six_pages_fit_with_workbench_style_and_reachable_student_review(desk, width, height):
    d, app, _ = desk
    d.setStyleSheet(WORKBENCH_STYLE)
    filename = 'UNBROKEN_SYNTHETIC_EXAM_FILENAME_' * 6 + '.pdf'
    d.paper_label.setText(filename)
    d.status.setText(filename)
    d.resize(width, height)
    settle(app)
    assert d.size().toTuple() == (width, height)
    assert d.page_picker.isVisible() == (width < 720)
    assert d.tabs.tabBar().isVisible() == (width >= 720)
    for button in (d.import_button, d.export_button, d.classes, d.tabs, d.close_button):
        assert button.isVisible()
        assert d.rect().contains(QRect(button.mapTo(d, button.rect().topLeft()), button.size()))
    assert d.tabs.height() >= 230
    for index, scroll in enumerate((d.overview_scroll, d.items_scroll, d.student_scroll,
                                    d.ai_scroll, d.problem_scroll, d.followup_scroll)):
        d.page_picker.setCurrentIndex(index)
        settle(app)
        assert d.tabs.currentIndex() == index and scroll.isVisible()
        assert scroll.horizontalScrollBar().maximum() == 0
        if index == 2:
            assert d.student_table.visibleRegion().boundingRect().height() >= 75
            assert d.student_table.horizontalHeader().logicalIndex(1) == 3
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            settle(app)
            assert d.student_note.visibleRegion().boundingRect().height() == d.student_note.height()
        if index == 3:
            assert d.paper_label.toPlainText() == d.status.text() == filename
            if width <= 360:
                assert d.paper_label.verticalScrollBar().maximum() > 0
                assert d.status.verticalScrollBar().maximum() > 0
        if index == 5:
            assert d.tabs.currentWidget() is d.followup_panel
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            settle(app)
            assert d.followup_panel.text.visibleRegion().boundingRect().height() >= 145


def test_compact_menus_reuse_controls_and_follow_busy_and_roster_state(desk):
    d, app, _ = desk
    d.resize(360, 560)
    d.tabs.setCurrentIndex(2)
    settle(app)
    assert d.more_button.isVisible() and d.student_actions_button.isVisible()
    extra = d.more_button.menu()
    extra.aboutToShow.emit()
    assert not next(a for a in extra.actions() if a.text() == d.roster_button.text()).isEnabled()
    menu = d.student_actions_button.menu()
    menu.aboutToShow.emit()
    assert not next(a for a in menu.actions() if a.text() == d.bind_student_button.text()).isEnabled()
    d.student_search.input.setText('s0009')
    QTest.keyClick(d.student_search.input, Qt.Key.Key_Return)
    menu.aboutToShow.emit()
    next(a for a in menu.actions() if a.text() == d.correct_button.text()).trigger()
    settle(app)
    assert d._score_dialog.student.currentData() == 'S0009'
    d._score_dialog.reject()
    d._busy(True)
    assert not d.student_actions_button.isEnabled() and not d.export_button.isEnabled()
    assert d.stop_button.isVisible()
    d._busy(False)
    assert d.export_button.isEnabled() and not d.stop_button.isVisible()
    assert not d.roster_button.isEnabled()


def test_load_failure_does_not_replace_save_error_with_success(desk, monkeypatch):
    d, _, (_, _, exam) = desk

    def fail(*args, **kwargs):
        raise ExamError('合成保存失败')

    monkeypatch.setattr(d.store, 'save', fail)
    d.accept_exam(deepcopy(exam))
    assert d.dirty and d.status.text() == '合成保存失败' and d.report['overall']['n'] == 10


def test_filtered_score_save_tracks_student_across_refresh_but_not_a_new_exam(desk):
    d, app, (book, config, _) = desk
    d.setStyleSheet(WORKBENCH_STYLE)
    d.resize(266, 463)
    d.page_picker.setCurrentIndex(2)
    d.classes.setCurrentIndex(d.classes.findData('合成班B'))
    search, table = d.student_search.input, d.student_table
    search.setText('s0008')
    QTest.keyClick(search, Qt.Key.Key_Return)
    settle(app)
    assert table.currentIndex().row() == 1
    assert table.selectionModel().selectedRows(1)[0].data() == 'S0008'
    before = deepcopy(d.exam['students'])
    menu = d.student_actions_button.menu()
    menu.aboutToShow.emit()
    next(a for a in menu.actions() if a.text() == d.correct_button.text()).trigger()
    settle(app)
    dialog = d._score_dialog
    assert dialog.student.currentData() == 'S0008' and dialog.field.currentData() == '1'
    dialog.value.setText('0')
    dialog.reason.setPlainText('合成原作答复核')
    dialog.save_button.click()
    settle(app)
    saved = d.store.load(d.exam['id'])['exam']
    assert saved['score_changes'][-1]['student_id'] == 'S0008'
    assert saved['students'][7]['total'] == 71
    assert saved['students'][:7] + saved['students'][8:] == before[:7] + before[8:]
    assert [i.data() for i in table.selectionModel().selectedRows(1)] == ['S0008']
    assert '总分 71' in d.student_note.toPlainText()
    d.recalculate_button.click()
    assert table.currentIndex().row() == 1
    table.clearSelection()
    assert not d.correct_button.isEnabled() and 'S0008' not in d.student_note.toPlainText()
    QTest.keyClick(search, Qt.Key.Key_Return)
    assert d.correct_button.isEnabled() and 'S0008' in d.student_note.toPlainText()
    d.classes.setCurrentIndex(d.classes.findData('合成班A'))
    assert not table.currentIndex().isValid() and not d.correct_button.isEnabled()
    d.classes.setCurrentIndex(d.classes.findData('合成班B'))
    QTest.keyClick(search, Qt.Key.Key_Return)
    d.accept_exam(build_exam(book, config))
    assert not table.selectionModel().hasSelection()
    assert 'S0008' not in d.student_note.toPlainText()


def test_followup_chooser_disambiguates_same_label_and_score_without_assuming_search_scope(desk, monkeypatch):
    from integrations.deeptutor_shchem_v1.desktop_workbench import exam_followup_panel

    d, app, (book, config, _) = desk
    rows = book['sheets'][0]['rows']
    rows[1][0] = rows[8][0] = '合成同名'
    rows[8][4] = rows[1][4]
    exam = build_exam(book, config)
    exam['students'][7]['local_alias'] = '合成别名乙'
    d.accept_exam(exam)
    d.resize(360, 560)
    d.page_picker.setCurrentIndex(2)
    d.student_search.input.setText('合成别名乙')
    QTest.keyClick(d.student_search.input, Qt.Key.Key_Return)
    d.page_picker.setCurrentIndex(5)
    settle(app)
    choices = {}

    def choose(title, options, parent):
        choices.update(options)
        return ['S0008']

    monkeypatch.setattr(exam_followup_panel, 'checked_rows', choose)
    answers = iter([('依据合成作答核对', True), (date.today().isoformat(), True)])
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: next(answers))
    d.followup_panel.new.click()
    assert 'S0005' not in choices and len(choices) == 11
    assert all(k in choices['S0001'] for k in ('S0001', '合成班A', '合成同名'))
    assert all(k in choices['S0008'] for k in ('S0008', '合成班B', '合成别名乙', '合成同名'))
    task, = d.store.load(exam['id'])['followups']
    target, = task['targets']
    assert target['exam_student_id'] == 'S0008' and target['local_alias'] == '合成别名乙'
    assert target['baseline_score'] == exam['students'][7]['scores']['1']
    assert _visible_rows(d.student_table) == [7]
    d.classes.setCurrentIndex(d.classes.findData('合成班A'))
    choices.clear()
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('', False))
    d.followup_panel.new.click()
    assert 'S0001' in choices and 'S0008' not in choices and d.followups == [task]


def test_long_unbroken_warning_keeps_compact_issue_controls_reachable(desk):
    d, app, _ = desk
    d.setStyleSheet(WORKBENCH_STYLE)
    d.resize(266, 463)
    warning = 'SYNTHETIC_WARNING_' * 80 + '<末尾>'
    d.exam['warnings'].append(warning)
    d.render()
    d.page_picker.setCurrentIndex(4)
    settle(app)
    assert d.problem_scroll.horizontalScrollBar().maximum() == 0
    assert d.problem_search.count.visibleRegion().boundingRect() == d.problem_search.count.rect()
    d.problem_search.input.setText('7 总分')
    QTest.keyClick(d.problem_search.input, Qt.Key.Key_Return)
    assert d.problem_table.currentIndex().row() == 1
    d.problem_search.input.setText('无此核对项')
    assert not d.problem_table.currentIndex().isValid()
    assert not d.problem_table.selectionModel().hasSelection()
    d.problem_scroll.verticalScrollBar().setValue(d.problem_scroll.verticalScrollBar().maximum())
    settle(app)
    assert warning in d.problem_note.text()
    assert d.problem_note.verticalScrollBar().maximum() > 0
    assert d.problem_note.horizontalScrollBar().maximum() == 0
    assert d.problem_note.visibleRegion().boundingRect().height() == d.problem_note.height()


def test_anonymous_export_masks_known_identities_in_all_sections_and_escapes_only_once(
    desk, tmp_path, monkeypatch,
):
    d, _, (_, _, source) = desk
    exam = deepcopy(source)
    exam['id'] = 'c' * 32
    external_id = 'OLD_ID_987'
    first, other = exam['students'][0], exam['students'][7]
    first.update(id=external_id, local_label='导入甲&甲', local_alias='别名<甲>')
    first['identity_binding'] = dict(member_id='MEMBER_991', profile_student_id='PROFILE_991',
                                     submission_id='WORK_991', roster_id='ROSTER_991')
    other['local_alias'] = '外班别名'
    exam['title'] = '合成班A 导入甲&甲 <标题> & "核对"'
    exam['warnings'].append('MEMBER_991 <警告>')
    exam['issues'][0]['detail'] = 'PROFILE_991 <说明>'
    exam['questions'][0]['knowledge'] = '别名<甲> 与 <知识点>'
    d.accept_exam(exam)
    today = date.today().isoformat()
    task = create_followup(exam, '1', [external_id, 'S0008'], '复核 外班别名 & 别名<甲> </body>', today)
    task['links'] = [dict(title='ROSTER_991 <练习>', source='合成班B <来源>')]
    task = record_attempt(task, external_id, today, 'missing', note='WORK_991 <复测> & 核验')
    task = record_attempt(task, 'S0008', today, 'missing', note='外班记录')
    assert d.followup_panel.store(task)
    d.classes.setCurrentIndex(d.classes.findData('合成班A'))
    advice = candidate()
    advice['students'] = [dict(student_id=external_id, action='导入甲&甲 <建议>', check='别名<甲>')]
    d.result = {'candidate': advice, '_local_evidence': d.advice_input_stamp()}
    d.result_scope = '合成班A'
    assert d.save_current()
    before = deepcopy(d.bundle())
    path = tmp_path / 'scope.html'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(path), ''))
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.StandardButton.No)
    d.export_button.click()
    output = path.read_text(encoding='utf-8')
    private = (external_id, '导入甲', '别名', '合成班A', '合成班B', 'MEMBER_991', 'PROFILE_991',
               'WORK_991', 'ROSTER_991', '外班记录', 'S0008')
    assert not any(value in output for value in private)
    assert output.count('</body>') == 1 and output.count('S0001') >= 3
    assert 'S0001：' + today in output and 'S0001：' in output.split('API讲评建议')[1].split('</pre>')[0]
    assert '&lt;复测&gt; &amp; 核验' in output and '&lt;/body&gt;' in output
    for word in ('标题', '练习', '来源', '知识点', '建议', '警告', '说明'):
        assert f'&lt;{word}&gt;' in output
    audit = _ReportAudit()
    audit.feed(output)
    assert not {'script', 'img', 'object', 'iframe'} & set(audit.tags)
    assert 'OLD_ID_987' not in html_report(d.report, d.current_result())
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.StandardButton.Yes)
    d.export_button.click()
    named = path.read_text(encoding='utf-8')
    assert '别名&lt;甲&gt;' in named and '导入甲&amp;甲' in named and '合成班A' in named
    assert '外班记录' not in named and named.count('</body>') == 1
    assert d.bundle() == d.store.load(exam['id']) == before


def test_valid_tiny_fraction_is_distinct_from_zero_in_chart_table_and_student_report(desk):
    d, _, (book, config, _) = desk
    book['sheets'][0]['rows'][1][3:8] = [0.0001, 0.0001, 0, 0, 0]
    book['sheets'][0]['rows'] = book['sheets'][0]['rows'][:2]
    d.accept_exam(build_exam(book, config))
    assert d.student_table.model().index(0, 3).data() == '0.0001'
    assert d.items_table.model().index(0, 5).data() == '0.0004%'
    assert d.items_table.model().index(1, 5).data() == '0%'
    text = html_report(d.report)
    assert 'data-label="总分">0.0001</td>' in text
    assert '<strong>0.0004%</strong>' in text and '<strong>0%</strong>' in text
    assert 'data-label="得分率">0.0004%</td>' in text


def test_anonymous_codes_avoid_collisions_and_short_aliases_leave_formula_tokens_intact(desk):
    d, _, _ = desk
    report = deepcopy(d.report)
    students = report['students']
    students[0]['local_label'] = '0001'
    students[1]['local_label'] = 'S'
    students[2]['local_label'] = 'Na'
    students[3]['local_label'] = 'S0005'
    students[4]['id'] = 'OLD_EXTERNAL_5'
    students[5]['local_label'] = '4'
    students[6]['local_label'] = 'A'
    report['title'] = '记录 0001 和 S0005 的 NaCl + H2SO4 复核'
    advice = candidate()
    advice['students'] = [dict(student_id='S0001', action='核对 NaCl + H2SO4', check='对照条件')]
    text = html_report(report, {'candidate': advice})
    labels = [part.split('</td>')[0] for part in text.split('data-label="学生">')[1:]]
    assert len(set(labels)) == len(students)
    assert 'S0005' not in text and 'OLD_EXTERNAL_5' not in text
    assert '记录 0001' not in text
    assert text.count('NaCl + H2SO4') == 2 and 'AI讲评草稿' in text
    assert 'S0001：核对 NaCl + H2SO4' in text and '第4题' in text
    assert 'data-label="题号">4</td>' in text


def test_followup_does_not_save_against_a_changed_class_or_empty_question(desk, monkeypatch):
    from integrations.deeptutor_shchem_v1.desktop_workbench import exam_followup_panel

    d, _, (_, _, original) = desk
    d.classes.setCurrentIndex(d.classes.findData('合成班B'))
    d.student_search.input.setText('S0008')
    QTest.keyClick(d.student_search.input, Qt.Key.Key_Return)
    before = d.store.load(d.exam['id'])
    options = {}

    def choose(title, rows, parent):
        options.update(rows)
        d.classes.setCurrentIndex(d.classes.findData('合成班A'))
        return ['S0008']

    monkeypatch.setattr(exam_followup_panel, 'checked_rows', choose)
    answers = iter([('合成核对', True), (date.today().isoformat(), True)])
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: next(answers))
    d.followup_panel.new.click()
    assert '表中选中' in options['S0008'] and 'S0001' not in options
    assert not d.followups and d.store.load(d.exam['id']) == before
    assert '重新选择' in d.status.text()
    no_scores = deepcopy(original)
    no_scores['id'] = 'e' * 32
    for student in no_scores['students']:
        student['scores']['1'] = None
    d.accept_exam(no_scores)
    options.clear()
    d.followup_panel.new.click()
    assert not options and not d.followups and '没有本题有效得分' in d.status.text()


def test_large_class_keeps_search_usable_and_enter_reaches_last_row_in_compact_view(desk):
    d, app, (book, config, _) = desk
    rows = book['sheets'][0]['rows']
    rows[1:] = [[f'合成行{i:04}', '演示班', '实到', i % 101] for i in range(1, 10000)]
    d.accept_exam(build_exam(book, {**config, 'questions': []}), persist=False)
    d.setStyleSheet(WORKBENCH_STYLE)
    d.resize(320, 480)
    d.page_picker.setCurrentIndex(2)
    settle(app)
    assert d.student_search.count.text() == '9999 / 9999 行'
    assert d.student_scroll.horizontalScrollBar().maximum() == 0
    assert d.student_search.input.width() >= 100
    d.student_search.input.setText('S9999')
    QTest.keyClick(d.student_search.input, Qt.Key.Key_Return)
    settle(app)
    assert d.student_table.currentIndex().row() == 9998
    assert '合成行9999 · S9999' in d.student_note.toPlainText()
    assert d.report['overall']['n'] == 9999


def test_full_200_question_mapping_includes_last_item_and_limits_only_chart(desk):
    d, app, (book, config, _) = desk
    sheet = book['sheets'][0]
    qs = [dict(question=str(i + 1), column=i + 4, max_score=1, knowledge='合成知识点') for i in range(200)]
    sheet['rows'] = [sheet['rows'][0][:4] + [q['question'] for q in qs],
                     ['合成甲', '合成班', '实到', 199] + [1] * 199 + [0]]
    d.accept_exam(build_exam(book, {**config, 'questions': qs, 'max_score': 200}))
    d.resize(266, 463)
    d.page_picker.setCurrentIndex(1)
    settle(app)
    assert len(d.item_chart.rows) == 20 and d.item_chart.rows[0] == ('200', 0)
    assert d.items_table.model().rowCount() == 200
    d.item_search.input.setText('200')
    QTest.keyClick(d.item_search.input, Qt.Key.Key_Return)
    assert _visible_rows(d.items_table) == [199] and d.items_table.currentIndex().row() == 199
    assert d.student_table.model().index(0, 204).data() == '0'
    text = html_report(d.report)
    assert text.count('data-label="题号"') == 200
    assert 'data-label="题号">200</td>' in text and '99.5%' in text


def test_filtered_action_follows_selected_row_even_with_detached_keyboard_focus(desk):
    d, app, _ = desk
    d.setStyleSheet(WORKBENCH_STYLE)
    d.resize(266, 463)
    d.page_picker.setCurrentIndex(2)
    d.classes.setCurrentIndex(d.classes.findData('合成班B'))
    d.student_search.input.setText('s0008')
    settle(app)
    table = d.student_table
    selection = table.selectionModel()
    flags = QItemSelectionModel.SelectionFlag
    selection.select(table.model().index(1, 0), flags.ClearAndSelect | flags.Rows)
    selection.setCurrentIndex(table.model().index(0, 0), flags.NoUpdate)
    assert 'S0008' in d.student_note.toPlainText() and d.correct_button.isEnabled()
    d.correct_button.click()
    settle(app)
    dialog = d._score_dialog
    try:
        assert dialog.student.currentData() == 'S0008'
    finally:
        dialog.reject()
    settle(app)
    assert table.horizontalScrollBar().value() == 0
    assert table.viewport().rect().intersects(table.visualRect(table.model().index(1, 0)))
    selection.setCurrentIndex(table.model().index(5, 0), flags.NoUpdate)
    d.student_search.input.setText('S0012')
    assert not selection.hasSelection() and not d.correct_button.isEnabled()
    d.open_score_correction()
    assert not d._score_dialog.isVisible()
    QTest.keyClick(d.student_search.input, Qt.Key.Key_Return)
    assert d.correct_button.isEnabled() and 'S0012' in d.student_note.toPlainText()
