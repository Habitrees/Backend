from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from challenges.calendar_utils import format_jalali_date, jalali_weekday
from challenges.models import Challenge, ChallengeVersion, HabitLog, Participation
from groups.models import HabitGroup, GroupInviteLink, GroupInvitation, GroupMember

pytestmark = pytest.mark.django_db
BASE = '/api/groups/'


@pytest.fixture
def users():
    result = []
    for i, name in enumerate(('creator', 'member', 'outsider'), 1):
        result.append(get_user_model().objects.create_user(
            phone=f'+98912000010{i}', username=name, full_name=name,
            password='Strong-Example-123', terms_version='test',
            terms_accepted_at=timezone.now(), phone_verified_at=timezone.now(), timezone='Asia/Tehran',
        ))
    return result


def client(user=None):
    api = APIClient()
    if user is not None:
        api.force_authenticate(user=user)
    return api


@pytest.fixture
def today():
    return timezone.localdate(timezone=ZoneInfo('Asia/Tehran'))


@pytest.fixture
def payload(today):
    return {
        'name': 'کتاب‌خوان‌های کوچک', 'goal': 'مطالعه روزانه', 'visibility': 'private',
        'challenge': {'title': 'کتاب‌خوانی', 'habit_kind': 'positive', 'start_date': format_jalali_date(today),
                      'duration_days': 4, 'goal_type': 'count', 'target_value': '10', 'unit': 'صفحه',
                      'period_type': 'daily', 'schedule_rule': {}, 'streak_policy': 'strict'},
    }


def create(api, payload, **extra):
    r = api.post(BASE, {**payload, **extra}, format='json')
    assert r.status_code == 201, r.data
    return r.data


def path(group, suffix=''):
    return f'{BASE}{group["id"]}/{suffix}'


def invite_accept(owner, member, group, user):
    r = owner.post(path(group, 'invitations/'), {'user_ids': [user.pk]}, format='json')
    assert r.status_code == 201, r.data
    invite_id = r.data[0]['id']
    r = member.post(f'{BASE}invitations/{invite_id}/respond/', {'action': 'accept'}, format='json')
    assert r.status_code == 200, r.data
    return r.data['group']


def test_create_one_shared_challenge_jwt_and_personal_isolation(users, payload):
    owner, member, _ = users
    api = APIClient()
    assert api.get(BASE).status_code == 401
    api.credentials(HTTP_AUTHORIZATION='Bearer ' + str(RefreshToken.for_user(owner).access_token))
    group = create(api, payload, invitee_ids=[member.pk])
    assert group['can_edit'] is True
    assert group['member_count'] == 1
    assert group['challenge']['visibility'] == 'group'
    assert group['challenge']['goal']['unit'] == 'صفحه'
    assert group['challenge']['plant']['species'] == 'pothos'
    assert Challenge.objects.filter(group_id=group['id']).count() == 1
    assert Participation.objects.filter(challenge_id=group['challenge']['id']).count() == 1
    assert api.get('/api/challenges/').data['counts']['all'] == 0
    assert api.get(f'/api/challenges/{group["challenge"]["id"]}/').status_code == 404
    pending = client(member).get(BASE + 'invitations/').data
    assert pending[0]['group'] == group['id']
    assert client(member).get(path(group)).status_code == 404
    with pytest.raises(IntegrityError), transaction.atomic():
        Challenge.objects.create(group_id=group['id'], created_by=owner, title='duplicate', habit_kind='positive', visibility='group')


def test_individual_progress_and_log_privacy(users, payload, today):
    owner, member, outsider = users
    a, b, c = map(client, users)
    group = create(a, payload, visibility='public')
    r = b.post(path(group, 'join/'), {}, format='json')
    assert r.status_code == 200, r.data
    day = format_jalali_date(today)
    r = b.put(path(group, f'logs/{day}/'), {'numeric_value': 10, 'note': 'private note'}, format='json')
    assert r.status_code == 200, r.data
    assert r.data['progress_percentage'] == 25
    assert r.data['challenge']['today_log']['note'] == 'private note'
    r = a.get(path(group))
    assert r.status_code == 200
    assert r.data['progress_percentage'] == 0
    members = {m['user']['id']: m for m in r.data['members']}
    assert members[member.pk]['progress_percentage'] == 25
    assert 'today_log' not in members[member.pk]
    assert 'phone' not in members[member.pk]['user']
    assert r.data['challenge']['today_log'] is None
    assert HabitLog.objects.get().period.participation.user_id == member.pk
    assert c.get(path(group)).status_code == 404
    assert c.put(path(group, f'logs/{day}/'), {}, format='json').status_code == 404
    assert b.put(path(group, f'logs/{day}/'), {'user_id': owner.pk}, format='json').status_code == 400
    assert b.delete(path(group, f'logs/{day}/')).data['progress_percentage'] == 0
    assert not HabitLog.objects.exists()


def test_public_search_and_private_link_rotation(users, payload):
    a, b, c = map(client, users)
    private = create(a, payload)
    public = create(a, payload, visibility='public')
    r = b.get(BASE + 'search/', {'q': payload['name']})
    assert [row['id'] for row in r.data['results']] == [public['id']]
    assert b.get(BASE + 'search/', {'q': private['group_code']}).data['results'] == []
    assert b.post(path(private, 'join/'), {}, format='json').status_code == 404
    assert b.get(path(private, 'invite-link/')).status_code == 404
    r = a.post(path(private, 'invite-link/'), {}, format='json')
    assert r.status_code == 201, r.data
    old = r.data['token']
    assert a.get(path(private, 'invite-link/')).data['token'] == old
    assert GroupInviteLink.objects.get().token_hash != old
    r = a.post(path(private, 'invite-link/'), {}, format='json')
    new = r.data['token']
    assert new != old
    assert b.post(BASE + 'join-link/', {'token': old}, format='json').status_code == 404
    assert b.post(BASE + 'join-link/', {'token': new}, format='json').status_code == 200
    assert b.get(path(private, 'invite-link/')).status_code == 403
    assert a.delete(path(private, 'invite-link/')).status_code == 204
    assert c.post(BASE + 'join-link/', {'token': new}, format='json').status_code == 404


def test_admin_only_edit_remove_and_reinvite(users, payload):
    owner, member, outsider = users
    a, b, c = map(client, users)
    group = create(a, payload, visibility='public')
    joined = b.post(path(group, 'join/'), {}, format='json').data
    member_id = next(x['id'] for x in joined['members'] if x['user']['id'] == member.pk)
    assert b.patch(path(group), {'name': 'other'}, format='json').status_code == 403
    assert b.delete(path(group, f'members/{member_id}/')).status_code == 403
    assert b.post(path(group, 'invitations/'), {'user_ids': [outsider.pk]}, format='json').status_code == 403
    r = a.patch(path(group), {'name': 'جدید', 'challenge': {'target_value': 20}}, format='json')
    assert r.status_code == 200, r.data
    assert b.get(path(group)).data['challenge']['goal']['target_value'] == '20.00'
    assert a.delete(path(group, f'members/{member_id}/')).status_code == 204
    assert b.get(path(group)).status_code == 404
    assert b.post(path(group, 'join/'), {}, format='json').status_code == 403
    assert b.get(BASE).data['counts']['all'] == 0
    assert invite_accept(a, b, group, member)['member_count'] == 2
    admin_id = GroupMember.objects.get(group_id=group['id'], user=owner).pk
    assert a.delete(path(group, f'members/{admin_id}/')).status_code == 400
    assert a.post(path(group, 'leave/'), {}, format='json').status_code == 400


def test_edit_after_log_preserves_old_version_and_log(users, payload, today):
    owner, member, _ = users
    a, b = client(owner), client(member)
    group = create(a, payload, visibility='public')
    assert b.post(path(group, 'join/'), {}, format='json').status_code == 200
    day = format_jalali_date(today)
    assert b.put(path(group, f'logs/{day}/'), {'numeric_value': 10}, format='json').status_code == 200
    r = a.patch(path(group), {'challenge': {'target_value': 30, 'unit': 'صفحه'}}, format='json')
    assert r.status_code == 200, r.data
    assert r.data['challenge']['goal']['target_value'] == '30.00'
    assert r.data['today_goal']['target_value'] == '10.00'
    challenge = Challenge.objects.get(pk=group['challenge']['id'])
    assert challenge.versions.count() == 2
    log = HabitLog.objects.get()
    assert log.period.version.version_no == 1
    assert log.numeric_delta == 10
    assert b.get(path(group)).data['progress_percentage'] == 25
    assert challenge.versions.order_by('-version_no').first().effective_from.astimezone(ZoneInfo('Asia/Tehran')).date() == today + timedelta(days=1)
    assert b.put(path(group, f'logs/{day}/'), {'numeric_value': 10}, format='json').data['challenge']['done_today'] is True


def test_invite_reject_expiry_and_transaction_rollback(users, payload):
    owner, member, outsider = users
    a, b, c = map(client, users)
    bad = a.post(BASE, {**payload, 'invitee_ids': [99999999]}, format='json')
    assert bad.status_code == 400
    assert not HabitGroup.objects.exists()
    group = create(a, payload, invitee_ids=[member.pk, outsider.pk])
    invitation = GroupInvitation.objects.get(invitee_user=member)
    assert c.post(f'{BASE}invitations/{invitation.pk}/respond/', {'action': 'accept'}, format='json').status_code == 404
    r = b.post(f'{BASE}invitations/{invitation.pk}/respond/', {'action': 'reject'}, format='json')
    assert r.status_code == 200 and r.data['group'] is None
    assert b.get(path(group)).status_code == 404
    other = GroupInvitation.objects.get(invitee_user=outsider)
    other.expires_at = timezone.now() - timedelta(seconds=1)
    other.save(update_fields=['expires_at'])
    assert c.get(BASE + 'invitations/').data == []
    assert c.post(f'{BASE}invitations/{other.pk}/respond/', {'action': 'accept'}, format='json').status_code == 400


def test_user_search_and_warning(users, payload):
    owner, member, outsider = users
    a, b, c = map(client, users)
    r = a.get(BASE + 'users/search/', {'q': 'mem'})
    assert r.data['results'] == [{'id': member.pk, 'username': 'member', 'full_name': 'member'}]
    group = create(a, payload, visibility='public')
    joined = b.post(path(group, 'join/'), {}, format='json').data
    mid = next(x['id'] for x in joined['members'] if x['user']['id'] == member.pk)
    r = a.post(path(group, f'members/{mid}/warn/'), {'message': 'یادآوری دوستانه'}, format='json')
    assert r.status_code == 201, r.data
    wid = r.data['id']
    assert len(b.get(BASE + 'warnings/').data) == 1
    assert c.get(BASE + 'warnings/').data == []
    assert c.post(f'{BASE}warnings/{wid}/read/', {}, format='json').status_code == 404
    assert b.post(f'{BASE}warnings/{wid}/read/', {}, format='json').data['read_at'] is not None


@pytest.mark.parametrize('period_type', ['weekly', 'monthly'])
def test_same_jalali_schedule_and_binary_rules(users, payload, today, period_type):
    a = client(users[0])
    from challenges.calendar_utils import gregorian_to_jalali
    rule = {'weekdays': [jalali_weekday(today)]} if period_type == 'weekly' else {'month_day': gregorian_to_jalali(today)[2]}
    data = {**payload, 'challenge': {**payload['challenge'], 'goal_type': 'binary', 'habit_kind': 'negative', 'target_value': None, 'unit': None, 'period_type': period_type, 'schedule_rule': rule, 'duration_days': 40}}
    group = create(a, data)
    assert group['challenge']['goal']['binary_success'] is False
    r = a.put(path(group, f'logs/{format_jalali_date(today)}/'), {}, format='json')
    assert r.status_code == 200, r.data
    assert r.data['challenge']['done_today'] is True
    assert r.data['challenge']['today_log']['binary_value'] is False


def test_group_plant_garden_is_personal_and_removed_on_leave(users, payload):
    owner, member, outsider = users
    a, b, c = map(client, users)
    group = create(a, payload, visibility='public')
    assert b.post(path(group, 'join/'), {}, format='json').status_code == 200
    cid = group['challenge']['id']
    route = f'/api/challenges/{cid}/garden/'
    assert b.patch(route, {'show_in_garden': True}, format='json').status_code == 200
    assert b.get('/api/challenges/garden/').data['slots_used'] == 1
    assert a.get('/api/challenges/garden/').data['slots_used'] == 0
    assert c.patch(route, {'show_in_garden': True}, format='json').status_code == 404
    assert b.post(path(group, 'leave/'), {}, format='json').status_code == 204
    assert b.get('/api/challenges/garden/').data['slots_used'] == 0


def test_archive_removes_group_access_and_revokes_link(users, payload):
    a, b, c = map(client, users)
    group = create(a, payload)
    token = a.post(path(group, 'invite-link/'), {}, format='json').data['token']
    assert b.post(BASE + 'join-link/', {'token': token}, format='json').status_code == 200
    assert b.delete(path(group)).status_code == 403
    assert a.delete(path(group)).status_code == 204
    assert b.get(path(group)).status_code == 404
    assert c.post(BASE + 'join-link/', {'token': token}, format='json').status_code == 404
    assert Challenge.objects.get(pk=group['challenge']['id']).status == 'archived'


def test_open_group_reads_do_not_extend_horizon_indefinitely(users, payload):
    a = client(users[0])
    group = create(a, {**payload, 'challenge': {**payload['challenge'], 'duration_days': None}})
    participation = Participation.objects.get(challenge_id=group['challenge']['id'], user=users[0])
    count = participation.periods.count()
    assert count > 0
    for _ in range(3):
        assert a.get(path(group)).status_code == 200
    assert participation.periods.count() == count


def test_late_member_has_no_periods_before_join(users, payload, today, monkeypatch):
    # Model-level test of the real shared schedule generator: simulate a late
    # membership without depending on wall-clock travel across days.
    from groups.services import ensure_member_periods
    from challenges.services import current_version, day_start
    a = client(users[0])
    group = create(a, payload, visibility='public')
    challenge = Challenge.objects.get(pk=group['challenge']['id'])
    participation = Participation.objects.create(challenge=challenge, user=users[1])
    zone = ZoneInfo('Asia/Tehran')
    later = today + timedelta(days=2)
    Participation.objects.filter(pk=participation.pk).update(joined_at=day_start(later, zone))
    participation.refresh_from_db()
    ensure_member_periods(participation, current_version(challenge), today=later)
    assert participation.periods.count() == 2
    assert participation.periods.first().starts_at.astimezone(zone).date() == later

@pytest.mark.parametrize(
    ("habit_kind", "binary_value", "expected_done"),
    [
        ("positive", True, True),
        ("positive", False, False),
        ("negative", True, False),
        ("negative", False, True),
    ],
)
def test_group_binary_log_supports_done_and_not_done(
    users,
    payload,
    today,
    habit_kind,
    binary_value,
    expected_done,
):
    owner = users[0]
    api = client(owner)

    group_payload = {
        **payload,
        "challenge": {
            **payload["challenge"],
            "habit_kind": habit_kind,
            "goal_type": "binary",
            "target_value": None,
            "unit": None,
            "duration_days": 1,
            "period_type": "daily",
            "schedule_rule": {},
        },
    }

    group = create(api, group_payload)
    day = format_jalali_date(today)

    response = api.put(
        path(group, f"logs/{day}/"),
        {"binary_value": binary_value},
        format="json",
    )

    assert response.status_code == 200, response.data
    assert response.data["challenge"]["done_today"] is expected_done

    log = HabitLog.objects.get(
        period__participation__user=owner
    )

    assert log.binary_value is binary_value
    assert log.numeric_delta is None


def test_group_binary_log_rejects_numeric_value(
    users,
    payload,
    today,
):
    api = client(users[0])

    group_payload = {
        **payload,
        "challenge": {
            **payload["challenge"],
            "goal_type": "binary",
            "target_value": None,
            "unit": None,
            "duration_days": 1,
        },
    }

    group = create(api, group_payload)
    day = format_jalali_date(today)

    response = api.put(
        path(group, f"logs/{day}/"),
        {"numeric_value": 10},
        format="json",
    )

    assert response.status_code == 400
def test_group_binary_goal_accepts_blank_unit_and_stores_null(users, payload):
    api = client(users[0])

    group_payload = {
        **payload,
        "challenge": {
            **payload["challenge"],
            "goal_type": "binary",
            "target_value": None,
            "unit": "",
        },
    }

    group = create(api, group_payload)

    version = ChallengeVersion.objects.get(
        challenge_id=group["challenge"]["id"]
    )

    assert version.unit is None
    assert group["challenge"]["goal"]["unit"] is None