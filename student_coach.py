"""Prepare student-safe academic summaries and request study advice."""
import json
import os
from decimal import ROUND_CEILING

import httpx

import performance

API_URL = 'https://api.openai.com/v1/responses'
DEFAULT_MODEL = 'gpt-4.1-mini'
COOLDOWN_SECONDS = 60


class CoachUnavailable(Exception):
    """The configured provider did not return usable advice."""


def api_key():
    return os.getenv('OPENAI_API_KEY', '').strip()


def exam_target(course):
    """Minimum final exam percentage, if the final is the only ungraded component."""
    structure = course['structure']
    final = structure['final']
    if (not structure['complete'] or final['score'] is not None
            or not performance.counts_toward_grade(final)
            or final['weight'] != performance.FINAL_WEIGHT
            or course['graded_weight'] != performance.PREFINAL_WEIGHT
            or course['graded_counted'] != course['counted'] - 1):
        return None

    needed = max(performance.PASS_THRESHOLD - course['earned'], performance.ZERO)
    percent = needed * performance.HUNDRED / performance.FINAL_WEIGHT
    return float(percent.quantize(performance.dec('0.1'), rounding=ROUND_CEILING))


def study_context(record):
    """Return the model data and a separate, local mapping to course titles."""
    relevant = [course for course in record['courses']
                if course['average'] is not None or any(course['att'].values())]
    relevant.sort(key=lambda course: not (course['low_grade'] or course['low_attendance']))
    summaries, titles = [], []
    for number, course in enumerate(relevant[:20], start=1):
        offering = course['offering']
        titles.append(offering['name'])
        summaries.append({
            'course_number': number,
            'grade_percent': round(float(course['average']), 2) if course['average'] is not None else None,
            'grade_state': course['state'],
            'attendance': course['att'],
            'low_grade': course['low_grade'],
            'low_attendance': course['low_attendance'],
            'course_open': (offering['semester_status'] == 'active' and offering['status'] == 'active'
                            and offering['archived_at'] is None),
            'final_exam_percent_needed_to_pass': exam_target(course),
        })
    return summaries, titles


def generate_advice(summaries, language, key):
    response_language = 'Russian' if language == 'ru' else 'English'
    instructions = (
        f'You are the SmartTrack study assistant. Write in {response_language}, in plain text. '
        'Use only the supplied academic aggregates. Explain up to three priorities with practical next steps. '
        'Refer to courses by course number. A provisional grade is not a final grade. '
        'A missing value means unknown. Never calculate a grade, invent a number, deadline or course policy. '
        'If a final exam target is supplied, it is a percentage, and a target over 100 is unreachable '
        'through that exam alone. For closed courses give advice for future study, not for changing past grades. '
        'Keep the response under 180 words.'
    )
    try:
        response = httpx.post(
            API_URL,
            headers={'Authorization': f'Bearer {key}'},
            json={
                'model': os.getenv('SMARTTRACK_AI_MODEL', '').strip() or DEFAULT_MODEL,
                'instructions': instructions,
                'input': json.dumps(summaries),
                'max_output_tokens': 450,
                'store': False,
            },
            timeout=12.0,
        )
        response.raise_for_status()
        result = response.json()
        if result.get('status') == 'completed':
            advice = '\n'.join(
                part['text'] for item in result['output'] if item['type'] == 'message'
                for part in item['content'] if part['type'] == 'output_text'
            ).strip()
            if advice:
                return advice
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise CoachUnavailable from exc
    raise CoachUnavailable
