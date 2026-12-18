"""Format survey-backed offer outcomes for cli.py; runner.py owns sending.

Reads the t_survey_report result from ordelo_surveys.storage (t_surveys.sql).
"""
from collections import Counter
from datetime import datetime


def _date(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def format_report(report, sim, skipped=None):
    lines = [f"Run {report.survey.get('slug')} ({'OPEN' if report.survey.get('is_open') else 'CLOSED'})",
             'rider | result | tapped at | seconds | reminder at tap']
    counts = Counter()
    for row in report.recipients:
        answer = (row.get('answers') or {}).get('offer') or {}
        opt = answer.get('opt')
        state = {'accept': 'accepted', 'decline': 'declined'}.get(opt)
        if not state:
            state = 'failed' if row.get('send_state') == 'failed' else 'no response'
        counts[state] += 1
        at, sent = answer.get('at'), row.get('sent_at')
        seconds, reminder = '-', '-'
        if at and sent:
            seconds = round((_date(at) - _date(sent)).total_seconds(), 1)
            ids = row.get('message_ids') or {}
            reminder = max((n for n, offset in enumerate(sim['reminder_offsets_secs'], 1)
                            if seconds >= offset and f'offer#{n}' in ids), default=0)
        lines.append(f"{row['recipient_ref']} | {state} | {at or '-'} | {seconds} | {reminder}")
    for ref, reason in (skipped or {}).items():
        counts['skipped'] += 1
        lines.append(f'{ref} | skipped:{reason} | - | - | -')
    lines.append('Totals: ' + ', '.join(f'{k}={v}' for k, v in sorted(counts.items())))
    return '\n'.join(lines)
