import json
from pathlib import Path
from types import SimpleNamespace

from ordelo_surveys import cli
from ordelo_surveys.sim_offer import runner


def file(tmp_path):
    data = json.loads(Path('ordelo_surveys/surveys/sim-offer-bnat.example.json').read_text())
    data['recipients'] = ['file']
    path = tmp_path / 'sim.json'
    path.write_text(json.dumps(data))
    return str(path)


def test_invalid_file_is_refused(tmp_path, capsys):
    path = tmp_path / 'sim.json'
    path.write_text(json.dumps({'kind': 'sim_offer', 'slug': 'sim'}))
    assert cli.main([str(path), '--send']) == 2
    assert 'Invalid simulated offer' in capsys.readouterr().err


def test_refuse_remind(tmp_path):
    assert cli.main([file(tmp_path), '--remind']) == 2
    assert cli.main([file(tmp_path), '--retry-failed']) == 2


def test_dry_run_riders_replace_file_and_no_send(tmp_path, monkeypatch, capsys):
    seen = []
    async def eligible(refs):
        seen.extend(refs)
        return runner.Eligibility(['new'], {'bad': 'unknown'})
    monkeypatch.setattr(runner, 'eligible', eligible)
    monkeypatch.setattr(cli, '_surveys', lambda: SimpleNamespace())
    monkeypatch.setattr(cli, '_bot', lambda *a: (_ for _ in ()).throw(AssertionError('sent')))
    assert cli.main([file(tmp_path), '--dry-run', '--riders', 'new', 'bad']) == 0
    assert seen == ['new', 'bad']
    assert 'skipped:unknown' in capsys.readouterr().out
    seen.clear()
    assert cli.main([file(tmp_path)], rider_ids=['new']) == 0
    assert seen == ['new']


def test_send_creates_distinct_runs_and_report(tmp_path, monkeypatch, survey_db, capsys):
    survey_db.add_rider('new', 11)
    async def eligible(refs):
        return runner.Eligibility(list(refs), {})
    class Bot:
        async def send_message(self, chat, body, **kwargs):
            return SimpleNamespace(message_id=42)
    async def finish(self):
        await self.store.close_survey(self.survey_id)
    async def close_bot(bot):
        pass
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setattr(runner, 'eligible', eligible)
    monkeypatch.setattr(runner.Runner, 'run_until_final', finish)
    monkeypatch.setattr(cli, '_bot', lambda key: Bot())
    monkeypatch.setattr(cli, '_close_bot', close_bot)
    path = file(tmp_path)
    assert cli.main([path, '--send', '--riders', 'new']) == 0
    assert cli.main([path, '--send', '--riders', 'new']) == 0
    surveys = list(survey_db.surveys.values())
    assert len(surveys) == 2 and surveys[0]['slug'] != surveys[1]['slug']
    assert all('<' not in s['definition']['sim_offer']['order_number'] for s in surveys)
    assert cli.main([path, '--report']) == 0
    assert surveys[1]['slug'] in capsys.readouterr().out
