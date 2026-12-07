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


def num(v):
    if v is None:
        return ''
    text = format(v, 'f') if not isinstance(v, (int, float)) else str(v)
    return text.rstrip('0').rstrip('.') if '.' in text else text


def yesno(v):
    return '—' if v is None else ('Pass' if v else 'Fail')


def result_text(r):
    """Pass/Fail only for a final grade; otherwise 'In progress' (provisional) or '—'."""
    if r.get('passed') is not None:
        return yesno(r['passed'])
    return 'In progress' if r.get('average') is not None else '—'


def grade_text(cr):
    """Final course grade (points out of 100) or the provisional percentage, labelled."""
    if cr.get('final_grade') is not None:
        return '%s / 100 (final)' % num(cr['final_grade'])
    if cr.get('provisional') is not None:
        return '%s (provisional)' % fmt_pct(cr['provisional'])
    return 'N/A'


def category_label(a):
    return {'prefinal': 'Pre-Final', 'final': 'Final Exam'}.get(a.get('category'), 'Not configured')


def status_label(s):
    return {'present': 'Present', 'absent': 'Absent', 'excused': 'Excused'}.get(s, s)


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

    def table(rows, widths=None, header=True):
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
        story.append(Paragraph('Summary by student and subject', s_h2))
        rows = [['Student', 'Subject', 'Graded', 'Course grade', 'Letter', 'Result', 'Present', 'Absent', 'Excused', 'Absence']]
        for st, rec in report['entries']:
            for cr in rec['courses']:
                rows.append([st['full_name'], '%s %s' % (cr['offering']['code'], cr['offering']['name']),
                             '%d/%d' % (cr['graded'], cr['total']), grade_text(cr), cr['letter'] or '—',
                             result_text(cr), cr['att']['present'], cr['att']['absent'], cr['att']['excused'],
                             absence_text(cr['absence'])])
            if not rec['courses']:
                rows.append([st['full_name'], 'No courses in this period', '', '', '', '', '', '', '', ''])
        if len(rows) == 1:
            story.append(Paragraph('No students or courses for this group and period.', s_muted))
        else:
            story.append(table(rows))
        if report.get('group_summary'):
            gs = report['group_summary']
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph('Group average: <b>%s</b> · Group absence: <b>%s</b> · Retakes required: <b>%d</b> · Students: <b>%d</b>'
                                   % (fmt_pct(gs['average']), absence_text(gs['absence']), gs['retakes'], len(gs['students'])), s_body))

    for i, (st, rec) in enumerate(report['entries']):
        if report['kind'] == 'group':
            story.append(PageBreak())
            story.append(Paragraph(st['full_name'], s_h2))
            story.append(Paragraph(st.get('email', ''), s_muted))
        else:
            story.append(Paragraph('Overall', s_h2))
        story.append(Paragraph('Overall average: <b>%s</b>%s (%s) · Result: <b>%s</b> · Absence: <b>%s</b> · Subjects: %d'
                               % (fmt_pct(rec['average']), '' if rec.get('final') else ' provisional', rec['letter'] or '—',
                                  result_text(rec),
                                  absence_text(rec['absence']), rec['subjects']), s_body))
        if not rec['courses']:
            story.append(Paragraph('No courses, grades or attendance for this period.', s_muted))
        for cr in rec['courses']:
            o = cr['offering']
            block = [Paragraph('%s — %s' % (o['code'], o['name']), s_h3),
                     Paragraph('Group %s · %s · Teacher: %s · Course grade %s · Letter %s · %s · %s%s'
                               % (o['group_code_snapshot'], o['label'], o['teacher_name'] or '—', grade_text(cr),
                                  cr['letter'] or '—', result_text(cr), absence_text(cr['absence'], cr['outcome']),
                                  '' if cr['structure']['complete'] else ' · Grading structure incomplete (%s%% of 100%% defined)'
                                  % num(cr['structure']['total_weight'])), s_muted)]
            if cr['assessments']:
                rows = [['Assessment', 'Category', 'Date', 'Earned', 'Max', '%', 'Weight', 'Points']]
                for a in cr['assessments']:
                    rows.append([a['title'], category_label(a), a['date'].isoformat() if a['date'] else '—',
                                 num(a['score']) if a['graded'] else 'Not graded', num(a['max_score']), fmt_pct(a['pct']),
                                 (num(a['weight']) + '%') if a['counted'] else 'not counted',
                                 num(a['contribution']) if a['graded'] and a['counted'] else '—'])
                block.append(table(rows, widths=[50 * mm, 22 * mm, 20 * mm, 18 * mm, 14 * mm, 14 * mm, 16 * mm, 14 * mm]))
            else:
                block.append(Paragraph('No assessments.', s_muted))
            if cr['lessons']:
                block.append(Spacer(1, 2 * mm))
                block.append(Paragraph('Attendance — Present %d · Absent %d · Excused %d'
                                       % (cr['att']['present'], cr['att']['absent'], cr['att']['excused']), s_body))
                rows = [['Date', 'Lesson', 'Status']] + [[l['lesson_date'].isoformat(), str(l['lesson_no']), status_label(l['status'])]
                                                         for l in cr['lessons']]
                block.append(table(rows, widths=[28 * mm, 18 * mm, 28 * mm]))
            else:
                block.append(Paragraph('No attendance recorded.', s_muted))
            story.append(KeepTogether(block[:3]))
            story.extend(block[3:])

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont(f['regular'], 7.5)
        canvas.setFillColor(colors.HexColor('#737870'))
        canvas.drawString(16 * mm, 9 * mm, 'SmartTrack · %s · generated %s' % (report['title'], report['generated'].strftime('%Y-%m-%d %H:%M')))
        canvas.drawRightString(d.pagesize[0] - 16 * mm, 9 * mm, 'Page %d' % d.page)
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def report_info(report):
    rows = [('Report', 'Group report' if report['kind'] == 'group' else 'Individual student report'),
            ('Group' if report['kind'] == 'group' else 'Student', report['subject']),
            ('Semester / period', report['semester']),
            ('Scope', report['scope']),
            ('Generated', report['generated'].strftime('%Y-%m-%d %H:%M')),
            ('Grading policy', 'Course grade = Pre-Final 60% + Final Exam 40% (score ÷ max × weight); provisional = '
                               'weighted % of graded work; A≥90 B≥80 C≥70 D≥60 E≥50 F<50; Pass ≥50%; warning <60%'),
            ('Absence', 'Unexcused missed ÷ scheduled contact time × 100 (confirmed schedules); more than 30% = Retake required. Excused and unmarked classes excluded')]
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
    text = a['text'].replace('Absence ', '', 1) if a['state'] == 'calculated' else a['text']
    if a['state'] == 'calculated' and a['retake']:
        text += ' · Retake required'
    return text


def _pct_cell(v):
    return None if v is None else float(round(v, 2))


def build_xlsx(report):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Summary'
    ws.append([report['title']])
    ws['A1'].font = Font(bold=True, size=14)
    for k, v in report_info(report):
        ws.append([k, v])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
    ws.append([])
    header = ['Student', 'Email', 'Subject code', 'Subject', 'Group', 'Semester', 'Teacher', 'Graded', 'Assessments',
              'Course grade %', 'Grade status', 'Letter', 'Result', 'Present', 'Absent', 'Excused', 'Absence %', 'Absence status']
    rows = []
    for st, rec in report['entries']:
        for cr in rec['courses']:
            o = cr['offering']
            rows.append([st['full_name'], st.get('email', ''), o['code'], o['name'], o['group_code_snapshot'], o['label'],
                         o['teacher_name'] or '', cr['graded'], cr['total'], _pct_cell(cr['average']),
                         {'final': 'Final', 'provisional': 'Provisional'}.get(cr['state'], 'N/A'), cr['letter'] or '',
                         result_text(cr), cr['att']['present'], cr['att']['absent'], cr['att']['excused'],
                         _pct_cell(cr['absence']['ratio']), cr['absence']['label'] if cr['absence']['state'] != 'calculated' else ('Retake required' if cr['absence']['retake'] else 'Within 30% limit')])
        if not rec['courses']:
            rows.append([st['full_name'], st.get('email', ''), '', 'No courses in this period'] + [None] * 14)
    _sheet(ws, header, rows, [24, 28, 12, 26, 11, 14, 20, 8, 12, 13, 12, 8, 11, 9, 9, 9, 13, 20])
    ws.freeze_panes = None  # the summary sheet starts with report information, so nothing is frozen
    if not rows:
        ws.append(['No courses, grades or attendance for this period.'])
    if report.get('group_summary'):
        gs = report['group_summary']
        ws.append([])
        ws.append(['Group average %', _pct_cell(gs['average'])])
        ws.append(['Group absence %', _pct_cell(gs['absence']['ratio'])])
        ws.append(['Retakes required', gs['retakes']])
        ws.append(['Students', len(gs['students'])])

    g = wb.create_sheet('Grades')
    grows = []
    for st, rec in report['entries']:
        for cr in rec['courses']:
            for a in cr['assessments']:
                grows.append([st['full_name'], cr['offering']['code'], cr['offering']['name'], a['title'], category_label(a),
                              a['date'], float(a['score']) if a['graded'] else None, float(a['max_score']),
                              _pct_cell(a['pct']), float(a['weight']) if a['counted'] else None,
                              _pct_cell(a['contribution']) if a['graded'] and a['counted'] else None,
                              'Graded' if a['graded'] else 'Not graded'])
    _sheet(g, ['Student', 'Subject code', 'Subject', 'Assessment', 'Category', 'Date', 'Earned', 'Max', 'Percent %',
               'Weight %', 'Weighted points', 'Status'],
           grows, [24, 12, 26, 28, 13, 12, 9, 9, 10, 10, 14, 11])
    for row in g.iter_rows(min_row=2, min_col=6, max_col=6):
        for c in row:
            c.number_format = 'yyyy-mm-dd'

    at = wb.create_sheet('Attendance')
    arows = []
    for st, rec in report['entries']:
        for cr in rec['courses']:
            for l in cr['lessons']:
                arows.append([st['full_name'], cr['offering']['code'], cr['offering']['name'], l['lesson_date'], l['lesson_no'],
                              status_label(l['status'])])
    _sheet(at, ['Student', 'Subject code', 'Subject', 'Lesson date', 'Lesson', 'Status'], arows, [24, 12, 26, 13, 8, 11])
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
