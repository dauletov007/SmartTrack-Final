"""Public branding guard: the site and the repository use only the SmartTrack name.

The institution identifiers are assembled from fragments so this file does not contain them itself.
Runs without a database.
"""
import re
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app

ROOT = Path(__file__).resolve().parents[1]
BANNED = re.compile('|'.join([r'\b' + 's' + 'du' + r'\b', 's' + 'du' + r'[._-]', 'sul' + 'eyman', 'süle' + 'yman', 'dem' + 'irel',
                              'сул' + 'ейман', 'дем' + 'ирел', r'\b' + 'с' + 'ду' + r'\b', r'\.' + 'ed' + 'u' + r'\b']), re.I)
SKIP = {'get-pip.py'}                       # third-party installer, not SmartTrack content


def tracked_text_files():
    names = subprocess.run(['git', 'ls-files'], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split('\n')
    for name in filter(None, names):
        path = ROOT / name
        if name in SKIP or path.suffix in ('.ttf', '.png', '.jpg', '.ico', '.pdf') or not path.is_file():
            continue
        yield name, path.read_text(encoding='utf-8', errors='ignore')


@pytest.mark.nodb
def test_repository_files_use_only_smarttrack_branding():
    hits = [(name, m.group(0)) for name, text in tracked_text_files() for m in BANNED.finditer(text)]
    assert hits == []


@pytest.mark.nodb
def test_commit_messages_use_only_smarttrack_branding():
    log = subprocess.run(['git', 'log', '--format=%B'], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert BANNED.findall(log) == []


@pytest.mark.nodb
@pytest.mark.parametrize('path', ['/', '/login', '/register', '/forgot', '/verify?email=a%40b.example', '/reset'])
def test_public_pages_are_branded_smarttrack_only(path):
    page = TestClient(app.app).get(path).text
    assert BANNED.findall(page) == []
    assert '<title>' in page and 'SmartTrack' in re.search(r'<title>(.*?)</title>', page, re.S).group(1)
