"""Gemini (free tier) settings and the shared request helper used by the AI Assistant (assistant.py)."""
import json
import os
import re
from decimal import ROUND_CEILING

import httpx

import performance

# Gemini API, free tier only: requests are sent only for allowlisted demo accounts (see app.assistant_ai_allowed).
API_URL = 'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
DEFAULT_MODEL = 'gemini-3.5-flash-lite'
MODEL_NAME = re.compile(r'[a-z0-9][a-z0-9.-]{0,63}')


class CoachUnavailable(Exception):
    """The configured provider did not return usable advice."""


def api_key():
    return os.getenv('GEMINI_API_KEY', '').strip()


def model_name():
    """SMARTTRACK_AI_MODEL may name another model; anything that is not a plain model id falls back to the default."""
    name = os.getenv('SMARTTRACK_AI_MODEL', '').strip()
    return name if MODEL_NAME.fullmatch(name) else DEFAULT_MODEL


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


def _ask(instructions, contents, key):
    """One generateContent request. Returns the answer text or raises CoachUnavailable."""
    try:
        response = httpx.post(
            API_URL.format(model=model_name()),
            headers={'x-goog-api-key': key},
            json={
                'systemInstruction': {'parts': [{'text': instructions}]},
                'contents': contents,
                # Room for full step-by-step answers (the limit includes the model's minimal thinking tokens).
                'generationConfig': {'maxOutputTokens': 2048},
            },
            timeout=20.0,
        )
        response.raise_for_status()
        candidates = response.json().get('candidates') or []
        # A blocked prompt has no candidates; a cut-off or filtered answer has a finishReason other than STOP.
        if candidates and candidates[0].get('finishReason') == 'STOP':
            advice = '\n'.join(
                part['text'] for part in candidates[0]['content']['parts']
                if isinstance(part.get('text'), str) and not part.get('thought')
            ).strip()
            if advice:
                return advice
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise CoachUnavailable from exc
    raise CoachUnavailable
