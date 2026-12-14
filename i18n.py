"""SmartTrack interface translations (English and Russian).

How it works
------------
* Message ids are the English interface strings themselves (the gettext convention), so a template stays readable
  and a missing translation always falls back to correct English: ``_('Save')``.
* ``locales/ru.json`` maps each English message id to its Russian text. ``locales/en.json`` only holds entries whose
  English differs from the id: context-specific strings and plural forms.
* Context (the same English word, different Russian): ``_c('status', 'Open')`` looks up ``"status|Open"``.
* Plurals: ``_n('{n} student', '{n} students', n)``. In ``ru.json`` the entry for the singular id is a list of the
  three Russian forms ``[one, few, many]`` (1 студент, 2 студента, 5 студентов).
* Interpolation uses ``{name}`` placeholders: ``_('Group {code} is full', code=g)``. Missing values are left as is.
* The language of the current request lives in a context variable set by ``LanguageMiddleware`` from the session,
  so templates, macros and backend handlers all translate without passing ``lang`` around.

Only interface text is translated. Stored values (names, course titles, codes, grades) are never passed through
these functions, and internal codes (roles, statuses) are translated only where they are displayed.
"""
import json
import re
import string
from contextvars import ContextVar
from datetime import date, datetime, time
from pathlib import Path

LANGUAGES = ('en', 'ru')
DEFAULT_LANGUAGE = 'en'
LOCALE_DIR = Path(__file__).resolve().parent / 'locales'

_current = ContextVar('smarttrack_language', default=DEFAULT_LANGUAGE)


def _load(lang):
    path = LOCALE_DIR / ('%s.json' % lang)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    return {k: v for k, v in data.items() if not k.startswith('@')}   # "@meta" style keys are comments


CATALOGS = {lang: _load(lang) for lang in LANGUAGES}


def reload_catalogs():
    for lang in LANGUAGES:
        CATALOGS[lang] = _load(lang)


def normalize(lang):
    return lang if lang in LANGUAGES else DEFAULT_LANGUAGE


def get_language():
    return _current.get()


def set_language(lang):
    """Set the language for the current context; returns a token for ``reset_language``."""
    return _current.set(normalize(lang))


def reset_language(token):
    _current.reset(token)


class use_language:
    """``with use_language('ru'):`` — translate a block (reports, tests) in a given language."""

    def __init__(self, lang):
        self.lang, self.token = lang, None

    def __enter__(self):
        self.token = set_language(self.lang)
        return self

    def __exit__(self, *exc):
        reset_language(self.token)


class _SafeDict(dict):
    def __missing__(self, key):
        return '{' + key + '}'


_FORMATTER = string.Formatter()


def _interpolate(text, values):
    if not values:
        return text
    try:
        return _FORMATTER.vformat(text, (), _SafeDict(values))
    except (ValueError, IndexError):          # a stray brace in a translation must never break a page
        return text


def _lookup(key, lang=None):
    lang = lang or get_language()
    value = CATALOGS.get(lang, {}).get(key)
    if value is None and lang != DEFAULT_LANGUAGE:
        value = CATALOGS[DEFAULT_LANGUAGE].get(key)
    return value


def gettext(message, **values):
    """Translate an interface string; English (the id itself) when no translation exists."""
    if not message:
        return message
    text = _lookup(message)
    if not isinstance(text, str):
        text = message
    return _interpolate(text, values)


def N_(message):
    """Mark a string for translation without translating it yet.

    Used for messages that are computed once and translated where they are shown, e.g. a read-only reason
    that code also compares or adjusts. Show it with ``_(value)``.
    """
    return message


# Fixed English values that the application itself writes into the database (never user input).
# They stay stored in English and are translated only when shown; anything else is shown exactly as stored.
STORED_SYSTEM_TEXT = frozenset([N_('initial assignment')])


def stored_text(value):
    """Show a stored value: translate it only when it is one of the application's own fixed texts."""
    return gettext(value) if value in STORED_SYSTEM_TEXT else value


_REVISION_LABELS = {'Category': N_('Category'), 'Name': N_('Name'), 'Max score': N_('Max score'), 'Weight': N_('Weight')}
_REVISION_VALUES = {'Pre-Final': N_('Pre-Final'), 'Final Exam': N_('Final Exam'), 'not configured': N_('not configured'),
                    'none': N_('none')}


def revision_text(text):
    """Show a stored assessment change summary ("Category: Pre-Final → Final Exam; Name: A → B") in the interface
    language. Labels and system values are translated; names and numbers entered by teachers stay unchanged."""
    if not text:
        return text
    out = []
    for part in text.split('; '):
        if part == 'Description changed':
            out.append(gettext('Description changed'))
            continue
        label, sep, rest = part.partition(': ')
        if sep and label in _REVISION_LABELS and ' → ' in rest:
            old, new = rest.split(' → ', 1)
            if label != 'Name':
                old, new = (gettext(_REVISION_VALUES[v]) if v in _REVISION_VALUES else v for v in (old, new))
            out.append('%s: %s → %s' % (gettext(_REVISION_LABELS[label]), old, new))
        else:
            out.append(part)
    return '; '.join(out)


def pgettext(context, message, **values):
    """Translate a string that needs context, e.g. ``_c('status', 'Open')`` (Открыт) vs the button (Открыть)."""
    text = _lookup('%s|%s' % (context, message))
    if not isinstance(text, str):
        text = gettext(message)
        return _interpolate(text, values)
    return _interpolate(text, values)


def plural_index(lang, n):
    """Index of the plural form: English [one, other]; Russian [one, few, many]."""
    try:
        number = float(n)
    except (TypeError, ValueError):
        number = 0
    if lang == 'ru':
        if number != int(number):
            return 1                       # 1,5 часа
        i = abs(int(number))
        if i % 10 == 1 and i % 100 != 11:
            return 0
        if 2 <= i % 10 <= 4 and not 12 <= i % 100 <= 14:
            return 1
        return 2
    return 0 if number == 1 else 1


def ngettext(singular, plural, n, /, **values):
    """Plural-aware translation. ``{n}`` is always available in the text."""
    lang = get_language()
    forms = CATALOGS.get(lang, {}).get(singular)
    if isinstance(forms, list) and forms:
        text = forms[min(plural_index(lang, n), len(forms) - 1)]
    else:
        text = singular if plural_index(DEFAULT_LANGUAGE, n) == 0 else plural
    values.setdefault('n', n)
    return _interpolate(text, values)


_ = gettext
_n = ngettext
_c = pgettext


# --- Dates -----------------------------------------------------------------------------------------------------------

WEEKDAYS = {
    'en': ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'],
    'ru': ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье'],
}
WEEKDAYS_SHORT = {
    'en': ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'],
    'ru': ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'],
}
MONTHS = {
    'en': ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October',
           'November', 'December'],
    # Genitive case: the form used after a day number ("12 сентября").
    'ru': ['января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля', 'августа', 'сентября', 'октября',
           'ноября', 'декабря'],
}
MONTHS_SHORT = {
    'en': ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'],
    'ru': ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'],
}


def weekday_name(index, short=False, lang=None):
    lang = normalize(lang or get_language())
    return (WEEKDAYS_SHORT if short else WEEKDAYS)[lang][int(index) % 7]


_DATE_CODES = re.compile(r'%[aAbBdeYymHMS%]')


def format_date(value, fmt='%d %b %Y', lang=None):
    """strftime with translated weekday and month names (%a %A %b %B); numbers are unchanged.

    Accepts a date, a datetime or a Unix timestamp. Returns '—' for an empty value."""
    if value is None or value == '':
        return '—'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            value = datetime.fromtimestamp(int(value))
        except (OverflowError, OSError, ValueError):
            return '—'
    if isinstance(value, time):
        return value.strftime(re.sub(r'%[aAbBdeYym]', '', fmt).strip(' ,.') or '%H:%M')
    if not isinstance(value, (date, datetime)):
        return str(value)
    lang = normalize(lang or get_language())

    def code(match):
        c = match.group(0)[1]
        if c == 'a':
            return WEEKDAYS_SHORT[lang][value.weekday()]
        if c == 'A':
            return WEEKDAYS[lang][value.weekday()]
        if c == 'b':
            return MONTHS_SHORT[lang][value.month - 1]
        if c == 'B':
            return MONTHS[lang][value.month - 1]
        if c == 'e' or (c == 'd' and lang == 'ru'):
            return str(value.day)                      # "3 сентября", not "03 сентября"
        if c == '%':
            return '%'
        return value.strftime('%' + c)
    return _DATE_CODES.sub(code, fmt)


# --- Stored codes shown to people (the codes themselves never change) ------------------------------------------------

ROLE_LABELS = {'admin': 'Administrator', 'teacher': 'Teacher', 'student': 'Student', 'parent': 'Parent'}
_STATUS_SPECIAL = {'active': 'open', 'pending_approval': 'awaiting approval', 'pending_email': 'email unverified'}


def role_label(role):
    """'teacher' -> 'Teacher' / 'Преподаватель'. Unknown codes are shown as they are."""
    english = ROLE_LABELS.get(role)
    return pgettext('role', english) if english else (role or '')


def status_label(code):
    """Badge text for a status code ('pending_approval' -> 'Awaiting approval' / 'Ожидает одобрения')."""
    code = (code or '').lower()
    english = _STATUS_SPECIAL.get(code, code.replace('_', ' ')).capitalize()
    return pgettext('status', english)


# Activity log: stored action codes get a readable label at display time. The stored rows (codes and their English
# details) are never rewritten, so history stays exactly as recorded.
AUDIT_AREAS = {'account': 'Account', 'assessment': 'Assessment', 'attendance': 'Attendance', 'enrollment': 'Enrollment',
               'grade': 'Grade', 'group': 'Group', 'offering': 'Course', 'report': 'Report', 'retake': 'Retake',
               'schedule': 'Schedule', 'semester': 'Semester', 'subject': 'Subject', 'user': 'User'}
ACTION_LABELS = {
    'assessment.created': 'Assessment created', 'assessment.updated': 'Assessment updated',
    'assessment.deleted': 'Assessment deleted', 'attendance.saved': 'Attendance saved',
    'attendance.edited': 'Attendance corrected', 'enrollment.created': 'Student enrolled individually',
    'enrollment.withdrawn': 'Student withdrawn from the course', 'grade.created': 'Grade entered',
    'grade.edited': 'Grade corrected', 'group.created': 'Group created', 'group.deleted': 'Group deleted',
    'group.bulk_import': 'Students imported', 'group.member_added': 'Student added to the group',
    'group.member_transferred': 'Student transferred to the group', 'group.member_removed': 'Student removed from the group',
    'group.request_approved': 'Join request approved', 'group.request_rejected': 'Join request rejected',
    'offering.created': 'Course created', 'offering.teacher_replaced': 'Teacher replaced',
    'offering.archived': 'Course archived', 'offering.restored': 'Course restored',
    'group.member_unchanged': 'Student already in the group',
    'report.generated': 'Report generated', 'retake.enrolled': 'Retake enrollment', 'retake.reconciled': 'Retakes reconciled',
    'schedule.confirmed': 'Schedule confirmed', 'schedule.unconfirmed': 'Schedule unconfirmed',
    'schedule.slot_saved': 'Weekly class saved', 'schedule.slot_removed': 'Weekly class removed',
    'schedule.session_cancelled': 'Class cancelled', 'schedule.session_moved': 'Class moved',
    'schedule.session_restored': 'Class restored', 'semester.created': 'Semester created',
    'semester.updated': 'Semester updated', 'semester.opened': 'Semester opened', 'semester.closed': 'Semester closed',
    'semester.reopened': 'Semester reopened', 'semester.set_current': 'Current semester set',
    'subject.created': 'Subject created', 'subject.updated': 'Subject updated', 'subject.archived': 'Subject archived',
    'subject.restored': 'Subject restored', 'user.deleted': 'User deleted', 'block': 'Account blocked',
    'unblock': 'Account unblocked', 'approve_teacher': 'Teacher approved', 'reject_teacher': 'Teacher rejected',
    'revoke_teacher': 'Teacher approval revoked', 'issue_teacher': 'Teacher approval code issued',
    'change_role': 'Role changed',
}


def audit_area(code):
    area = code.split('.')[0] if code and '.' in code else 'account'
    english = AUDIT_AREAS.get(area)
    return pgettext('audit area', english) if english else area


def action_label(code):
    """Readable, translated label of a stored activity code; an unknown code is shown in a readable form."""
    english = ACTION_LABELS.get(code or '')
    if english:
        return pgettext('audit', english)
    tail = (code or '').split('.', 1)[-1]
    return tail.replace('_', ' ').capitalize()


def install(env):
    """Make the translation helpers available in every Jinja template and macro."""
    env.globals.update(stored_text=stored_text, revision_text=revision_text, _=gettext, _n=ngettext, _c=pgettext, weekday_name=weekday_name, role_label=role_label,
                       status_label=status_label, action_label=action_label, audit_area=audit_area)
    env.filters['ldate'] = format_date


class LanguageMiddleware:
    """Pure ASGI middleware: reads the language from the session (it must run inside SessionMiddleware)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] not in ('http', 'websocket'):
            return await self.app(scope, receive, send)
        session = scope.get('session') or {}
        token = set_language(session.get('lang', DEFAULT_LANGUAGE))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_language(token)
