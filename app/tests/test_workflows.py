"""Exercise GymBuddy through its HTTP entry points with an isolated database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hmac
import json
import os
from uuid import uuid4
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from app import main
from app.config import settings
from app.database import Base, get_db
from app.routers.webhooks import whatsapp_service
from app.services.ai_engine import ai_engine


@pytest.fixture
def client(tmp_path, monkeypatch):
    postgres_url = os.environ.get("GYMBUDDY_TEST_POSTGRES_URL")
    if postgres_url:
        schema = f"gymbuddy_test_{uuid4().hex}"
        admin = create_engine(postgres_url)
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
        engine = create_engine(postgres_url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine(f"sqlite:///{tmp_path / 'gymbuddy.db'}")
    monkeypatch.setattr(ai_engine, "_openai_client", None)
    monkeypatch.setattr(ai_engine, "_gemini_model", None)
    sessions = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "init_db", lambda: Base.metadata.create_all(engine))
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "admin_api_key", "")
    monkeypatch.setattr(settings, "gym_timezone", "Asia/Kolkata")
    monkeypatch.setattr(settings, "manager_phone", "")

    def test_db():
        with sessions() as session:
            yield session

    main.app.dependency_overrides[get_db] = test_db
    try:
        with TestClient(main.app) as test_client:
            yield test_client
    finally:
        main.app.dependency_overrides.clear()
        engine.dispose()
        if postgres_url:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
            admin.dispose()


def create_class(client, *, name="Yoga Basics", when=None, capacity=1, duration=45):
    when = when or datetime.now(timezone.utc) + timedelta(days=1)
    result = client.post("/api/v1/classes/", json={
        "name": name, "class_type": "yoga", "trainer_name": "QA Trainer",
        "scheduled_at": when.isoformat(), "capacity": capacity, "duration_mins": duration,
    })
    assert result.status_code == 201, result.text
    return result.json()["id"]


def create_member(client, index):
    phone = f"91987654{index:04d}"
    result = client.post("/api/v1/members/", json={"phone": phone, "name": f"QA Member {index}"})
    assert result.status_code == 201, result.text
    return phone


def reserve(client, class_id, phone):
    result = client.post("/api/v1/classes/book", json={"member_phone": phone, "class_id": class_id})
    assert result.status_code == 200, result.text
    return result.json()


def cancel(client, class_id, phone):
    return client.request("DELETE", f"/api/v1/classes/{class_id}/cancel", json={"member_phone": phone})


def bookings(client, phone):
    return client.get(f"/api/v1/classes/member/{phone}/bookings").json()["bookings"]


def test_booking_capacity_overlap_waitlist_and_class_cancellation(client):
    start = datetime.now(timezone.utc) + timedelta(days=1)
    class_id = create_class(client, when=start)
    same_time = create_class(client, name="Overlap Yoga", when=start + timedelta(minutes=25))
    first, second, third, fourth = [create_member(client, i) for i in range(1, 5)]

    assert reserve(client, class_id, first)["status"] == "booked"
    assert not reserve(client, class_id, first)["success"]
    assert "overlapping" in reserve(client, same_time, first)["error"]
    assert reserve(client, class_id, second)["waitlist_position"] == 1
    assert reserve(client, class_id, third)["waitlist_position"] == 2
    assert cancel(client, class_id, second).is_success
    assert bookings(client, third)[0]["waitlist_position"] == 1
    assert reserve(client, class_id, fourth)["waitlist_position"] == 2
    assert cancel(client, class_id, first).is_success
    assert bookings(client, third)[0]["status"] == "booked"
    assert bookings(client, fourth)[0]["waitlist_position"] == 1

    assert client.delete(f"/api/v1/classes/{class_id}").is_success
    details = client.get(f"/api/v1/classes/{class_id}").json()
    assert details["booked"] == details["waitlist"] == 0
    assert bookings(client, third) == bookings(client, fourth) == []


def test_concurrent_reservations_cannot_take_the_same_seat(client):
    class_id = create_class(client)
    phones = [create_member(client, index) for index in range(10, 16)]
    with ThreadPoolExecutor(max_workers=len(phones)) as pool:
        results = list(pool.map(lambda phone: reserve(client, class_id, phone), phones))
    assert [r["status"] for r in results].count("booked") == 1
    assert sorted(r["waitlist_position"] for r in results if r["status"] == "waitlist") == [1, 2, 3, 4, 5]


def test_concurrent_reservations_cannot_double_book_one_member(client):
    start = datetime.now(timezone.utc) + timedelta(days=1)
    classes = [create_class(client, name=f"Yoga {offset}", when=start + timedelta(minutes=offset)) for offset in (0, 15)]
    phone = create_member(client, 31)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda class_id: reserve(client, class_id, phone), classes))
    assert sum(result["success"] for result in results) == 1
    assert len(bookings(client, phone)) == 1


def test_class_timestamps_validation_and_attendance_scope(client):
    local_start = (datetime.now(ZoneInfo("Asia/Kolkata")) + timedelta(days=2)).replace(hour=0, minute=30)
    class_id = create_class(client, when=local_start)
    same_date = client.get("/api/v1/classes/", params={"date": local_start.date().isoformat()}).json()
    assert [item["id"] for item in same_date["classes"]] == [class_id]
    assert "12:30 AM" in same_date["formatted"]
    assert client.get("/api/v1/classes/", params={"date": "invalid"}).status_code == 422
    assert client.get("/api/v1/classes/invalid").status_code == 422

    phone = create_member(client, 20)
    assert reserve(client, class_id, phone)["success"]
    booking_id = bookings(client, phone)[0]["booking_id"]
    other_id = create_class(client, when=datetime.now(timezone.utc) - timedelta(days=1))
    assert client.post(f"/api/v1/classes/{other_id}/attendance/{booking_id}").status_code == 404
    assert client.post(f"/api/v1/classes/{class_id}/attendance/{booking_id}").status_code == 404


def test_chat_profile_plans_booking_cancel_and_checkin(client):
    class_id = create_class(client)
    phone = "999000000000001"
    onboarded = client.post("/api/v1/chat/onboard", json={
        "phone": phone, "name": "QA Member", "dietary_preference": "veg", "current_weight_kg": 74.5,
    })
    assert onboarded.json()["plans_generated"]
    context = client.get(f"/api/v1/chat/member/{phone}")
    assert context.status_code == 200, context.text
    assert context.json()["workout_plan"]["days"]
    assert context.json()["diet_plan"]["meals"]

    def chat(message):
        result = client.post("/api/v1/chat/message", json={"phone": phone, "message": message})
        assert result.status_code == 200, result.text
        return result.json()

    choices = chat("classes")["actions"]
    assert choices[0]["id"] == f"class_{class_id}"
    assert chat(choices[0]["id"])["actions"][0]["id"] == f"book_confirm_{class_id}"
    assert "Would you like to confirm" in chat("tomorrow")["response"]
    assert "another class" in chat(f"book_confirm_{uuid4()}")["response"]
    assert "Booking Confirmed" in chat(f"book_confirm_{class_id}")["response"]
    assert "Yoga Basics" in chat("my bookings")["response"]
    action = chat("cancel")["actions"][0]
    assert "Booking cancelled" in chat(action["id"])["response"]
    assert bookings(client, phone) == []

    assert "1 day(s)" in chat("done")["response"]
    assert "1 day(s)" in chat("✅")["response"]
    assert "first weekly check-in" in chat("streak")["response"]
    assert "weight" in chat("checkin")["response"]
    assert "enter your weight" in chat("nan")["response"]
    assert "energy" in chat("73.5")["response"]
    assert "1–5" in chat("energy_invalid")["response"]
    assert "diet" in chat("energy_3")["response"]
    assert "Check-in Complete" in chat("diet_mostly")["response"]
    checkin = client.post(f"/api/v1/members/{phone}/checkin", json={"energy_level": 5}).json()
    assert checkin["progress"]["total_weeks"] == 1
    assert checkin["progress"]["latest_weight"] == 73.5


@pytest.fixture
def wa(client, monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_app_secret", "local-test-secret")
    monkeypatch.setattr(settings, "whatsapp_verify_token", "local-test-verify")
    monkeypatch.setattr(settings, "whatsapp_phone_number_id", "qa-line")
    texts = AsyncMock()
    buttons = AsyncMock()
    lists = AsyncMock()
    monkeypatch.setattr(whatsapp_service, "send_text", texts)
    monkeypatch.setattr(whatsapp_service, "send_buttons", buttons)
    monkeypatch.setattr(whatsapp_service, "send_list", lists)

    def deliver(*messages):
        payload = {
            "object": "whatsapp_business_account",
            "entry": [{"changes": [{
                "field": "messages",
                "value": {
                    "metadata": {"phone_number_id": "qa-line"},
                    "contacts": [{"wa_id": "919876540090", "profile": {"name": "WhatsApp QA"}}],
                    "messages": messages,
                },
            }]}],
        }
        body = json.dumps(payload).encode()
        signature = "sha256=" + hmac.digest(settings.whatsapp_app_secret.encode(), body, "sha256").hex()
        return client.post("/api/v1/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": signature})

    return deliver, texts, buttons, lists


def wa_message(number, content, kind="text"):
    payload = {"text": {"body": content}} if kind == "text" else {
        "interactive": {"type": kind, kind: {"id": content}},
    }
    return {"id": f"wamid.qa-{number}", "from": "919876540090", "type": "text" if kind == "text" else "interactive", **payload}


def test_signed_whatsapp_onboarding_booking_and_replayed_delivery(client, wa):
    deliver, texts, buttons, lists = wa
    verified = client.get("/api/v1/webhooks/whatsapp", params={
        "hub.mode": "subscribe", "hub.verify_token": settings.whatsapp_verify_token, "hub.challenge": "00123",
    })
    assert verified.text == "00123"

    first_batch = (wa_message(1, "hi"), wa_message(2, "goal_fitness", "button_reply"))
    assert deliver(*first_batch).is_success
    assert deliver(*first_batch).is_success
    assert buttons.await_count == 2
    assert "dietary preference" in buttons.await_args.kwargs["body"]
    assert deliver(
        wa_message(3, "non-vegetarian"), wa_message(4, "74.5kgs"),
        wa_message(5, "172cm"), wa_message(6, "26"),
    ).is_success
    profile = client.get("/api/v1/members/919876540090").json()
    assert profile["onboarding_completed"]
    assert profile["dietary_preference"] == "non_veg"
    assert profile["current_weight_kg"] == 74.5

    class_id = create_class(client)
    assert deliver(wa_message(7, "classes")).is_success
    option = lists.await_args.kwargs["sections"][0]["rows"][0]["id"]
    assert option == f"class_{class_id}"
    assert deliver(wa_message(8, option, "list_reply")).is_success
    assert deliver(wa_message(9, f"book_confirm_{class_id}", "button_reply")).is_success
    assert "Booking Confirmed" in texts.await_args.args[1]
    assert len(bookings(client, "919876540090")) == 1


def test_whatsapp_retries_delivery_without_advancing_the_flow_twice(client, wa):
    deliver, _, buttons, _ = wa
    buttons.side_effect = [RuntimeError("simulated provider outage"), {}]
    welcome = wa_message(10, "hi")
    assert deliver(welcome).status_code == 503
    assert deliver(welcome).is_success
    assert buttons.await_args_list[0] == buttons.await_args_list[1]
    assert deliver(welcome).is_success
    assert buttons.await_count == 2


def test_production_operator_credentials_and_webhook_configuration(client, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "admin_api_key", "operator-test-key")
    monkeypatch.setattr(settings, "whatsapp_app_secret", "")
    assert client.get("/health").is_success
    assert client.get("/api/v1/members/").status_code == 401
    assert client.get("/api/v1/members/", headers={"Authorization": "Bearer operator-test-key"}).is_success
    assert client.post("/api/v1/webhooks/whatsapp", json={}).status_code == 503


def test_waitlist_allows_leaving_after_confirmed_cancellation_deadline(client):
    class_id = create_class(client, when=datetime.now(timezone.utc) + timedelta(hours=2))
    first, second = [create_member(client, index) for index in (45, 46)]
    assert reserve(client, class_id, first)["status"] == "booked"
    assert reserve(client, class_id, second)["status"] == "waitlist"
    assert cancel(client, class_id, first).status_code == 400
    assert cancel(client, class_id, second).is_success
    assert len(bookings(client, first)) == 1
    assert bookings(client, second) == []


def test_invalid_provider_plan_falls_back_to_matching_diet(client, monkeypatch):
    generator = AsyncMock(return_value={"daily_calories": 1800, "meals": ["not a meal mapping"]})
    monkeypatch.setattr(ai_engine, "_openai_client", object())
    monkeypatch.setattr(ai_engine, "generate_json", generator)
    phone = "999000000000007"
    response = client.post("/api/v1/chat/onboard", json={
        "phone": phone, "name": "Vegan QA", "dietary_preference": "vegan",
    })
    assert response.json()["plans_generated"]
    assert generator.await_count == 2
    response = client.get(f"/api/v1/members/{phone}/diet")
    assert "Sample Diet Plan" in response.json()["formatted"]
    assert "Tofu" in response.json()["formatted"]
    assert all(term not in response.json()["formatted"] for term in ("Paneer", "chicken", "Fish curry", "omelette"))
