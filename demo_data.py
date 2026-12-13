"""Build the exam-commission demo database: a separate, fictional copy of SmartTrack's academic structure.

    DATABASE_URL=<separate demo database> DEMO_ACCOUNTS_PASSWORD=<strong temporary password> python3 demo_data.py

Safety:
- It refuses to touch a database that already has users, unless that database was made by this script (it holds the
  demo_environment marker) and --reset is given. A production database is therefore never changed.
- Every person, email address and mark is fictional. Nothing is read from or copied out of any other database.
- No email is sent: the login codes needed to drive the app are captured in memory.
- The commission password is read from DEMO_ACCOUNTS_PASSWORD and never printed or stored in plain text. All other
  fictional accounts get random passwords that nobody knows.

Everything is created through SmartTrack's own pages (in-process), so the same validation, schedules, grading, GPA,
attendance and retake rules apply as on the real site.
"""
import argparse
import html
import os
import re
import secrets
import sys
import time
from datetime import date, timedelta

DOMAIN = 'smarttrack-demo.example'          # reserved .example domain: never a real mailbox
ADMIN = 'admin@' + DOMAIN
TEACHER = 'teacher@' + DOMAIN
STUDENT = 'student@' + DOMAIN
PARENT = 'parent@' + DOMAIN
COMMISSION = (ADMIN, TEACHER, STUDENT, PARENT)

FIRST = ['Aru', 'Bek', 'Dana', 'Erlan', 'Gulnar', 'Ilyas', 'Kamila', 'Marat', 'Nurlan', 'Saule', 'Timur', 'Zarina',
         'Ali', 'Asel', 'Daniyar', 'Madina', 'Olzhas', 'Raushan', 'Sanzhar', 'Togzhan']
LAST = ['Demo', 'Testova', 'Sampleuly', 'Fictive', 'Mockova', 'Example', 'Specimen', 'Placeholder']
SUBJECTS = [('MATH101', 'Mathematics', 5, 60), ('CS101', 'Programming Basics', 5, 30),
            ('ENG101', 'Academic English', 3, 30), ('DB201', 'Database Systems', 5, 30), ('PHYS101', 'Physics', 4, 30)]
GROUPS = ['IS-2401', 'CS-2401']


class SeedError(RuntimeError):
    pass


def check_password(pw):
    if len(pw) < 12 or not re.search(r'[A-Za-z]', pw) or not re.search(r'\d', pw):
        raise SeedError('DEMO_ACCOUNTS_PASSWORD must be at least 12 characters with letters and digits.')


def prepare_database(app, reset):
    """Refuse anything that is not an empty database or an earlier demo database; then create the schema and marker."""
    with app.db() as c:
        has_users = c.execute("SELECT to_regclass('public.users') AS t").fetchone()['t'] and \
            c.execute('SELECT 1 FROM users LIMIT 1').fetchone()
        marked = app.is_demo_database()
        if has_users and not marked:
            raise SeedError('This database already has users and is not a SmartTrack demo database. Nothing was changed. '
                            'Point DATABASE_URL at a new, empty database.')
        if marked and not reset:
            raise SeedError('This demo database is already filled. Run again with --reset to rebuild it from scratch.')
        if marked:
            for r in c.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall():
                c.execute('DROP TABLE IF EXISTS "%s" CASCADE' % r['tablename'])
    app.setup()
    with app.db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS demo_environment(created_at BIGINT NOT NULL, note TEXT NOT NULL)')
        c.execute('INSERT INTO demo_environment(created_at,note) VALUES(%s,%s)',
                  (app.now(), 'Fictional exam-commission demo data created by demo_data.py'))


class Client:
    """One signed-in browser session against the app, in-process (FastAPI TestClient)."""

    def __init__(self, app, outbox, email, password):
        from fastapi.testclient import TestClient
        self.c = TestClient(app.app)
        page = self.c.get('/login').text
        r = self.c.post('/login', data={'email': email, 'password': password, 'csrf_token': token_of(page)},
                        follow_redirects=False)
        if r.headers.get('location') == '/login/code':
            code = re.search(r'login code is: (\d{6})', outbox[-1]).group(1)
            page = self.c.get('/login/code').text
            r = self.c.post('/login/code', data={'code': code, 'csrf_token': token_of(page)}, follow_redirects=False)
        if r.headers.get('location') != '/dashboard':
            raise SeedError('Could not sign in as %s' % email)
        self.token = token_of(self.c.get('/dashboard').text)

    def submit(self, path, data, referer='/academic'):
        payload = dict(data, csrf_token=self.token)
        r = self.c.post(path, data=payload, follow_redirects=False,
                        headers={'referer': 'http://testserver' + referer, 'accept': 'text/html'})
        if r.status_code != 303:
            raise SeedError('%s failed with HTTP %d' % (path, r.status_code))
        page = self.c.get(r.headers['location'], headers={'accept': 'text/html'}).text
        err = re.search(r'<div class="alert">(.*?)</div>', page, re.S)
        if err:
            raise SeedError('%s: %s' % (path, html.unescape(re.sub('<[^>]+>', '', err.group(1))).strip()))


def token_of(text):
    return re.search(r'name="csrf_token"\s+value="([^"]+)"', text).group(1)


def monday(d):
    return d - timedelta(days=d.weekday())


def build(app, commission_password, students_per_group=20, today=None, log=print):
    today = today or date.today()
    outbox = []
    app.send_mail = lambda to, subject, body, secret=False: outbox.append(body)   # nothing leaves this process
    passwords = {}

    def user(email, role, name):
        pw = commission_password if email in COMMISSION else secrets.token_urlsafe(24)
        passwords[email] = pw
        with app.db() as c:
            uid = c.execute('''INSERT INTO users(email,password_hash,full_name,role,verified,teacher_status,created_at)
                VALUES(%s,%s,%s,%s,TRUE,%s,%s) RETURNING id''',
                            (email, app.pwd_hash(pw), name, role, 'approved' if role == 'teacher' else 'none',
                             app.now())).fetchone()['id']
            c.execute('INSERT INTO profiles(user_id) VALUES(%s)', (uid,))
        return uid

    def q(sql, args=()):
        with app.db() as c:
            return c.execute(sql, args).fetchall()

    def last_id(table):
        return q('SELECT max(id) AS id FROM %s' % table)[0]['id']

    user(ADMIN, 'admin', 'Demo Administrator')
    teachers = [user(TEACHER, 'teacher', 'Demo Teacher')] + [
        user('teacher%d@%s' % (i, DOMAIN), 'teacher', 'Teacher %s %s' % (FIRST[i], LAST[i % 8])) for i in range(1, 5)]
    students = [user(STUDENT, 'student', 'Demo Student')] + [
        user('student%02d@%s' % (i, DOMAIN), 'student', '%s %s %02d' % (FIRST[i % 20], LAST[i % 8], i))
        for i in range(1, students_per_group * len(GROUPS) + 2)]
    parent = user(PARENT, 'parent', 'Demo Parent')
    others = [user('parent%02d@%s' % (i, DOMAIN), 'parent', 'Parent %s %02d' % (LAST[i % 8], i)) for i in range(1, 5)]
    with app.db() as c:
        # The demo parent follows the demo student and a sibling in the other group (listed second: children are ordered by
        # name); the other parents follow one child each.
        for p, s in [(parent, students[0]), (parent, students[students_per_group + min(3, students_per_group - 1)])] + \
                [(p, students[(3 + 5 * i) % len(students)]) for i, p in enumerate(others)]:
            c.execute('INSERT INTO parent_links(parent_id,student_id,linked_at) VALUES(%s,%s,%s)', (p, s, app.now()))

    admin = Client(app, outbox, ADMIN, commission_password)
    for code, name, credits, hours in SUBJECTS:
        admin.submit('/academic/subject', {'code': code, 'name': name, 'credits': str(credits), 'contact_hours': str(hours)})
    subjects = [r['id'] for r in q('SELECT id FROM subjects ORDER BY id')]
    for g in GROUPS:
        admin.submit('/academic/group', {'group_code': g})
    groups = [r['id'] for r in q('SELECT id FROM academic_groups ORDER BY id')]
    for i, s in enumerate(students[:students_per_group * len(GROUPS)]):
        admin.submit('/academic/group/member', {'student_id': s, 'group_id': groups[i // students_per_group]})
    # The last student(s) have no group yet: something for the commission to assign.

    def semester(label, term, start, subject_idx, unconfirmed=None):
        admin.submit('/academic/semester', {'label': label, 'term': term, 'start_date': start.isoformat(),
                                            'teaching_weeks': '15', 'activate': '1'})
        sem = q('SELECT id FROM semesters WHERE label=%s', (label,))[0]['id']
        offerings = {}
        for gi, g in enumerate(groups):
            for k, si in enumerate(subject_idx):
                t = teachers[k]
                admin.submit('/academic/offering', {'subject_id': subjects[si], 'semester_id': sem, 'group_id': g,
                                                    'teacher_id': t}, referer='/academic/courses')
                o = last_id('course_offerings')
                offerings[(gi, k)] = (o, t)
                room = 'R-%d0%d' % (gi + 1, k + 1)
                slot = {'offering_id': o, 'slot_id': '', 'weekday': (k + gi * 2) % 5, 'start_time': '09:00',
                        'end_time': '10:50', 'room': room, 'class_type': 'lecture', 'week_from': 1, 'week_to': 15,
                        'week_pattern': 'all'}
                ref = '/academic/schedule/%d' % o
                admin.submit('/academic/schedule/slot', slot, referer=ref)
                if k == 0:
                    admin.submit('/academic/schedule/slot', dict(slot, weekday=(gi * 2 + 3) % 5, start_time='11:00',
                                                                 end_time='12:30', class_type='practice', room=room + 'P'),
                                 referer=ref)
                if (gi, k) != unconfirmed:
                    admin.submit('/academic/schedule/confirm', {'offering_id': o, 'action': 'confirm', 'acknowledge': '1'},
                                 referer=ref)
        return sem, offerings

    teacher_clients = {}

    def as_teacher(t):
        if t not in teacher_clients:
            email = q('SELECT email FROM users WHERE id=%s', (t,))[0]['email']
            teacher_clients[t] = Client(app, outbox, email, passwords[email])
        return teacher_clients[t]

    def roster(o):
        return [r['student_id'] for r in q('''SELECT gm.student_id FROM course_offerings o JOIN group_memberships gm
            ON gm.group_id=o.group_id AND gm.until_at IS NULL WHERE o.id=%s ORDER BY 1''', (o,))]

    def fill(offerings, final, upto):
        for (gi, k), (o, t) in offerings.items():
            tc = as_teacher(t)
            ids = []
            for title, cat, w in (('Midterm 1', 'prefinal', '30'), ('Midterm 2', 'prefinal', '30'), ('Final Exam', 'final', '40')):
                tc.submit('/academic/assessment', {'offering_id': o, 'category': cat, 'title': title, 'max_score': '100',
                                                   'weight': w})
                ids.append(last_id('assessments'))
            studs = roster(o)

            def score(s, base):
                return str(max(0, min(100, base + (s * 37 + gi * 11 + k * 5) % 41 - 20)))
            tc.submit('/academic/grades', {'assessment_id': ids[0], 'student_id': studs, 'score': [score(s, 74) for s in studs]})
            some = studs[:-2]                                  # two students still missing Midterm 2
            tc.submit('/academic/grades', {'assessment_id': ids[1], 'student_id': some, 'score': [score(s + 3, 72) for s in some]})
            if final:
                tc.submit('/academic/grades', {'assessment_id': ids[2], 'student_id': studs, 'score': [score(s + 5, 76) for s in studs]})
            sessions = q("""SELECT id FROM class_sessions WHERE offering_id=%s AND status='scheduled' AND session_date<%s
                            ORDER BY session_date, start_time""", (o, upto))
            for n, cs in enumerate(sessions):
                marks = {}
                for i, s in enumerate(studs):
                    h = (s * 13 + n * 7 + k) % 100
                    heavy = i % 10 == 2                        # two students per course miss many classes (retake)
                    marks['status-%d' % s] = 'absent' if (heavy and n % 5 < 2) or h < 6 else ('excused' if h < 9 else 'present')
                tc.submit('/academic/session/%d/attendance' % cs['id'], marks, referer='/academic/session/%d' % cs['id'])

    # Closed spring semester (final results, GPA history, retakes), current autumn semester, draft next spring.
    spring = monday(today - timedelta(weeks=46))
    sem_past, past = semester('Spring %d' % spring.year, 'spring', spring, [0, 1, 2, 3])
    fill(past, final=True, upto=spring + timedelta(weeks=17))
    log('Closed semester filled')
    autumn = monday(today - timedelta(weeks=13))
    sem_cur, cur = semester('Autumn %d' % autumn.year, 'autumn', autumn, [0, 4, 3, 1], unconfirmed=(1, 3))
    admin.submit('/academic/semester/status', {'semester_id': sem_past, 'status': 'closed'}, referer='/academic/semesters')
    admin.submit('/academic/semester/status', {'semester_id': sem_cur, 'status': 'current'}, referer='/academic/semesters')
    # Classes up to yesterday are marked; today's and later classes are left for the commission.
    fill(cur, final=False, upto=today)
    nxt = monday(autumn + timedelta(weeks=21))
    admin.submit('/academic/semester', {'label': 'Spring %d' % nxt.year, 'term': 'spring', 'start_date': nxt.isoformat(),
                                        'teaching_weeks': '15'})
    o = cur[(1, 0)][0]
    later = q("SELECT id FROM class_sessions WHERE offering_id=%s AND session_date>%s ORDER BY session_date LIMIT 1", (o, today))
    if later:
        admin.submit('/academic/schedule/session/status', {'session_id': later[0]['id'], 'action': 'cancel',
                                                           'reason': 'Teacher at a conference'}, referer='/academic/schedule/%d' % o)
    with app.db() as c:
        # The demo accounts start fresh: no login codes, attempts or sessions are left behind by the build.
        c.execute('DELETE FROM codes')
        c.execute('DELETE FROM login_attempts')
    counts = {t: q('SELECT count(*) AS n FROM %s' % t)[0]['n'] for t in
              ('users', 'course_offerings', 'class_sessions', 'grades', 'attendance_records', 'course_outcomes', 'retake_enrollments')}
    log('Demo data ready: ' + ', '.join('%s %d' % kv for kv in counts.items()))
    return counts


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--reset', action='store_true', help='rebuild an existing demo database (made by this script) from scratch')
    args = ap.parse_args()
    password = os.getenv('DEMO_ACCOUNTS_PASSWORD', '')
    try:
        check_password(password)
        if not os.getenv('DATABASE_URL'):
            raise SeedError('Set DATABASE_URL to the separate demo database.')
        for k in ('EMAIL_PROVIDER', 'BREVO_API_KEY', 'RESEND_API_KEY', 'SMTP_HOST'):
            os.environ.pop(k, None)                      # never send real email while building
        import app
        started = time.time()
        prepare_database(app, args.reset)
        build(app, password)
        print('Done in %d s. Commission accounts: %s (password: the value of DEMO_ACCOUNTS_PASSWORD).'
              % (time.time() - started, ', '.join(COMMISSION)))
    except SeedError as e:
        print('demo_data.py: ' + str(e), file=sys.stderr)
        sys.exit(2)


if __name__ == '__main__':
    main()
