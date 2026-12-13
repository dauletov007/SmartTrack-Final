"""List every translatable message in SmartTrack (templates and Python code).

Usage: python tools/i18n_extract.py            -> prints one JSON object {key: [files]}
Keys: plain messages as written; context messages as "context|message"; plurals as the singular form.
The localization tests use this to check that locales/ru.json covers every message.
"""
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY_FILES = ['app.py', 'academic.py', 'schedule.py', 'absence.py', 'insights.py', 'performance.py', 'reports.py',
            'charts.py', 'gpa.py', 'user_deletion.py', 'i18n.py', 'student_coach.py']
_STR = r"""(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")"""
TEMPLATE_CALL = re.compile(r"\b(_|_c|_n)\(\s*(" + _STR + r")(?:\s*,\s*(" + _STR + r"))?", re.S)


def _literal(text):
    return ast.literal_eval(text)


def from_templates():
    found = {}
    for path in sorted((ROOT / 'templates').glob('*.html')):
        for m in TEMPLATE_CALL.finditer(path.read_text(encoding='utf-8')):
            fn, a, b = m.group(1), _literal(m.group(2)), m.group(3) and _literal(m.group(3))
            if fn == '_c' and b is None:
                continue                       # dynamic message, e.g. _c('attendance', status): listed in the tests
            if fn == '_c':
                key = '%s|%s' % (a, b)
            else:
                key = a
            found.setdefault(key, set()).add(path.name)
            if fn == '_n' and b is not None:
                found.setdefault('@plural:' + a, set()).add(b)
    return found


def from_python():
    found = {}
    for name in PY_FILES:
        path = ROOT / name
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, 'attr', None)
            if fn not in ('_', 'gettext', 'N_', '_c', 'pgettext', '_n', 'ngettext') or not node.args:
                continue
            args = [a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else None for a in node.args[:2]]
            if fn in ('_c', 'pgettext'):
                if args[0] is not None and len(args) > 1 and args[1] is not None:
                    found.setdefault('%s|%s' % (args[0], args[1]), set()).add(name)
            elif args[0] is not None:
                found.setdefault(args[0], set()).add(name)
                if fn in ('_n', 'ngettext') and len(args) > 1 and args[1] is not None:
                    found.setdefault('@plural:' + args[0], set()).add(args[1])
    return found


def catalog_keys():
    keys = {}
    for part in (from_templates(), from_python()):
        for k, v in part.items():
            keys.setdefault(k, set()).update(v)
    return keys


if __name__ == '__main__':
    json.dump({k: sorted(v) for k, v in sorted(catalog_keys().items())}, sys.stdout, ensure_ascii=False, indent=1)
