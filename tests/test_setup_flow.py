"""Admin management navigation regression tests (no setup wizard)."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import app
from fastapi.testclient import TestClient

def test_admin_management_templates_compile():
    for filename in ('app.html','academic_admin.html','academic_courses.html','academic_groups.html','academic_semesters.html',
                     'academic_assessments.html','academic_teachers.html','admin_users.html','admin_activity.html'):
        app.tpl.env.get_template(filename)


def test_sidebar_navigation_is_role_aware_and_not_a_guide():
    shell=(Path(app.ROOT)/'templates'/'app.html').read_text()
    for path in ('/academic/admin','/academic/courses','/academic/groups','/academic/semesters','/academic/teachers',
                 '/academic/assessments','/admin/users','/admin/activity',              # admin
                 '/academic/my-grade-history','/profile',                                # student / shared
                 '/academic/my-attendance','/academic/reports','/academic/teacher/compare'):
        assert path in shell,path
    # Teachers manage attendance, assessments and grades inside each course (My Courses), not from the sidebar.
    for path in ('/academic/teacher/assessments','/academic/teacher/gradebook','/academic/teacher/attendance'):
        assert path not in shell,path
    assert 'Setup guide' not in shell and 'Step 1' not in shell
    # Stage 2: groups are assigned by administrators only, so students have no My Group page in the sidebar.
    assert '/academic/my-group' not in shell


def test_legacy_setup_is_protected():
    assert TestClient(app.app).get('/academic/setup').status_code==403


def test_assignment_form_has_labelled_fields_and_prerequisite_hint():
    html=(Path(app.ROOT)/'templates/academic_courses.html').read_text()
    for label in ('for="as-subject">{{ _(\'Subject\') }}','for="as-semester">{{ _(\'Semester\') }}','for="as-group">{{ _(\'Group\') }}',
                  'for="as-teacher">{{ _(\'Teacher\') }}','name="subject_id"','name="semester_id"','name="group_id"','name="teacher_id"',
                  "_('Assign Course')"):
        assert label in html,label
    assert '{% if missing %}' in html and "'disabled' if missing" in html


def test_no_setup_guide_template():
    assert not (Path(app.ROOT)/'templates/academic_setup.html').exists()
