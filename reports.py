"""US20: genuine PDF (reportlab) and XLSX (openpyxl) performance reports built from current PostgreSQL data.

The caller passes a report dict produced in insights.py:
  {'title', 'kind': 'student'|'group', 'subject': name of student or group, 'semester': label or 'All semesters',
   'generated': datetime, 'scope': text, 'entries': [(student_row, record), ...], 'group': {...} or None}
Records come from performance.build_record(), so every number matches the student/parent pages.
"""
import io
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

import gpa as gpa_rules
import i18n
from i18n import gettext as _, pgettext as _c
from performance import fmt_pct

FONT_DIR = Path(__file__).resolve().parent / 'static' / 'fonts'
_FONTS = {}


def _fonts():
    """DejaVu Sans supports Latin and Cyrillic names; fall back to Helvetica if the font files are missing."""
    if not _FONTS:
        try:
            pdfmetrics.registerFont(TTFont('ST-Regular', str(FONT_DIR / 'DejaVuSans.ttf')))
            pdfmetrics.registerFont(TTFont('ST-Bold', str(FONT_DIR / 'DejaVuSans-Bold.ttf')))
            _FONTS.update(regular='ST-Regular', bold='ST-Bold')
        except Exception:
            _FONTS.update(regular='Helvetica', bold='Helvetica-Bold')
    return _FONTS


def esc(text):
    """Escape stored text (names, titles) for reportlab Paragraph markup."""
    return str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def num(v):
    if v is None:
        return ''
    text = format(v, 'f') if not isinstance(v, (int, float)) else str(v)
    return text.rstrip('0').rstrip('.') if '.' in text else text


def yesno(v):
    return '—' if v is None else (_('Pass') if v else _('Fail'))


def result_text(r):
    """Pass/Fail only for a final grade; otherwise 'In progress' (provisional) or '—'."""
    if r.get('passed') is not None:
        return yesno(r['passed'])
    return _('In progress') if r.get('average') is not None else '—'


def grade_text(cr):
    """Final course grade (points out of 100) or the provisional percentage, labelled."""
    if cr.get('final_grade') is not None:
        return _('{grade} / 100 (final)', grade=num(cr['final_grade']))
    if cr.get('provisional') is not None:
        return _('{grade} (provisional)', grade=fmt_pct(cr['provisional']))
    return _('N/A')


def category_label(a):
    return _({'prefinal': 'Pre-Final', 'final': 'Final Exam'}.get(a.get('category'), 'Not configured'))


def status_label(s):
    return _c('attendance', {'present': 'Present', 'absent': 'Absent', 'excused': 'Excused'}[s]) if s in ('present', 'absent', 'excused') else s


# ------------------------------------------------------------------------- PDF
def build_pdf(report):
    f = _fonts()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4) if report['kind'] == 'group' else A4,
                            leftMargin=16 * mm, rightMargin=16 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
                            title=report['title'], author='SmartTrack')
    s_title = ParagraphStyle('t', fontName=f['bold'], fontSize=17, leading=21, spaceAfter=4)
    s_h2 = ParagraphStyle('h2', fontName=f['bold'], fontSize=12.5, leading=16, spaceBefore=10, spaceAfter=5)
    s_h3 = ParagraphStyle('h3', fontName=f['bold'], fontSize=10.5, leading=13, spaceBefore=8, spaceAfter=3)
    s_body = ParagraphStyle('b', fontName=f['regular'], fontSize=9, leading=12, alignment=TA_LEFT)
    s_muted = ParagraphStyle('m', parent=s_body, textColor=colors.HexColor('#737870'))

    s_cell = ParagraphStyle('c', fontName=f['regular'], fontSize=8.5, leading=10.5)
    s_head = ParagraphStyle('ch', parent=s_cell, fontName=f['bold'], fontSize=7.5, leading=9.5)

    def table(rows, widths=None, header=True):
        # Wrap text cells so long names or Russian labels break inside their column instead of running off the page.
        rows = [[Paragraph(esc(c), s_head if header and r == 0 else s_cell) if isinstance(c, str) else c for c in row]
                for r, row in enumerate(rows)]
        t = Table(rows, colWidths=widths, repeatRows=1 if header else 0, hAlign='LEFT')
        style = [('FONT', (0, 0), (-1, -1), f['regular'], 8.5), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                 ('LINEBELOW', (0, 0), (-1, -1), 0.25, colors.HexColor('#E6E8E3')),
                 ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]
        if header:
            style += [('FONT', (0, 0), (-1, 0), f['bold'], 8.5), ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#F0F2EC'))]
        t.setStyle(TableStyle(style))
        return t

    story = [Paragraph(report['title'], s_title),
             table([[k, Paragraph(str(v), s_body)] for k, v in report_info(report)], widths=[38 * mm, 128 * mm], header=False),
             Spacer(1, 4 * mm)]

    if report['kind'] == 'group':
        story.append(Paragraph(_('Summary by student and subject'), s_h2))
        rows = [[_('Student'), _('Subject'), _('Graded'), _('Course grade'), _('Letter'), _('Result'), _c('attendance', 'Present'),
                 _c('attendance', 'Absent'), _c('attendance', 'Excused'), _('Absence')]]
        for st, rec in report['entries']:
            for cr in rec['courses']:
                rows.append([st['full_name'], '%s %s' % (cr['offering']['code'], cr['offering']['name']),
                             '%d/%d' % (cr['graded'], cr['total']), grade_text(cr), cr['letter'] or '—',
                             result_text(cr), cr['att']['present'], cr['att']['absent'], cr['att']['excused'],
                             absence_text(cr['absence'])])
            if not rec['courses']:
                rows.append([st['full_name'], _('No courses in this period'), '', '', '', '', '', '', '', ''])
        if len(rows) == 1:
            story.append(Paragraph(_('No students or courses for this group and period.'), s_muted))
        else:
            # Fit the ten columns to the landscape page width (265 mm between the margins).
            story.append(table(rows, widths=[w * doc.width / 265 for w in (32, 40, 20, 25, 20, 22, 28, 27, 22, 29)]))
        if report.get('group_summary'):
            gs = report['group_summary']
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph(_('Group average: <b>{average}</b> · Group absence: <b>{absence}</b> · Retakes required: <b>{retakes}</b> · Students: <b>{students}</b>',
                                     average=fmt_pct(gs['average']), absence=esc(absence_text(gs['absence'])), retakes=gs['retakes'],
                                     students=len(gs['students'])), s_body))

    for i, (st, rec) in enumerate(report['entries']):
        if report['kind'] == 'group':
            story.append(PageBreak())
            story.append(Paragraph(esc(st['full_name']), s_h2))
            story.append(Paragraph(esc(st.get('email', '')), s_muted))
        else:
            story.append(Paragraph(_('Overall'), s_h2))
        story.append(Paragraph(_('Overall average: <b>{average}</b>{provisional} ({letter}) · Result: <b>{result}</b> · Absence: <b>{absence}</b> · Subjects: {subjects}',
                                 average=fmt_pct(rec['average']), provisional='' if rec.get('final') else ' ' + _('provisional'),
                                 letter=rec['letter'] or '—', result=result_text(rec), absence=esc(absence_text(rec['absence'])),
                                 subjects=rec['subjects']), s_body))
        if not rec['courses']:
            story.append(Paragraph(_('No courses, grades or attendance for this period.'), s_muted))
        for cr in rec['courses']:
            o = cr['offering']
            block = [Paragraph(esc('%s — %s' % (o['code'], o['name'])), s_h3),
                     Paragraph(esc(_('Group {group} · {semester} · Teacher: {teacher} · Course grade {grade} · Letter {letter} · {result} · {absence}',
                                     group=o['group_code_snapshot'], semester=o['label'], teacher=o['teacher_name'] or '—',
                                     grade=grade_text(cr), letter=cr['letter'] or '—', result=result_text(cr),
                                     absence=absence_text(cr['absence'], cr['outcome']))
                                   + ('' if cr['structure']['complete'] else ' · ' + _('Grading structure incomplete ({total}% of 100% defined)',
                                                                                       total=num(cr['structure']['total_weight'])))), s_muted)]
            if cr['assessments']:
                rows = [[_('Assessment'), _('Category'), _('Date'), _('Earned'), _('Max'), '%', _('Weight'), _('Points')]]
                for a in cr['assessments']:
                    rows.append([a['title'], category_label(a), a['date'].isoformat() if a['date'] else '—',
                                 num(a['score']) if a['graded'] else _('Not graded'), num(a['max_score']), fmt_pct(a['pct']),
                                 (num(a['weight']) + '%') if a['counted'] else _('not counted'),
                                 num(a['contribution']) if a['graded'] and a['counted'] else '—'])
                block.append(table(rows, widths=[w * mm for w in (40, 32, 23, 19, 14, 15, 18, 17)]))
            else:
                block.append(Paragraph(_('No assessments.'), s_muted))
            if cr['lessons']:
                block.append(Spacer(1, 2 * mm))
                block.append(Paragraph(_('Attendance — Present {present} · Absent {absent} · Excused {excused}',
                                         present=cr['att']['present'], absent=cr['att']['absent'], excused=cr['att']['excused']), s_body))
                rows = [[_('Date'), _('Lesson'), _('Status')]] + [[l['lesson_date'].isoformat(), str(l['lesson_no']), status_label(l['status'])]
                                                                  for l in cr['lessons']]
                block.append(table(rows, widths=[28 * mm, 18 * mm, 32 * mm]))
            else:
                block.append(Paragraph(_('No attendance recorded.'), s_muted))
            story.append(KeepTogether(block[:3]))
            story.extend(block[3:])

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont(f['regular'], 7.5)
        canvas.setFillColor(colors.HexColor('#737870'))
        canvas.drawString(16 * mm, 9 * mm, 'SmartTrack · %s · %s' % (report['title'], _('generated {date}', date=report['generated'].strftime('%Y-%m-%d %H:%M'))))
        canvas.drawRightString(d.pagesize[0] - 16 * mm, 9 * mm, _('Page {n}', n=d.page))
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def grade_scale_text():
    """'A≥95 A-≥90 … FX≥25 F<25', built from the GPA table the grades actually use."""
    bands = [(floor, letter) for floor, letter, _p in gpa_rules.GRADE_TABLE]
    return ' '.join('%s≥%s' % (letter, num(floor)) for floor, letter in bands[:-1]) + ' %s<%s' % (bands[-1][1], num(bands[-2][0]))


def report_info(report):
    rows = [(_('Report'), _('Group report') if report['kind'] == 'group' else _('Individual student report')),
            (_('Group') if report['kind'] == 'group' else _('Student'), report['subject']),
            (_('Semester / period'), report['semester']),
            (_('Scope'), report['scope']),
            (_('Generated'), report['generated'].strftime('%Y-%m-%d %H:%M')),
            (_('Grading policy'), _('Course grade = Pre-Final 60% + Final Exam 40% (score ÷ max × weight); provisional = '
                                    'weighted % of graded work; {scale}; Pass ≥50%; warning <60%', scale=grade_scale_text())),
            (_('Absence'), _('Unexcused missed ÷ scheduled contact time × 100 (confirmed schedules); more than 30% = Retake required. Excused and unmarked classes excluded')),
            (_('Retake'), _('Recorded at semester close: absence above 30% or a final course grade below 50% (or both). The whole subject is repeated and no credits are earned for that attempt'))]
    return rows


# ------------------------------------------------------------------------- XLSX
HEAD_FILL = PatternFill('solid', fgColor='F0F2EC')
THIN = Side(style='thin', color='E6E8E3')


def _sheet(ws, header, rows, widths):
    ws.append(header)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
        c.fill = HEAD_FILL
        c.border = Border(bottom=THIN)
    for r in rows:
        ws.append(r)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    header_row = ws.max_row - len(rows)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)


def absence_text(a, outcome=None):
    """'Absence 20% · 6 of 30 contact hours · Retake required' or why there is no figure."""
    import absence
    text = '%s · %s' % (a['percent'], a['hours']) if a['state'] == 'calculated' else a['text']
    if outcome and outcome.get('recorded') and outcome.get('key') == 'retake':
        text += ' · %s (%s)' % (_('Retake required'), _(absence.REASON_LABELS[outcome.get('reason') or 'absence']).lower())
    elif a['state'] == 'calculated' and a['retake']:
        text += ' · ' + a['retake_label']
    return text


def _pct_cell(v):
    return None if v is None else float(round(v, 2))


def build_xlsx(report):
    wb = Workbook()
    ws = wb.active
    ws.title = _('Summary')
    ws.append([report['title']])
    ws['A1'].font = Font(bold=True, size=14)
    for k, v in report_info(report):
        ws.append([k, v])   # labels follow the interface language; values (names, codes) stay as stored
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
    ws.append([])
    header = [_('Student'), _('Email'), _('Subject code'), _('Subject'), _('Group'), _('Semester'), _('Teacher'), _('Graded'),
              _('Assessments'), _('Course grade %'), _('Grade status'), _('Letter'), _('Result'), _c('attendance', 'Present'),
              _c('attendance', 'Absent'), _c('attendance', 'Excused'), _('Absence %'), _('Absence status')]
    rows = []
    for st, rec in report['entries']:
        for cr in rec['courses']:
            o = cr['offering']
            rows.append([st['full_name'], st.get('email', ''), o['code'], o['name'], o['group_code_snapshot'], o['label'],
                         o['teacher_name'] or '', cr['graded'], cr['total'], _pct_cell(cr['average']),
                         {'final': _('Final'), 'provisional': _('Provisional')}.get(cr['state'], _('N/A')), cr['letter'] or '',
                         result_text(cr), cr['att']['present'], cr['att']['absent'], cr['att']['excused'],
                         _pct_cell(cr['absence']['ratio']), cr['absence']['label'] if cr['absence']['state'] != 'calculated' else (cr['absence']['retake_label'] if cr['absence']['retake'] else _('Within 30% limit'))])
        if not rec['courses']:
            rows.append([st['full_name'], st.get('email', ''), '', _('No courses in this period')] + [None] * 14)
    _sheet(ws, header, rows, [24, 28, 12, 26, 11, 14, 20, 8, 12, 13, 12, 8, 11, 9, 9, 9, 13, 20])
    ws.freeze_panes = None  # the summary sheet starts with report information, so nothing is frozen
    if not rows:
        ws.append([_('No courses, grades or attendance for this period.')])
    if report.get('group_summary'):
        gs = report['group_summary']
        ws.append([])
        ws.append([_('Group average %'), _pct_cell(gs['average'])])
        ws.append([_('Group absence %'), _pct_cell(gs['absence']['ratio'])])
        ws.append([_('Retakes required'), gs['retakes']])
        ws.append([_('Students'), len(gs['students'])])

    g = wb.create_sheet(_('Grades'))
    grows = []
    for st, rec in report['entries']:
        for cr in rec['courses']:
            for a in cr['assessments']:
                grows.append([st['full_name'], cr['offering']['code'], cr['offering']['name'], a['title'], category_label(a),
                              a['date'], float(a['score']) if a['graded'] else None, float(a['max_score']),
                              _pct_cell(a['pct']), float(a['weight']) if a['counted'] else None,
                              _pct_cell(a['contribution']) if a['graded'] and a['counted'] else None,
                              _('Graded') if a['graded'] else _('Not graded')])
    _sheet(g, [_('Student'), _('Subject code'), _('Subject'), _('Assessment'), _('Category'), _('Date'), _('Earned'), _('Max'),
               _('Percent %'), _('Weight %'), _('Weighted points'), _('Status')],
           grows, [24, 12, 26, 28, 13, 12, 9, 9, 10, 10, 14, 11])
    for row in g.iter_rows(min_row=2, min_col=6, max_col=6):
        for c in row:
            c.number_format = 'yyyy-mm-dd'

    at = wb.create_sheet(_('Attendance'))
    arows = []
    for st, rec in report['entries']:
        for cr in rec['courses']:
            for l in cr['lessons']:
                arows.append([st['full_name'], cr['offering']['code'], cr['offering']['name'], l['lesson_date'], l['lesson_no'],
                              status_label(l['status'])])
    _sheet(at, [_('Student'), _('Subject code'), _('Subject'), _('Lesson date'), _('Lesson'), _('Status')], arows, [24, 12, 26, 13, 8, 22])
    for row in at.iter_rows(min_row=2, min_col=4, max_col=4):
        for c in row:
            c.number_format = 'yyyy-mm-dd'
    for sheet in (ws, g, at):
        for row in sheet.iter_rows():
            for c in row:
                if c.alignment is None or not c.alignment.wrap_text:
                    c.alignment = Alignment(vertical='top')
    wb.properties.title = report['title']
    wb.properties.creator = 'SmartTrack'
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
