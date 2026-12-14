"""SmartTrack: letter grades, grade points and GPA (single source of truth).

Grading table (percentage of the final course grade -> letter -> grade points, 4.0 scale)
    95-100 A 4.00 | 90-94 A- 3.67 | 85-89 B+ 3.33 | 80-84 B 3.00 | 75-79 B- 2.67 | 70-74 C+ 2.33
    65-69  C 2.00 | 60-64 C- 1.67 | 55-59 D+ 1.33 | 50-54 D 1.00 | 25-49 FX 0.00 | 0-24 F 0.00
  * 50 % and above is a pass; FX and F are failing grades and are different letters (both are worth 0.00 points).
  * A percentage between two bands (e.g. 94.6) takes the lower band: the letter is never rounded up.
  * FX becomes F when the Pre-Final part is below 16 of its 60 points (no resit of the exam is possible then).

GPA
  GPA = sum(grade points x course credits) / sum(course credits), rounded only for display (2 decimals, half up).
  * Eligible = finalized courses: a final course grade exists (Pre-Final 60 % + Final Exam 40 % complete), or the
    course outcome is "Retake required". Unfinished courses (no final grade yet, incomplete, withdrawn) are excluded.
  * "Retake required" (more than 30 % absence) is a failing result: the course counts as F with 0.00 points and its
    credits stay in the divisor. The numeric grade stays visible but does not change the letter or the points.
  * Failed courses stay in the GPA with 0.00 points until the subject is taken again.
  * A repeated subject: only the most recent finalized attempt counts (earlier attempts are shown as replaced). A later
    attempt that is not finalized yet does not replace anything.
  * Credits come from the course credits recorded for that attempt: the value saved when its semester was closed, or the
    value frozen on the course for closed semesters, otherwise the subject's current credits. Unknown credits are never
    guessed: a finalized course without credits makes the affected GPA "incomplete" instead of a number.
Semester GPA = the counting courses of the selected semester. Cumulative GPA = the counting courses of every semester.
"""
from i18n import N_
from decimal import Decimal, ROUND_HALF_UP

ZERO = Decimal('0')
PREFINAL_MIN_FOR_RESIT = Decimal('16')

# (lowest percentage of the band, letter, grade points)
GRADE_TABLE = (
    (Decimal('95'), 'A', Decimal('4.00')), (Decimal('90'), 'A-', Decimal('3.67')),
    (Decimal('85'), 'B+', Decimal('3.33')), (Decimal('80'), 'B', Decimal('3.00')),
    (Decimal('75'), 'B-', Decimal('2.67')), (Decimal('70'), 'C+', Decimal('2.33')),
    (Decimal('65'), 'C', Decimal('2.00')), (Decimal('60'), 'C-', Decimal('1.67')),
    (Decimal('55'), 'D+', Decimal('1.33')), (Decimal('50'), 'D', Decimal('1.00')),
    (Decimal('25'), 'FX', Decimal('0.00')), (Decimal('0'), 'F', Decimal('0.00')),
)
POINTS = {letter: points for _, letter, points in GRADE_TABLE}
FAILING = ('FX', 'F')


def _dec(value):
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


def letter_for(percent, prefinal_points=None):
    """Letter for a final course percentage (None when there is none)."""
    p = _dec(percent)
    if p is None:
        return None
    letter = 'F'
    for floor, name, _ in GRADE_TABLE:
        if p >= floor:
            letter = name
            break
    pre = _dec(prefinal_points)
    if letter == 'FX' and pre is not None and pre < PREFINAL_MIN_FOR_RESIT:
        letter = 'F'
    return letter


def points_for(letter):
    return POINTS.get(letter)


def fmt_gpa(value):
    return str(value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def fmt_credits(value):
    if value is None:
        return '—'
    text = format(_dec(value), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def course_grade(cr):
    """(letter, points, reason) of one course attempt for GPA, or None when it is not finalized.

    reason is '' for a normal final grade and 'attendance' when Retake required for absence turns the result into F.
    A retake for a low grade alone keeps its own final letter (FX or F, both 0.00 points), exactly as before."""
    if cr['outcome']['key'] == 'retake' and cr['outcome'].get('reason', 'absence') in ('absence', 'both', None):
        return 'F', POINTS['F'], 'attendance'
    if cr['state'] == 'final':
        letter = cr['letter'] or letter_for(cr['final_grade'])
        return letter, POINTS[letter], ''
    return None


def credits_of(cr):
    o = cr['offering']
    for value in (cr['outcome'].get('credits') if cr['outcome'].get('recorded') else None,
                  o.get('credits_frozen'), o.get('subject_credits')):
        if value is not None:
            return _dec(value)
    return None


def attempts(courses):
    """One row per course attempt, oldest first, with the GPA decision of each."""
    rows = []
    for cr in courses:
        o = cr['offering']
        g = course_grade(cr)
        rows.append({'cr': cr, 'offering': o, 'subject_id': o['subject_id'], 'semester_id': o['semester_id'],
                     'semester_label': o['label'], 'start': o['start_date'], 'code': o['code'], 'name': o['name'],
                     'percent': cr['percent'], 'final': cr['state'] == 'final',
                     'letter': g[0] if g else None, 'points': g[1] if g else None, 'reason': g[2] if g else '',
                     'credits': credits_of(cr), 'finalized': g is not None, 'status': '', 'counts': False})
    rows.sort(key=lambda r: (r['start'], r['offering']['id']))
    latest = {}
    for r in rows:
        if r['finalized']:
            latest[r['subject_id']] = r                     # later attempts overwrite earlier ones
    for r in rows:
        if not r['finalized']:
            r['status'] = 'unfinished'
        elif latest[r['subject_id']] is not r:
            r['status'] = 'replaced'
            r['replaced_by'] = latest[r['subject_id']]['semester_label']
        elif r['credits'] is None:
            r['status'] = 'missing_credits'
            r['counts'] = True
        else:
            r['status'] = 'counts'
            r['counts'] = True
    return rows


def gpa_of(rows):
    """GPA of the counting rows: status 'ok' | 'none' (no eligible result) | 'incomplete' (a course lacks credits)."""
    counting = [r for r in rows if r['counts']]
    missing = [r['code'] for r in counting if r['credits'] is None]
    out = {'courses': len(counting), 'value': None, 'text': '—', 'status': 'none', 'credits': ZERO, 'missing': missing}
    if not counting:
        return out
    if missing:
        out.update(status='incomplete', text=N_('Incomplete'))   # translated where shown
        return out
    credits = sum((r['credits'] for r in counting), ZERO)
    total = sum((r['points'] * r['credits'] for r in counting), ZERO)
    value = total / credits
    out.update(status='ok', value=value, text=fmt_gpa(value), credits=credits)
    return out


def summarize(courses, semester_id):
    rows = attempts(courses)
    return {'rows': rows, 'semester_rows': [r for r in rows if r['semester_id'] == semester_id],
            'semester': gpa_of([r for r in rows if r['semester_id'] == semester_id]), 'cumulative': gpa_of(rows)}


def student_gpa(c, student_id, semester_id):
    """GPA summary of one student (call only for the signed-in student's own id)."""
    import performance as perf
    offerings = perf.student_offerings(c, student_id)
    rec = perf.build_record(c, student_id, offerings)
    return summarize(rec['courses'], semester_id)
