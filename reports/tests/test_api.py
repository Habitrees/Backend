from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from challenges.calendar_utils import format_jalali_date

pytestmark = pytest.mark.django_db


@pytest.fixture
def make_user():
    def factory(phone, username):
        now = timezone.now()
        return get_user_model().objects.create_user(
            phone=phone,
            username=username,
            full_name=username,
            password="Strong-Example-123",
            terms_version="test",
            terms_accepted_at=now,
            phone_verified_at=now,
            timezone="Asia/Tehran",
        )

    return factory


@pytest.fixture
def user(make_user):
    return make_user("+989120000091", "report-user")


@pytest.fixture
def client(user):
    api_client = APIClient()
    api_client.force_authenticate(user=user)
    return api_client


@pytest.fixture
def today_jalali(user):
    today = timezone.localdate(timezone=ZoneInfo(user.timezone))
    return format_jalali_date(today)


@pytest.fixture
def habit_id(client, today_jalali):
    payload = {
        "title": "مطالعه",
        "description": "گزارش عادت مطالعه",
        "habit_kind": "positive",
        "start_date": today_jalali,
        "duration_days": 10,
        "goal_type": "time",
        "target_value": "20",
        "unit": "minute",
        "period_type": "daily",
        "schedule_rule": {},
        "streak_policy": "strict",
        "plant": {"species": "pothos"},
        "reminder": {"enabled": False},
    }
    response = client.post(reverse("challenges:list-create"), payload, format="json")
    assert response.status_code == 201, response.data
    return response.data["id"]


def test_daily_growth_report_uses_real_habit_logs(client, habit_id, today_jalali):
    log_response = client.put(
        reverse("challenges:log", args=[habit_id, today_jalali]),
        {},
        format="json",
    )
    assert log_response.status_code == 200, log_response.data

    response = client.get(
        reverse("reports:growth"),
        {"period": "daily", "date": today_jalali},
    )

    assert response.status_code == 200, response.data
    assert response.data["summary"]["success_count"] == 1
    assert response.data["summary"]["failure_count"] == 0
    assert response.data["summary"]["total_habits"] == 1
    assert response.data["chart"]["axis"] == "habits"
    assert response.data["chart"]["points"][0]["success"] == 1


def test_weekly_report_has_seven_day_points(client, habit_id, today_jalali):
    response = client.get(
        reverse("reports:growth"),
        {"period": "weekly", "date": today_jalali},
    )

    assert response.status_code == 200, response.data
    assert response.data["chart"]["axis"] == "days"
    assert len(response.data["chart"]["points"]) == 7
    assert response.data["range"]["previous_date"]
    assert response.data["range"]["next_date"]


def test_report_rejects_unknown_period(client, today_jalali):
    response = client.get(
        reverse("reports:growth"),
        {"period": "yearly", "date": today_jalali},
    )
    assert response.status_code == 400


def test_report_does_not_expose_another_users_habit(client, make_user, today_jalali):
    other = make_user("+989120000092", "other-report-user")
    other_client = APIClient()
    other_client.force_authenticate(user=other)
    payload = {
        "title": "عادت خصوصی",
        "description": "",
        "habit_kind": "positive",
        "start_date": today_jalali,
        "duration_days": 5,
        "goal_type": "binary",
        "target_value": None,
        "unit": None,
        "period_type": "daily",
        "schedule_rule": {},
        "streak_policy": "strict",
        "plant": {"species": "pothos"},
        "reminder": {"enabled": False},
    }
    created = other_client.post(reverse("challenges:list-create"), payload, format="json")
    assert created.status_code == 201, created.data

    response = client.get(
        reverse("reports:growth"),
        {"habit_id": created.data["id"], "date": today_jalali},
    )
    assert response.status_code == 404



def test_custom_date_range_report_returns_daily_points_and_real_logs(
    client, habit_id, user
):
    today = timezone.localdate(timezone=ZoneInfo(user.timezone))
    end = today + timedelta(days=4)
    start_jalali = format_jalali_date(today)
    end_jalali = format_jalali_date(end)

    log_response = client.put(
        reverse("challenges:log", args=[habit_id, start_jalali]),
        {},
        format="json",
    )
    assert log_response.status_code == 200, log_response.data

    response = client.get(
        reverse("reports:growth"),
        {
            "start_date": start_jalali,
            "end_date": end_jalali,
        },
    )

    assert response.status_code == 200, response.data
    assert response.data["period"] == "custom"
    assert response.data["date"] == end_jalali
    assert response.data["range"]["start_date"] == start_jalali
    assert response.data["range"]["end_date"] == end_jalali
    assert response.data["chart"]["axis"] == "days"
    assert len(response.data["chart"]["points"]) == 5
    assert response.data["chart"]["points"][0]["date"] == start_jalali
    assert response.data["chart"]["points"][0]["success"] == 1
    assert response.data["summary"]["success_count"] == 1
    assert response.data["summary"]["pending_count"] == 4


def test_custom_date_range_requires_both_dates(client, today_jalali):
    response = client.get(
        reverse("reports:growth"),
        {"start_date": today_jalali},
    )
    assert response.status_code == 400


def test_custom_date_range_rejects_end_before_start(client, user):
    today = timezone.localdate(timezone=ZoneInfo(user.timezone))
    start_jalali = format_jalali_date(today)
    end_jalali = format_jalali_date(today - timedelta(days=1))

    response = client.get(
        reverse("reports:growth"),
        {
            "start_date": start_jalali,
            "end_date": end_jalali,
        },
    )
    assert response.status_code == 400


def test_custom_date_range_rejects_period_and_date_parameters(
    client, today_jalali
):
    response = client.get(
        reverse("reports:growth"),
        {
            "start_date": today_jalali,
            "end_date": today_jalali,
            "period": "daily",
        },
    )
    assert response.status_code == 400
