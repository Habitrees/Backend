from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from challenges.calendar_utils import format_jalali_date
from challenges.models import HabitLog, HabitPeriod, ChallengeVersion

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
    return make_user("+989120000001", "first")


@pytest.fixture
def other_user(make_user):
    return make_user("+989120000002", "second")


@pytest.fixture
def api_client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def today_jalali():
    today = timezone.localdate(timezone=ZoneInfo("Asia/Tehran"))
    return format_jalali_date(today)


@pytest.fixture
def habit_payload(today_jalali):
    return {
        "title": "مطالعه",
        "description": "هر روز مطالعه می‌کنم",
        "habit_kind": "positive",
        "start_date": today_jalali,
        "duration_days": 2,
        "goal_type": "time",
        "target_value": "20",
        "unit": "minute",
        "period_type": "daily",
        "schedule_rule": {},
        "streak_policy": "strict",
        "plant": {"species": "pothos"},
        "reminder": {"enabled": False, "local_time": None},
    }


def list_url():
    return reverse("challenges:list-create")


def detail_url(pk):
    return reverse("challenges:detail", args=[pk])


def log_url(pk, day):
    return reverse("challenges:log", args=[pk, day])


@pytest.fixture
def create_habit(api_client, habit_payload):
    def create(**overrides):
        payload = {**habit_payload, **overrides}
        response = api_client.post(list_url(), payload, format="json")
        assert response.status_code == 201, response.data
        return response.data["id"], response.data

    return create


def test_jalali_api_date_and_daily_create(create_habit, today_jalali):
    pk, data = create_habit()
    assert data["schedule"]["start_date"] == today_jalali
    assert data["local_date"] == today_jalali
    assert data["schedule"]["schedule_rule"] == {}
    assert HabitPeriod.objects.filter(participation__challenge_id=pk).count() == 2
    assert data["plant"]["nickname"] == ""
    assert data["plant"]["stage"]["stage_index"] == 1
    assert not data["reminder"]["enabled"]


def test_weekly_requires_selected_days(create_habit, api_client, habit_payload):
    _, data = create_habit(
        duration_days=7, period_type="weekly", schedule_rule={"weekdays": [0, 3]}
    )
    assert data["schedule"]["schedule_rule"] == {"weekdays": [0, 3]}

    invalid = {**habit_payload, "period_type": "weekly", "schedule_rule": {}}
    assert api_client.post(list_url(), invalid, format="json").status_code == 400


def test_monthly_requires_month_day(create_habit, api_client, habit_payload):
    _, data = create_habit(
        duration_days=70, period_type="monthly", schedule_rule={"month_day": 31}
    )
    assert data["schedule"]["schedule_rule"] == {"month_day": 31}

    invalid = {
        **habit_payload,
        "period_type": "monthly",
        "schedule_rule": {"occurrences": 3},
    }
    assert api_client.post(list_url(), invalid, format="json").status_code == 400


def test_one_click_numeric_log_uses_target_and_can_be_undone(
    create_habit, api_client, today_jalali
):
    pk, _ = create_habit(duration_days=1)
    response = api_client.put(log_url(pk, today_jalali), {}, format="json")
    assert response.status_code == 200, response.data
    assert response.data["done_today"]
    assert response.data["progress_percentage"] == 100
    assert HabitLog.objects.count() == 1

    response = api_client.delete(log_url(pk, today_jalali))
    assert response.status_code == 200, response.data
    assert not response.data["done_today"]
    assert HabitLog.objects.count() == 0


def test_negative_binary_one_click_records_false_as_success(
    create_habit, api_client, today_jalali
):
    pk, _ = create_habit(
        duration_days=1,
        habit_kind="negative",
        goal_type="binary",
        target_value=None,
        unit=None,
    )
    response = api_client.put(log_url(pk, today_jalali), {}, format="json")
    assert response.status_code == 200, response.data
    assert response.data["done_today"]
    assert HabitLog.objects.get().binary_value is False


def test_garden_has_maximum_five_selected_plants(create_habit, api_client):
    challenge_ids = []
    for index in range(6):
        pk, _ = create_habit(
            title=f"عادت {index}",
            plant={"species": "pothos", "nickname": f"گیاه {index}"},
        )
        challenge_ids.append(pk)

    for pk in challenge_ids[:5]:
        response = api_client.patch(
            reverse("challenges:garden-toggle", args=[pk]),
            {"show_in_garden": True},
            format="json",
        )
        assert response.status_code == 200, response.data

    response = api_client.patch(
        reverse("challenges:garden-toggle", args=[challenge_ids[5]]),
        {"show_in_garden": True},
        format="json",
    )
    assert response.status_code == 400

    garden = api_client.get(reverse("challenges:garden"))
    assert garden.status_code == 200
    assert garden.data["slots_total"] == 5
    assert garden.data["slots_used"] == 5


def test_owner_isolation(create_habit, api_client, other_user):
    pk, _ = create_habit()
    api_client.force_authenticate(user=other_user)
    assert api_client.get(detail_url(pk)).status_code == 404
    assert api_client.patch(
        detail_url(pk), {"title": "غیرمجاز"}, format="json"
    ).status_code == 404
    assert api_client.delete(detail_url(pk)).status_code == 404


def test_jwt_access_token_is_accepted(user):
    # Use a fresh client so the request authenticates via JWT, not a bypass.
    client = APIClient()
    access = str(RefreshToken.for_user(user).access_token)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    assert client.get(list_url()).status_code == 200


def test_duration_null_is_open_ended(create_habit):
    _, data = create_habit(duration_days=None)
    assert data["schedule"]["duration_days"] is None
    assert data["habit_status"] == "active"
    assert data["total_periods"] == 40


def test_patch_title_and_description(create_habit, api_client):
    pk, _ = create_habit()
    response = api_client.patch(
        detail_url(pk),
        {"title": "عنوان جدید", "description": "توضیح جدید"},
        format="json",
    )
    assert response.status_code == 200, response.data
    assert response.data["title"] == "عنوان جدید"
    assert response.data["description"] == "توضیح جدید"




@pytest.mark.parametrize(
    ("period_type", "streak_policy", "duration_days", "schedule_rule"),
    [
        ("daily", "strict", 2, {}),
        ("daily", "flexible", 2, {}),
        ("weekly", "strict", 14, {"weekdays": [0, 3]}),
        ("weekly", "flexible", 14, {"weekdays": [0, 3]}),
        ("monthly", "strict", 70, {"month_day": 15}),
        ("monthly", "flexible", 70, {"month_day": 15}),
    ],
)
def test_create_challenge_supports_all_period_and_streak_combinations(
    api_client,
    habit_payload,
    period_type,
    streak_policy,
    duration_days,
    schedule_rule,
):
    payload = {
        **habit_payload,
        "period_type": period_type,
        "streak_policy": streak_policy,
        "duration_days": duration_days,
        "schedule_rule": schedule_rule,
    }

    response = api_client.post(
        list_url(),
        payload,
        format="json",
    )

    assert response.status_code == 201, response.data
    assert response.data["schedule"]["period_type"] == period_type
    assert response.data["schedule"]["schedule_rule"] == schedule_rule

    version = ChallengeVersion.objects.get(
        challenge_id=response.data["id"]
    )

    assert version.streak_policy == streak_policy

@pytest.mark.parametrize(
    ("habit_kind", "binary_value", "expected_done"),
    [
        ("positive", True, True),
        ("positive", False, False),
        ("negative", True, False),
        ("negative", False, True),
    ],
)
def test_binary_log_supports_done_and_not_done(
    create_habit,
    api_client,
    today_jalali,
    habit_kind,
    binary_value,
    expected_done,
):
    pk, _ = create_habit(
        duration_days=1,
        habit_kind=habit_kind,
        goal_type="binary",
        target_value=None,
        unit=None,
    )

    response = api_client.put(
        log_url(pk, today_jalali),
        {"binary_value": binary_value},
        format="json",
    )

    assert response.status_code == 200, response.data
    assert response.data["done_today"] is expected_done

    log = HabitLog.objects.get(period__participation__challenge_id=pk)
    assert log.binary_value is binary_value
    assert log.numeric_delta is None


def test_binary_log_rejects_numeric_value(
    create_habit,
    api_client,
    today_jalali,
):
    pk, _ = create_habit(
        duration_days=1,
        goal_type="binary",
        target_value=None,
        unit=None,
    )

    response = api_client.put(
        log_url(pk, today_jalali),
        {"numeric_value": 10},
        format="json",
    )

    assert response.status_code == 400

def test_binary_goal_accepts_blank_unit_and_stores_null(create_habit):
    pk, data = create_habit(
        goal_type="binary",
        target_value=None,
        unit="",
    )

    version = ChallengeVersion.objects.get(challenge_id=pk)

    assert version.unit is None
    assert data["goal"]["unit"] is None


@pytest.mark.parametrize("goal_type", ["time", "count"])
def test_numeric_goal_rejects_blank_unit(
    api_client,
    habit_payload,
    goal_type,
):
    payload = {
        **habit_payload,
        "goal_type": goal_type,
        "unit": "",
    }

    response = api_client.post(list_url(), payload, format="json")

    assert response.status_code == 400
    assert "unit" in response.data