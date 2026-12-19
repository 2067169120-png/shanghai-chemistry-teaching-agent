"""Escaped, offline report; no remote scripts, model-authored code or chart numbers."""
from __future__ import annotations
from html import escape
from math import isfinite
import re
from .desktop_exam_ai import advice_text
from .desktop_exam_data import local_student_advice


def number(v, suffix=''):
    if v is None or not isfinite(v):
        return '—'
    if v == 0:
        return '0' + suffix
    text = f'{v:.2f}'.rstrip('0').rstrip('.')
    return (f'{v:.6g}' if text in {'0', '-0'} else text) + suffix


def percent(v):
    return '—' if v is None else number(v*100, '%')


def chart_svg(title, rows, ceiling, unit=''):
    """Keep exact values and full labels readable when the bars shrink or print."""
    lines = ['<figure><figcaption>' + escape(title) + '</figcaption>']
    for label, value in rows:
        length = 0 if value is None else min(100, max(0, value) / max(1, ceiling) * 100)
        lines.append(
            '<div class="bar"><span>' + escape(label) + '</span>'
            '<svg aria-hidden="true" viewBox="0 0 100 12" preserveAspectRatio="none">'
            '<rect width="100" height="12" fill="#e3efee"/>'
            f'<rect width="{length:.3f}" height="12" fill="#08776c"/></svg>'
            '<strong>' + escape(number(value, unit)) + '</strong></div>'
        )
    lines.append('</figure>')
    return ''.join(lines)


def brief(report):
    s=report['overall']
    return (f"考试分析：{report['title']}\n统计范围：{report['scope']}；统计成员{s['enrolled']}人，有效总分{s['n']}人，"
            f"缺考{s['absent']}人，总分缺失/冲突{s['unavailable']}人。\n"
            f"应到{s.get('expected',s['enrolled'])}人，实到{s.get('present',s['n'])}人，免考{s.get('exempt',0)}人，未录入{s.get('not_entered',0)}人；尚未绑定导入行{s.get('unbound',0)}条。\n"
            f"满分{number(report['maximum'])}，均分{number(s['mean'])}，中位数{number(s['median'])}，"
            f"总体标准差{number(s['sd'])}；自定达标线{number(report['pass_score'])}，达标率{percent(s['pass_rate'])}。\n"
            '以上为本次已提供数据，不据此判断已提分或确定错因。')


_STYLE = """
* { box-sizing:border-box }
body { max-width:1080px; margin:auto; padding:28px; color:#19343b; overflow-wrap:anywhere;
       font:16px/1.6 system-ui,"Microsoft YaHei",sans-serif; font-variant-numeric:tabular-nums }
header { border-top:5px solid #08776c; padding:14px 0 }
header strong, a, h2 { color:#09574f }
h1 { font-size:1.75em; margin:.2em 0 }
h2 { border-bottom:1px solid #b8d4d2; margin:1.5em 0 .5em; font-size:1.3em; padding-bottom:5px }
p, figcaption, ul { margin:.5em 0; color:#435d65 }
nav { display:flex; flex-wrap:wrap; gap:.5em 1.3em; margin:0 0 16px }
nav a { text-underline-offset:4px }
dl { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; margin:0 }
dl div { background:#edf7f5; border:1px solid #cde4df; border-radius:9px; padding:12px 16px }
dt { color:#435d65; font-size:.9em }
dd { color:#09574f; margin:3px 0 0; font-size:1.35em; font-weight:650 }
figure { margin:1em 0 }
.bar { display:grid; grid-template-columns:minmax(7em,25%) 1fr 5em; align-items:center; gap:12px; padding:4px 0 }
.bar svg { width:100%; min-width:0; height:14px; border-radius:3px }
.bar strong { text-align:right }
table { border-collapse:collapse; width:100%; font-size:.93em }
td, th { text-align:left; padding:9px; border-bottom:1px solid #d7e2e6; vertical-align:top }
td { white-space:pre-line }
th { background:#eff3f5 }
.students td:last-child { width:62% }
pre { white-space:pre-wrap; font:inherit; background:#f3f6f8; padding:1em }
.notice { border-left:3px solid #b98232; padding-left:12px; color:#784604 }
@media screen and (max-width:680px) {
    body { padding:14px; font-size:15px }
    dl { grid-template-columns:repeat(2,minmax(0,1fr)); gap:6px }
    dl div { padding:9px }
    dd { font-size:1.1em }
    .bar { grid-template-columns:minmax(5em,32%) 1fr 4em; gap:6px }
    table, tbody { display:block }
    thead { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%) }
    tr { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); border-bottom:1px solid #b8d4d2; padding:8px 0 }
    td { display:block; padding:4px; border:none }
    td::before { display:block; content:attr(data-label); color:#526872; font-size:.9em }
    .students td:last-child, .issues td:last-child { grid-column:1 / -1; width:auto }
}
@page { size:A4; margin:14mm }
@media print {
    body { max-width:none; padding:0; font-size:10pt; line-height:1.4; color:#15282e }
    nav { display:none }
    header { padding:4pt 0 }
    h2 { margin:12pt 0 5pt }
    figure { margin:6pt 0 }
    p, figcaption { margin:3pt 0 }
    h1, h2, figcaption, thead { break-after:avoid }
    tr, .bar, dl, li { break-inside:avoid }
    thead { display:table-header-group }
    td, th, dl div { padding:3pt }
    .students td:last-child { width:71% }
    pre { padding:0; orphans:3; widows:3 }
    .bar { padding:2pt 0 }
    .bar svg { height:9pt }
}
"""


def _table(headers, rows, kind=''):
    parts = [f'<table class="{kind}"><thead><tr>']
    parts.extend(f'<th scope="col">{escape(h)}</th>' for h in headers)
    parts.append('</tr></thead><tbody>')
    for row in rows:
        parts.append('<tr>')
        for header, value in zip(headers, row, strict=True):
            parts.append(f'<td data-label="{escape(header)}">{escape(str(value))}</td>')
        parts.append('</tr>')
    parts.append('</tbody></table>')
    return ''.join(parts)


def _overview(report, include_names, clean):
    s = report['overall']
    n = s['n']
    scope = report['scope'] if include_names else '当前所选范围（匿名导出）'
    privacy = ('包含本机学生和班级标识，请勿公开传播。' if include_names else
               '学生和班级使用临时代号。标题、题目与备注等自由文字仍需核对后再分享。')
    metrics = [
        ('有效总分 / 统计成员', f"{n} / {s['enrolled']}"),
        ('平均分 / 满分', f"{number(s['mean'])} / {number(report['maximum'])}"),
        ('中位数 / 总体标准差', f"{number(s['median'])} / {number(s['sd'])}"),
        (f"达标率 · 自定 {number(report['pass_score'])} 分", f"{percent(s['pass_rate'])}（{s['pass_n']}/{n}）" if n else '—'),
        (f"高分率 · 自定 {number(report['excellent_score'])} 分", f"{percent(s['high_rate'])}（{s['high_n']}/{n}）" if n else '—'),
        ('缺考 / 总分缺失或冲突', f"{s['absent']} / {s['unavailable']}"),
    ]
    parts = [
        '<header><strong>考试分析 · 本地统计</strong><h1>' + escape(clean(report['title'])) + '</h1>',
        '<p>统计范围　' + escape(scope) + '</p><p class="notice">文件未加密。' + privacy + '</p></header>',
        '<nav aria-label="报告目录"><a href="#classes">班级汇总</a>',
        '<a href="#items">逐题表现</a>' if report['items'] else '',
        f'<a href="#issues">数据核对（{len(report["issues"])}）</a>',
        '<a href="#students">学生复核</a><a href="#advice">讲评建议</a></nav><dl>',
    ]
    parts.extend(f'<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>' for label, value in metrics)
    parts.extend([
        '</dl>',
        '<p>' + escape(
            f"应到 {s['expected']} 人，实到 {s['present']} 人，缺考 {s['absent']} 人，免考 {s['exempt']} 人，"
            f"未录入 {s['not_entered']} 人。未绑定名册的导入行 {s['unbound']} 条。"
        ) + '</p>',
        '<p>均分、达标率和高分率只计有效总分。总分缺失或冲突含未录入，不含缺考、免考及未绑定的导入行。'
        '缺失不记零分，明确的 0 分计入统计。</p>',
    ])
    if n:
        bins = [(b['label'], b['n']) for b in report['distribution']]
        parts.append(chart_svg('成绩分布 · 按满分百分比分段，左闭右开，最后一段含满分', bins,
                               max(count for _, count in bins), '人'))
    else:
        parts.append('<p class="notice">当前范围没有有效总分，均分、分布和比率暂不可用。</p>')
    parts.append('<h2 id="classes">班级汇总</h2>')
    if report['classes']:
        parts.append(_table(
            ['班级', '有效总分人数', '均分', '中位数', '最低分', '最高分'],
            ((c['class'] if include_names else f'班级{i}', c['n'], number(c['mean']),
              number(c['median']), number(c['min']), number(c['max']))
             for i, c in enumerate(report['classes'], 1)),
        ))
    else:
        parts.append('<p>当前范围没有纳入班级统计的成员。</p>')
    return ''.join(parts)


def _item_section(report, clean):
    if not report['items']:
        return '<p>当前没有逐题映射，无法从总分推断逐题或知识点表现。</p>'
    ranked = sorted((q for q in report['items'] if q['rate'] is not None), key=lambda q: q['rate'])
    parts = [
        '<h2 id="items">逐题表现</h2><p>每题按该题有效得分计算。总分待核对时，有效小题仍计入。'
        '缺失人数含未录入，不含缺考、免考及未绑定的导入行。无有效作答的题目只列在明细中。</p>',
    ]
    if ranked:
        parts.append(chart_svg(
            '得分率从低到高 · 最多 20 题，括号内为有效人数',
            [(f"{clean(q['question'])}（{q['n']} 人）", q['rate'] * 100) for q in ranked[:20]], 100, '%',
        ))
    parts.append(_table(
        ['题号', '满分', '有效人数', '缺失人数', '均分', '得分率', '主知识点', '章节'],
        ((clean(q['question']), number(q['max_score']), q['n'], q['missing'], number(q['mean']),
          percent(q['rate']), clean(q['knowledge']) or '待映射', clean(q['chapter']) or '待映射')
         for q in report['items']),
    ))
    if report['knowledge']:
        parts.append('<h2>知识点表现</h2><p>合计得分除以有效作答对应的满分之和。'
                     '同一人可能作答多题，作答次数按题累计。该比率仅描述本次表现。</p>')
        parts.append(_table(
            ['主知识点', '对应题', '有效作答次数', '有效满分合计', '综合得分率'],
            ((clean(k['label']), '、'.join(map(clean, k['questions'])), k['responses'], number(k['possible_points']),
              percent(k['rate'])) for k in report['knowledge']),
        ))
    else:
        parts.append('<p>尚未映射主知识点，暂无知识点统计。</p>')
    return ''.join(parts)


def student_status(student):
    from .desktop_student_roster import STATUS_LABELS, exam_status
    if student.get('excluded_unbound'):
        return '未绑定名册'
    status = exam_status(student)
    if status == 'present' and student['total'] is None:
        return '实到／总分待核对'
    return STATUS_LABELS[status]


def _export_labels(report, exam, followups, include_names):
    """Keep generated exam codes, never assume an arbitrary saved ID is anonymous."""
    students = (exam or report)['students']
    codes = {s['id']: s['id'] for s in students}
    if include_names:
        return codes, str

    private = set()

    def remember(row):
        for key in ('local_label', 'local_alias', 'reviewed_local_alias', 'class', 'submission_id'):
            private.add(row.get(key))
        for key in ('identity_binding', 'reviewed_identity_binding'):
            binding = row.get(key) or {}
            for field in ('member_id', 'profile_student_id', 'submission_id', 'roster_id', 'roster_revision'):
                private.add(binding.get(field))

    for student in students:
        remember(student)
    for snapshot in (exam or {}).get('roster_snapshots', []):
        private.add(snapshot['roster']['label'])
    for task in followups:
        for row in task['targets'] + task.get('attempts', []):
            remember(row)
    private.update(c['class'] for c in report['classes'])
    private = {v for v in private if isinstance(v, str) and v.strip()}
    reserved = set(codes) | private
    next_code = 1
    for sid in codes:
        if re.fullmatch(r'S[0-9]{4,5}', str(sid)) and sid not in private:
            continue
        while f'S{next_code:04}' in reserved:
            next_code += 1
        codes[sid] = f'S{next_code:04}'
        next_code += 1
        private.add(str(sid))

    # Work on text before escaping it. A short label like Na or a numeric school
    # ID like 0001 must not replace part of a formula or an exam code (NaCl, S0001).
    visible = {s['id'] for s in report['students']}
    private.update(str(sid) for sid in codes if sid not in visible)
    literals, tokens = [], []
    for term in sorted(private, key=len, reverse=True):
        if not term or (term.isdecimal() and len(term) < 4 and (len(term) == 1 or not term.startswith('0'))):
            continue  # Small integers are also scores and question numbers.
        if term.isascii() and term.isalnum() and (term.isdecimal() or len(term) <= 3):
            tokens.append(term)
        else:
            literals.append(re.escape(term))
    if tokens:
        literals.append(r'(?<![A-Za-z0-9])(?:' + '|'.join(tokens) + r')(?![A-Za-z0-9])')
    if not literals:
        return codes, str
    pattern = re.compile('|'.join(literals))

    def redact(value):
        return pattern.sub('〔已隐去〕', str(value))

    return codes, redact


def _version_section(report, exam, followups, version_note, codes, clean, include_names):
    from .desktop_exam_followup import followup_html
    from .desktop_exam_revision import task_freshness

    allowed = {s['id'] for s in report['students']}
    tasks = []
    parts = ['<section><h2>结果版本与复练依据</h2><p>', escape(version_note), '</p>']
    for original in followups:
        targets = [t for t in original['targets'] if t['exam_student_id'] in allowed]
        if not targets:
            continue
        # Check the versioned basis against the original task, before filtering its display copy.
        message = task_freshness(exam, original)['message']
        goal = clean(original['goal'])
        parts.append('<p>' + escape(goal) + '：' + escape(message) + '</p>')
        ids = {t['exam_student_id'] for t in targets}
        tasks.append({
            **original, 'goal': goal, 'question': clean(original['question']),
            'links': [dict(link, title=clean(link['title']), source=clean(link['source']))
                      for link in original['links']],
            'targets': [dict(t, exam_student_id=codes[t['exam_student_id']]) for t in targets],
            'attempts': [dict(a, student_id=codes[a['student_id']], note=clean(a['note']))
                         for a in original.get('attempts', []) if a['student_id'] in ids],
        })
    parts.append('</section>')
    if tasks:
        parts.append(followup_html(tasks, include_names=include_names))
    return ''.join(parts)


def html_report(report, result=None, *, include_names=False, exam=None, followups=(), version_note=''):
    codes, clean = _export_labels(report, exam, followups, include_names)
    if result and not include_names:
        candidate = result['candidate']
        allowed = {s['id'] for s in report['students']}
        suggestions = [dict(row, student_id=codes[row['student_id']])
                       for row in candidate['students'] if row['student_id'] in allowed]
        result = dict(result, candidate=dict(candidate, students=suggestions))
    parts = [
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>考试数据分析</title><style>', _STYLE, '</style></head><body>',
        _overview(report, include_names, clean), _item_section(report, clean),
        '<h2 id="issues">数据核对</h2>',
    ]
    if report['issues']:
        parts.append(_table(
            ['Excel行', '字段', '需核对内容'],
            ((i['row'] if i['row'] is not None else '—', clean(i['field']), clean(i['detail']))
             for i in report['issues']), 'issues',
        ))
    else:
        parts.append('<p>当前范围没有记录待核对的数据项。</p>')
    if report['warnings']:
        parts.append('<ul>' + ''.join('<li>' + escape(clean(w)) + '</li>' for w in report['warnings']) + '</ul>')
    parts.extend([
        '<h2 id="students">学生复核与练习注意点</h2>',
        '<p>先核对原作答。单次得分不能确定失分原因或证明已经提分。表中“—”表示没有可用分数。</p>',
        _table(
            ['学生', '总分', '状态', '复核行动'],
            (((s.get('local_alias') or s['local_label']) if include_names else codes[s['id']],
              number(s['total']), student_status(s), clean(local_student_advice(s, report)))
             for s in report['students']), 'students',
        ),
        '<h2 id="advice">API讲评建议</h2>',
        '<pre>' + escape(clean(advice_text(result))) + '</pre>' if result else
        '<p>当前范围没有可用的讲评草稿。以上统计和复核提示均由本地数据生成。</p>',
        _version_section(report, exam, followups, version_note, codes, clean, include_names) if exam else '',
        '</body></html>',
    ])
    return ''.join(parts)
