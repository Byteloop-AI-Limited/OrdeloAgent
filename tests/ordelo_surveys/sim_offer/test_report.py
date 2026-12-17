from types import SimpleNamespace

from ordelo_surveys.sim_offer.report import format_report


def test_report_counts_and_reminder_at_tap():
    report = SimpleNamespace(survey={'slug': 'run', 'is_open': False}, recipients=[
        {'recipient_ref': 'a', 'sent_at': '2026-01-01T00:00:00+00:00',
         'answers': {'offer': {'opt': 'accept', 'at': '2026-01-01T00:00:25+00:00'}},
         'message_ids': {'offer': 1, 'offer#2': 2, 'offer#3': 3}},
        {'recipient_ref': 'b', 'send_state': 'failed'}])
    text = format_report(report, {'reminder_offsets_secs': [10, 20, 30]}, {'c': 'unknown'})
    assert 'accepted | 2026-01-01T00:00:25+00:00 | 25.0 | 2' in text
    assert 'failed=1' in text and 'skipped=1' in text
