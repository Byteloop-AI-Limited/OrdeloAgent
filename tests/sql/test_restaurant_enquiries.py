from concurrent.futures import ThreadPoolExecutor

from psycopg.types.json import Jsonb
from .conftest import _connect, sql_path


def test_enquiries(db):
    db.execute(sql_path("web_rate_limit.sql").read_text())
    db.execute(sql_path("restaurant_enquiries.sql").read_text())
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('overwatch_list', '447700900871,447700900872') "
                   "ON CONFLICT (config_key) DO UPDATE SET config_value = excluded.config_value")
        db.execute("INSERT INTO restaurant_admin (phone, channels, tuid, tcid) VALUES "
                   "('447700900871','{telegram}',8801,9901), ('447700900872','{whatsapp}',8802,9902), "
                   "('447700900873','{telegram}',8803,9903)")
        db.execute("SET LOCAL ROLE service_role")
        assert db.execute("SELECT * FROM restaurant_enquiry_recipients()").fetchall() == [(9901,)]
    for role in ("anon", "authenticated"):
        assert db.execute("SELECT has_table_privilege(%s,'restaurant_enquiries','SELECT,INSERT'), "
                          "has_function_privilege(%s,'submit_restaurant_enquiry(text,jsonb)','EXECUTE'), "
                          "has_function_privilege(%s,'restaurant_enquiry_recipients()','EXECUTE')",
                          (role, role, role)).fetchone() == (False, False, False)

    def send(ip):
        data = dict(phone="447700900123", restaurant="Example", postcode="BR6 0AA",
                    town="Orpington", name="Jo Public", email="test@example.org")
        with _connect() as conn:
            return conn.execute("SELECT submit_restaurant_enquiry(%s,%s)->>'result'", (ip, Jsonb(data))).fetchone()[0]

    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(send, ["one", "two"])) == ["duplicate", "saved"]
    assert [send("one") for _ in range(5)] == ["duplicate"] * 4 + ["limited"]
    assert db.execute("SELECT count(*) FROM restaurant_enquiries WHERE phone='447700900123'").fetchone()[0] == 1


async def test_web_submission_to_recorded_telegram(db, monkeypatch):
    from unittest.mock import AsyncMock
    import config
    import httpx
    from aiogram import Bot
    from fastapi import FastAPI
    from psycopg_pool import AsyncConnectionPool
    from tests.channels.telegram.conftest import RecordingSession
    from utils_common.web_ordering import common
    from watomation.routers import web_hooks
    from .conftest import URI

    db.execute(sql_path("web_rate_limit.sql").read_text())
    db.execute(sql_path("restaurant_enquiries.sql").read_text())
    original = db.execute("SELECT config_value FROM ordelo_config WHERE config_key = 'overwatch_list'").fetchone()
    session = RecordingSession()
    monkeypatch.setattr(config, "rest_admin_bot", Bot("123456:TEST", session=session))
    monkeypatch.setenv("ORDELO_WEB_KEY", "k" * 48)
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")
    try:
        db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('overwatch_list','447700900899') "
                   "ON CONFLICT (config_key) DO UPDATE SET config_value = excluded.config_value")
        db.execute("INSERT INTO restaurant_admin (phone, channels, tuid, tcid) VALUES ('447700900899','{telegram}',8812,9912)")
        async with AsyncConnectionPool(URI, open=False) as pool:
            monkeypatch.setattr(common, "pg_settings", AsyncMock(get_pool=AsyncMock(return_value=pool)))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for _ in range(2):
                    response = await client.post("/web/restaurant-enquiries",
                        headers={"X-Ordelo-Web-Key": "k" * 48, "X-Ordelo-Visitor-Hash": "a" * 64},
                        json=dict(name="Jo Public", phone="07700900899", email="jo@example.org",
                                  restaurant="Local Test", town="Orpington", postcode="br60aa"))
                    assert response.json() == {"ok": True}
        assert db.execute("SELECT postcode FROM restaurant_enquiries WHERE phone='447700900899'").fetchall() == [("BR6 0AA",)]
        assert len(session.calls) == 1 and session.calls[0].chat_id == 9912
        assert "Local Test" in session.sent_texts[0] and session.calls[0].reply_markup is None
    finally:
        db.execute("DELETE FROM restaurant_admin WHERE phone='447700900899'")
        db.execute("DELETE FROM ordelo_config WHERE config_key='overwatch_list'")
        if original:
            db.execute("INSERT INTO ordelo_config (config_key,config_value) VALUES ('overwatch_list',%s)", original)
