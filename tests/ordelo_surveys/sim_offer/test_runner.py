from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from ordelo_surveys.sim_offer.runner import Runner, eligible

pytestmark = pytest.mark.asyncio

SIM = {'order_number': 'BNAT-TEST-07', 'restaurant': {'name': 'A', 'address': 'B'},
       'dropoff': {'name': 'C', 'address': 'D'}, 'distance_miles': '1', 'payout': '2',
       'pickup_in_minutes': 25, 'vehicle_type': 'car', 'reminder_offsets_secs': [10, 20, 30, 45, 60],
       'close_after_secs': 90, 'accept_flip_secs': 7}


class Clock:
    def __init__(self): self.time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    def now(self): return self.time
    async def sleep(self, secs): self.time += timedelta(seconds=secs)


class Store:
    def __init__(self): self.rows = {}; self.closed = False
    async def mark_sent(self, sid, ref, ids):
        self.rows[ref] = {'recipient_ref': ref, 'tcid': int(ref), 'message_ids': ids.copy(), 'sent_at': clock.now().isoformat(), 'answers': {}}
        return 'ok'
    async def mark_failed(self, *args): return 'ok'
    async def mark_reminded(self, sid, ref, ids): self.rows[ref]['message_ids'].update(ids); return 'ok'
    async def read_answers(self, slug):
        return SimpleNamespace(result='ok', recipients=list(self.rows.values()), survey={'survey_id': 1, 'definition': {'sim_offer': SIM}})
    async def close_survey(self, sid): self.closed = True; return 'closed'


class Bot:
    def __init__(self): self.messages = []; self.edits = []; self.deleted = []; self.error = None
    async def send_message(self, chat, body, **kw):
        self.messages.append((chat, body, kw)); return SimpleNamespace(message_id=len(self.messages))
    async def edit_message_text(self, body, **kw):
        if self.error: raise ValueError(self.error)
        self.edits.append((body, kw))
    async def delete_message(self, chat, message_id): self.deleted.append((chat, message_id))


clock = None


@pytest.fixture
def setup():
    global clock
    clock = Clock(); store = Store(); bot = Bot(); run = Runner('test', 1, SIM, bot, store, clock)
    return clock, store, bot, run


async def start(run, *refs):
    await run.send_all([SimpleNamespace(recipient_ref=str(x), tcid=x) for x in refs])


async def test_cadence_and_final_close(setup):
    clock, store, bot, run = setup
    await start(run, 1)
    await run.run_until_final()
    assert len(bot.messages) == 6 and len(bot.deleted) == 5
    assert store.closed and run.riders['1'].state == 'taken'
    assert all(set(msg[2]) == {'reply_markup'} for msg in bot.messages)


async def test_independent_accept_and_latest_due(setup):
    clock, store, bot, run = setup
    await start(run, 1, 2)
    clock.time += timedelta(seconds=25)
    await run.tick()
    assert run.riders['1'].reminders_sent == run.riders['2'].reminders_sent == 2
    store.rows['1']['answers'] = {'offer': {'opt': 'accept'}}
    await run.tick()
    assert run.riders['1'].state == 'accepted'
    clock.time += timedelta(seconds=8)
    await run.tick()
    assert run.riders['1'].state == 'taken' and run.riders['2'].reminders_sent == 3
    store.rows['2']['answers'] = {'offer': {'opt': 'decline'}}
    await run.tick()
    assert run.riders['2'].state == 'taken'


async def test_resume_and_finalise(setup):
    clock, store, bot, run = setup
    await start(run, 1)
    clock.time += timedelta(seconds=46)
    await run.tick()
    resumed = await Runner.resume('test', bot, store, clock)
    assert resumed.riders['1'].reminders_sent == 4
    await resumed.finalise_open()
    assert store.closed and resumed.riders['1'].state == 'taken'


async def test_deleted_and_not_modified(setup):
    clock, store, bot, run = setup
    await start(run, 1, 2)
    store.rows['1']['answers'] = {'offer': {'opt': 'decline'}}
    store.rows['2']['answers'] = {'offer': {'opt': 'decline'}}
    bot.error = 'message is not modified'
    await run.tick()
    assert all(r.state == 'taken' for r in run.riders.values())
    run.riders['1'].state = 'open'; bot.error = 'message to edit not found'
    await run.tick()
    assert run.riders['1'].state == 'failed'


async def test_eligibility():
    rows = [{'rider_id': '1', 'channel': 'telegram', 'tuid': 1, 'tcid': 1},
            {'rider_id': '2', 'channel': 'whatsapp', 'tuid': 2, 'tcid': 2},
            {'rider_id': '3', 'channel': 'telegram', 'tuid': None, 'tcid': 3},
            {'rider_id': '4', 'channel': 'telegram', 'tuid': 4, 'tcid': 4}]
    async def active(ref, *, touch):
        assert touch is False
        return ref == '4'
    result = await eligible(['1', '2', '3', '4', '5'], select=lambda ids: rows, active=active)
    assert result.eligible == ['1']
    assert result.skipped == {'2': 'not_telegram', '3': 'not_linked', '4': 'on_live_job', '5': 'unknown'}
