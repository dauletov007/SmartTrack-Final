"""Shared test setup.

Safety: the development/production DATABASE_URL (from .env / start-env.sh) is removed
before the app is imported, so no test can ever read or write it. Database-backed tests
run only against SMARTTRACK_TEST_DATABASE_URL, whose database name must contain "test".
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ORIGINAL_DATABASE_URL = os.environ.get('DATABASE_URL', '')
os.environ['DATABASE_URL'] = ''
os.environ['DEVELOPMENT_EMAIL'] = '1'
for key in ('SMTP_HOST', 'SMTP_USER', 'SMTP_PASSWORD', 'ADMIN_EMAIL', 'EMAIL_PROVIDER', 'BREVO_API_KEY', 'RESEND_API_KEY',
            'EMAIL_FROM', 'EMAIL_FROM_NAME', 'DEMO_MODE', 'DEMO_LOGIN_EMAILS', 'DEMO_ACCESS_EXPIRES', 'DEMO_ACCOUNTS_PASSWORD',
            'GEMINI_API_KEY', 'OPENAI_API_KEY', 'SMARTTRACK_AI_MODEL'):
    os.environ.pop(key, None)


def pytest_configure(config):
    config.addinivalue_line('markers', 'nodb: test does not need the PostgreSQL test database')
