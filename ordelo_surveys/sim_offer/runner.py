"""Drive survey-backed offer cards. See definition.py, render.py, router.py and report.py.

Database objects: t_survey RPCs through ordelo_surveys.storage (ordelo_datamodels/telegram/t_surveys.sql);
read-only rider_master and rider_threads.active_for_rider(touch=False) for eligibility.
The CLI owns this loop; no work is scheduled in the bot server.
"""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from aiogram.exceptions import TelegramRetryAfter
from loguru import logger

from . import render


class Clock:
    def now(self):
        return datetime.now(timezone.utc)

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


class SimStore(Protocol):
    async def read_answers(self, slug): ...
    async def mark_sent(self, survey_id, ref, ids): ...
    async def mark_reminded(self, survey_id, ref, ids): ...
    async def mark_failed(self, survey_id, ref, error, ids): ...
    async def close_survey(self, survey_id): ...


class Bot(Protocol):
    async def send_message(self, chat_id, text, **kwargs): ...
    async def edit_message_text(self, text, **kwargs): ...
    async def delete_message(self, chat_id, message_id): ...


@dataclass
class Eligibility:
    eligible: list[str]
    skipped: dict[str, str]


async def eligible(refs, *, select=None, active=None):
    refs = list(dict.fromkeys(map(str, refs)))
    if select is None:
        from config import client_ordelo
        def select(ids):
            return client_ordelo.table('rider_master').select('rider_id,channel,tuid,tcid').in_('rider_id', ids).execute().data
    if active is None:
        from ordelo.agents.rider_threads import active_for_rider
        active = active_for_rider
    rows = await asyncio.to_thread(select, refs) if refs else []
    by_id = {str(r['rider_id']): r for r in rows}
    ok, skipped = [], {}
    for ref in refs:
        row = by_id.get(ref)
        if row is None:
            skipped[ref] = 'unknown'
        elif not row.get('tuid') or not row.get('tcid'):
            skipped[ref] = 'not_linked'
        elif row.get('channel') != 'telegram':
            skipped[ref] = 'not_telegram'
        elif await active(ref, touch=False):
            skipped[ref] = 'on_live_job'
        else:
            ok.append(ref)
    return Eligibility(ok, skipped)


def _date(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


@dataclass
class RiderRun:
    ref: str
    tcid: int
    latest_msg_id: int
    sent_at: datetime
    reminders_sent: int = 0
    state: str = 'open'
    accepted_at: datetime | None = None


class Runner:
    def __init__(self, slug, survey_id, sim, bot, store, clock=None):
        self.slug, self.survey_id, self.sim, self.bot, self.store = slug, survey_id, sim, bot, store
        self.clock = clock or Clock()
        self.riders = {}
        self.errors = []
        self.resumed = False

    async def _call(self, fn, *args, **kwargs):
        while True:
            try:
                return await fn(*args, **kwargs)
            except TelegramRetryAfter as exc:
                await self.clock.sleep(exc.retry_after)

    async def send_all(self, recipients):
        for recipient in recipients:
            ref, tcid = recipient.recipient_ref, recipient.tcid
            sent_at = self.clock.now()
            message = None
            try:
                message = await self._call(self.bot.send_message, tcid, render.card_html(self.sim, sent_at), reply_markup=render.sim_offer_kb(self.survey_id))
                result = await self.store.mark_sent(self.survey_id, ref, {'offer': message.message_id})
                if result != 'ok':
                    raise RuntimeError('mark_sent: ' + str(result))
                self.riders[ref] = RiderRun(ref, tcid, message.message_id, sent_at)
                print(f'{ref}: sent')
            except Exception as exc:
                self.errors.append(ref)
                logger.warning('sim offer send/record failed for {}: {}', ref, type(exc).__name__)
                # A delivered but unrecorded card must never be silently resent.
                if message is None:
                    await self.store.mark_failed(self.survey_id, ref, type(exc).__name__, {})
                else:
                    print(f'UNRECORDED {ref}: chat={tcid} message={message.message_id}')
            await self.clock.sleep(0.05)

    async def _edit(self, rider, reason):
        try:
            await self._call(self.bot.edit_message_text, render.closed_card_html(self.sim, rider.sent_at, reason), chat_id=rider.tcid, message_id=rider.latest_msg_id, reply_markup=None)
            return True
        except Exception as exc:
            if 'message is not modified' in str(exc).lower():
                return True
            logger.warning('sim offer edit failed for {}: {}', rider.ref, type(exc).__name__)
            self.errors.append(rider.ref)
            rider.state = 'failed'
            return False

    async def tick(self, now=None):
        now = now or self.clock.now()
        try:
            report = await self.store.read_answers(self.slug)
            if report.result != 'ok':
                raise RuntimeError('Cannot read survey answers')
            self._read_failures = 0
        except Exception as exc:
            # One transient read error must not end a 90 s run: skip this tick, give up after 5 in a row.
            self._read_failures = getattr(self, '_read_failures', 0) + 1
            logger.warning('sim offer answers read failed ({}): {}', self._read_failures, type(exc).__name__)
            if self._read_failures >= 5:
                raise
            return
        rows = {str(r['recipient_ref']): r for r in report.recipients}
        for rider in self.riders.values():
            if rider.state in ('taken', 'failed'):
                continue
            row = rows.get(rider.ref, {})
            answer = (row.get('answers') or {}).get('offer') or {}
            opt = answer.get('opt')
            if self.resumed and (now - rider.sent_at).total_seconds() >= self.sim['close_after_secs']:
                if await self._edit(rider, 'taken'):
                    rider.state = 'taken'
                    print(f'{rider.ref}: taken')
            elif opt == 'decline':
                if await self._edit(rider, 'taken'):
                    rider.state = 'taken'
                    print(f'{rider.ref}: taken')
            elif opt == 'accept':
                if rider.state != 'accepted':
                    if not await self._edit(rider, 'accepted'):
                        continue
                    rider.state = 'accepted'
                    rider.accepted_at = now
                    print(f'{rider.ref}: accepted')
                if (now - rider.accepted_at).total_seconds() >= self.sim['accept_flip_secs']:
                    if await self._edit(rider, 'taken'):
                        rider.state = 'taken'
                        print(f'{rider.ref}: taken')
            elif (now - rider.sent_at).total_seconds() >= self.sim['close_after_secs']:
                if await self._edit(rider, 'taken'):
                    rider.state = 'taken'
                    print(f'{rider.ref}: taken')
            else:
                elapsed = (now - rider.sent_at).total_seconds()
                due = [i for i, offset in enumerate(self.sim['reminder_offsets_secs'], 1) if elapsed >= offset]
                n = max(due, default=0)
                if n > rider.reminders_sent:
                    try:
                        notice = f'⏰ Still open · reminder {n} of {len(self.sim["reminder_offsets_secs"])}'
                        msg = await self._call(self.bot.send_message, rider.tcid, render.card_html(self.sim, rider.sent_at, notice), reply_markup=render.sim_offer_kb(self.survey_id))
                        old = rider.latest_msg_id
                        rider.latest_msg_id, rider.reminders_sent = msg.message_id, n
                        result = await self.store.mark_reminded(self.survey_id, rider.ref, {f'offer#{n}': msg.message_id})
                        if result != 'ok':
                            raise RuntimeError('mark_reminded: ' + str(result))
                        try:
                            await self._call(self.bot.delete_message, rider.tcid, old)
                        except Exception:
                            logger.warning('could not delete old sim offer for {}', rider.ref)
                        print(f'{rider.ref}: reminded {n}')
                    except Exception as exc:
                        logger.warning('sim offer reminder failed for {}: {}', rider.ref, type(exc).__name__)
                        self.errors.append(rider.ref)
                        # Never strand a live card: close it as taken (best effort), then stop handling this rider.
                        await self._edit(rider, 'taken')
                        rider.state = 'failed'
                    await self.clock.sleep(0.05)

    async def run_until_final(self):
        while any(r.state not in ('taken', 'failed') for r in self.riders.values()):
            await self.tick()
            if any(r.state not in ('taken', 'failed') for r in self.riders.values()):
                await self.clock.sleep(1)
        await self.store.close_survey(self.survey_id)

    @classmethod
    async def resume(cls, slug, bot, store, clock=None):
        report = await store.read_answers(slug)
        if report.result != 'ok':
            raise ValueError('unknown run')
        survey = report.survey
        runner = cls(slug, survey['survey_id'], survey['definition']['sim_offer'], bot, store, clock)
        runner.resumed = True
        for row in report.recipients:
            ids = row.get('message_ids') or {}
            if not row.get('sent_at') or not row.get('tcid') or not ids.get('offer'):
                continue
            numbered = [(int(k.split('#')[1]), v) for k, v in ids.items() if k.startswith('offer#') and k.split('#')[1].isdigit()]
            n, mid = max(numbered, default=(0, ids['offer']))
            runner.riders[str(row['recipient_ref'])] = RiderRun(str(row['recipient_ref']), row['tcid'], mid, _date(row['sent_at']), n)
        return runner

    async def finalise_open(self):
        for rider in self.riders.values():
            if rider.state not in ('taken', 'failed') and await self._edit(rider, 'taken'):
                rider.state = 'taken'
        await self.store.close_survey(self.survey_id)


async def send_all(runner, recipients):
    return await runner.send_all(recipients)


async def tick(runner, now=None):
    return await runner.tick(now)


async def run_until_final(runner):
    return await runner.run_until_final()


async def resume(slug, bot, store, clock=None):
    return await Runner.resume(slug, bot, store, clock)


async def finalise_open(slug, bot, store, clock=None):
    runner = await resume(slug, bot, store, clock)
    await runner.finalise_open()
    return runner
