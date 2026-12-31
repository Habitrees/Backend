import base64
import hashlib
import hmac
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError, NotFound

from challenges.calendar_utils import format_jalali_date
from challenges.models import Challenge, ChallengeVersion, HabitPeriod, Participation, UserPlant
from challenges.scheduling import challenge_end_date, scheduled_periods, due_dates_for_window, OPEN_PERIOD_LOOKAHEAD_DAYS, MAX_DURATION_DAYS
from challenges.services import (current_version, day_start, local_today, metrics, save_plant, save_reminder, period_dates, normalize_nickname, period_outcome)
from .models import HabitGroup, GroupMember, GroupInvitation, GroupInviteLink
from .serializers import GroupFields, GroupChallengeInput, GroupRead, PersonalSettingsInput

MAX_MEMBERS = 50
INVITE_DAYS = 7
VERSION_FIELDS = ('goal_type', 'target_value', 'unit', 'comparison', 'binary_success', 'period_type', 'schedule_rule', 'start_date', 'duration_days', 'timezone', 'streak_policy', 'policy_config')
GROUP_FIELDS = ('name', 'goal', 'description', 'visibility', 'join_policy', 'warning_after_days')


def lock_group(pk):
    # All group mutations serialize on the same row. Call within transaction.atomic.
    return get_object_or_404(HabitGroup.objects.select_for_update(), pk=pk, challenge__status='active')


def membership(group, user, *, admin=False):
    member = group.memberships.filter(user=user, status='active').first()
    if not member:
        raise NotFound()
    if admin and (member.role != 'admin' or group.challenge.created_by_id != user.pk):
        raise PermissionDenied('فقط سازنده گروه مجاز است.')
    return member


def ensure_member_periods(participation, version, *, today=None):
    """Use shared schedule, but do not require periods before the member joined or while absent."""
    zone = ZoneInfo(version.timezone)
    today = today or local_today(version)
    first = max(version.start_date, participation.joined_at.astimezone(zone).date(), version.effective_from.astimezone(zone).date())
    latest = participation.periods.filter(version=version).order_by('-ends_at').first()
    if latest:
        first = max(first, latest.ends_at.astimezone(zone).date())
    end = challenge_end_date(version.start_date, version.duration_days)
    if end is None:
        horizon = max(today, version.start_date, participation.joined_at.astimezone(zone).date(), version.effective_from.astimezone(zone).date()) + timedelta(days=OPEN_PERIOD_LOOKAHEAD_DAYS)
        # Generate full final calendar window, not a split week/month at the rolling horizon.
        end = horizon + timedelta(days=31)
    else:
        horizon = end
    if first > end:
        return
    rows = [HabitPeriod(participation=participation, version=version, starts_at=day_start(start, zone), ends_at=day_start(finish + timedelta(days=1), zone))
            for start, finish, _ in scheduled_periods(first, end, version.period_type, version.schedule_rule) if start <= horizon]
    HabitPeriod.objects.bulk_create(rows, ignore_conflicts=True)


def truncate_periods(participation, cutoff):
    """Discard only future schedule windows; keep every previously recorded log."""
    zone = ZoneInfo(current_version(participation.challenge).timezone)
    boundary = day_start(cutoff, zone)
    future = participation.periods.filter(starts_at__gte=boundary)
    if future.filter(logs__isnull=False).exists():
        raise ValidationError({'challenge': 'تغییر برنامه با عملکرد ثبت‌شده تداخل دارد.'})
    future.delete()
    for period in participation.periods.filter(starts_at__lt=boundary, ends_at__gt=boundary).select_related('version'):
        start, _ = period_dates(period)
        end = cutoff - timedelta(days=1)
        if period.logs.filter(local_date__gte=cutoff).exists():
            raise ValidationError({'challenge': 'تغییر برنامه با عملکرد ثبت‌شده تداخل دارد.'})
        if not due_dates_for_window(start, end, period.version.period_type, period.version.schedule_rule):
            if period.logs.exists():
                raise ValidationError({'challenge': 'بازه دارای عملکرد قابل حذف نیست.'})
            period.delete()
        else:
            period.ends_at = boundary
            today = local_today(period.version)
            _, last_due, is_success, _, _ = period_outcome(period, today)
            period.result = 'success' if is_success else ('failure' if last_due is not None and last_due < today else 'pending')
            period.finalized_at = timezone.now() if period.result != 'pending' else None
            period.save(update_fields=['ends_at', 'result', 'finalized_at'])


def check_nickname(user, plant, challenge=None):
    nickname = normalize_nickname(plant.get('nickname', ''))
    if nickname and UserPlant.objects.filter(owner_user=user, normalized_nickname=nickname).exclude(participation__challenge=challenge).exists():
        raise ValidationError({'plant': {'nickname': 'این نام گیاه قبلاً استفاده شده است.'}})


def add_member(group, user, *, invited=False, role='member', plant=None, reminder=None):
    challenge = group.challenge
    version = current_version(challenge)
    old = group.memberships.filter(user=user).first()
    if old and old.status == 'active':
        return old
    if old and old.status == 'removed' and not invited:
        raise PermissionDenied('برای عضویت مجدد به دعوت مستقیم مدیر نیاز دارید.')
    if not user.is_active:
        raise ValidationError({'user': 'کاربر فعال نیست.'})
    if group.memberships.filter(status='active').count() >= MAX_MEMBERS:
        raise ValidationError({'group': 'ظرفیت گروه تکمیل است.'})
    today = local_today(version)
    end = challenge_end_date(version.start_date, version.duration_days)
    if end is not None and today > end:
        raise ValidationError({'group': 'زمان چالش به پایان رسیده است.'})
    now = timezone.now()
    if old:
        member = old
        member.status, member.left_at, member.joined_at = 'active', None, now
        member.save(update_fields=['status', 'left_at', 'joined_at'])
    else:
        member = GroupMember.objects.create(group=group, user=user, role=role)
    participation, created = Participation.objects.get_or_create(user=user, challenge=challenge)
    if not created:
        participation.joined_at = now
        participation.status = 'active'
        participation.completed_at = None
        participation.save(update_fields=['joined_at', 'status', 'completed_at'])
    if created:
        if plant is None:
            # Plant species is personal; a disabled default must not prevent membership.
            from challenges.models import PlantSpecies
            options = [code for code in PlantSpecies.Code.values if not PlantSpecies.objects.filter(code=code, is_active=False).exists()]
            if not options:
                raise ValidationError({'plant': 'هیچ گونه گیاه فعالی وجود ندارد.'})
            plant = {'species': options[0], 'nickname': ''}
        check_nickname(user, plant)
        save_plant(participation, plant)
        save_reminder(participation, reminder or {}, version.timezone)
    ensure_member_periods(participation, version)
    group.invitations.filter(invitee_user=user, status='pending', expires_at__lte=now).update(status='expired', responded_at=now)
    group.invitations.filter(invitee_user=user, status='pending', expires_at__gt=now).update(status='accepted', responded_at=now)
    return member


def send_invitations(group, admin, ids):
    ids = list(dict.fromkeys(ids))
    users = get_user_model().objects.filter(pk__in=ids, is_active=True).in_bulk()
    if set(ids) != set(users):
        raise ValidationError({'user_ids': 'حداقل یکی از کاربران یافت نشد یا فعال نیست.'})
    if group.memberships.filter(user_id__in=ids, status='active').exists():
        raise ValidationError({'user_ids': 'عضو فعلی گروه را نمی‌توان دعوت کرد.'})
    now = timezone.now()
    group.invitations.filter(status='pending', expires_at__lte=now).update(status='expired', responded_at=now)
    return [GroupInvitation.objects.get_or_create(group=group, invitee_user=users[pk], status='pending', defaults={'inviter_member': admin, 'expires_at': now + timedelta(days=INVITE_DAYS)})[0] for pk in ids]


@transaction.atomic
def create_group(user, validated):
    data = dict(validated)
    challenge_data = dict(data.pop('challenge'))
    ids = data.pop('invitee_ids', [])
    plant = challenge_data.pop('plant')
    reminder = challenge_data.pop('reminder', {})
    group = HabitGroup.objects.create(**data)
    challenge = Challenge.objects.create(group=group, visibility='group', created_by=user, title=challenge_data.pop('title'), description=challenge_data.pop('description'), habit_kind=challenge_data.pop('habit_kind'))
    group.challenge = challenge
    zone = ZoneInfo(challenge_data['timezone'])
    ChallengeVersion.objects.create(challenge=challenge, effective_from=day_start(timezone.localdate(timezone=zone), zone), **challenge_data)
    admin = add_member(group, user, role='admin', plant=plant, reminder=reminder)
    send_invitations(group, admin, ids)
    return group


def current_input(challenge, participation):
    version = current_version(challenge)
    reminder = participation.reminders.order_by('id').first()
    return {
        'title': challenge.title, 'description': challenge.description, 'habit_kind': challenge.habit_kind,
        'start_date': format_jalali_date(version.start_date), 'duration_days': version.duration_days,
        'goal_type': version.goal_type, 'target_value': version.target_value, 'unit': version.unit,
        'period_type': version.period_type, 'schedule_rule': version.schedule_rule,
        'streak_policy': version.streak_policy, 'policy_config': version.policy_config,
        'plant': {'species': participation.plant.species.code, 'nickname': participation.plant.nickname},
        'reminder': {
            'enabled': reminder.enabled,
            'local_time': reminder.local_time,
            'remind_before_minutes': reminder.remind_before_minutes,
            'message': reminder.message,
        } if reminder else {
            'enabled': False,
            'local_time': None,
            'remind_before_minutes': 120,
            'message': '',
        },
    }


def merge_challenge_input(challenge, participation, patch):
    if not isinstance(patch, dict):
        raise ValidationError({'challenge': 'باید JSON object باشد.'})
    merged = current_input(challenge, participation)
    for key, value in patch.items():
        if key not in merged:
            raise ValidationError({key: 'فیلد قابل ویرایش نیست.'})
        if key in ('plant', 'reminder'):
            if not isinstance(value, dict):
                raise ValidationError({key: 'باید JSON object باشد.'})
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    if patch.get('goal_type') == 'binary' and current_version(challenge).goal_type != 'binary':
        for key in ('unit', 'target_value'):
            if key not in patch:
                merged[key] = None
    if 'period_type' in patch and patch['period_type'] != current_version(challenge).period_type and 'schedule_rule' not in patch:
        merged['schedule_rule'] = {}
    return merged


def edit_group(group, user, patch, request):
    if not isinstance(patch, dict):
        raise ValidationError('بدنه باید JSON object باشد.')
    if set(patch) - set(GROUP_FIELDS) - {'challenge'}:
        raise ValidationError('فیلد ناشناخته یا غیرقابل ویرایش است.')
    challenge = group.challenge
    merged = {key: getattr(group, key) for key in GROUP_FIELDS}
    merged.update({key: patch[key] for key in GROUP_FIELDS if key in patch})
    if 'visibility' in patch and patch['visibility'] != group.visibility and 'join_policy' not in patch:
        merged.pop('join_policy')
    serializer = GroupFields(data=merged)
    serializer.is_valid(raise_exception=True)
    fields = serializer.validated_data
    if 'challenge' in patch:
        participation = challenge.participations.get(user=user)
        serializer = GroupChallengeInput(data=merge_challenge_input(challenge, participation, patch['challenge']), context={'request': request, 'challenge': challenge})
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        plant, reminder = data.pop('plant'), data.pop('reminder')
        old = current_version(challenge)
        version_data = {key: data.pop(key) for key in VERSION_FIELDS}
        changed = data['habit_kind'] != challenge.habit_kind or any(getattr(old, key) != value for key, value in version_data.items())
        if changed:
            today = local_today(old)
            zone = ZoneInfo(old.timezone)
            has_logs_today = challenge.participations.filter(periods__logs__local_date=today).exists()
            cutoff = max(today + timedelta(days=1 if has_logs_today else 0), old.effective_from.astimezone(zone).date())
            start = version_data['start_date']
            if (start - today).days > MAX_DURATION_DAYS:
                raise ValidationError({'start_date': 'تاریخ شروع بیش از حد دور است.'})
            first = max(start, cutoff)
            end = challenge_end_date(start, version_data['duration_days'])
            if end is None:
                end = first + timedelta(days=OPEN_PERIOD_LOOKAHEAD_DAYS)
            if not list(scheduled_periods(first, end, version_data['period_type'], version_data['schedule_rule'])):
                raise ValidationError({'challenge': 'در برنامه جدید هیچ نوبت آینده‌ای وجود ندارد؛ تاریخ یا مدت را اصلاح کنید.'})
            active = list(challenge.participations.filter(user__group_memberships__group=group, user__group_memberships__status='active'))
            for item in active:
                truncate_periods(item, cutoff)
            new = ChallengeVersion.objects.create(challenge=challenge, version_no=old.version_no + 1, effective_from=day_start(cutoff, zone), **version_data)
            for item in active:
                ensure_member_periods(item, new)
                item.status = 'active'
                item.completed_at = None
                item.save(update_fields=['status', 'completed_at'])
        for key, value in data.items():
            setattr(challenge, key, value)
        challenge.save(update_fields=list(data))
        check_nickname(user, plant, challenge)
        save_plant(participation, plant)
        save_reminder(participation, reminder, old.timezone)
    if fields['visibility'] != group.visibility:
        group.invite_links.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
    for key, value in fields.items():
        setattr(group, key, value)
    group.save(update_fields=[*fields, 'updated_at'])
    return group


def remove_member(group, member, *, removed):
    if member.role == 'admin' or member.user_id == group.challenge.created_by_id:
        raise ValidationError({'member': 'سازنده گروه قابل حذف یا خروج نیست.'})
    now = timezone.now()
    participation = group.challenge.participations.get(user=member.user)
    version = current_version(group.challenge)
    today = local_today(version)
    # Keep today's record if it exists; don't charge for any absence afterwards.
    cutoff = today + timedelta(days=1 if participation.periods.filter(logs__local_date=today).exists() else 0)
    truncate_periods(participation, cutoff)
    participation.status = 'archived'
    participation.save(update_fields=['status'])
    participation.reminders.update(enabled=False)
    UserPlant.objects.filter(participation=participation).update(show_in_garden=False, garden_selected_at=None)
    member.status = 'removed' if removed else 'left'
    member.left_at = now
    member.save(update_fields=['status', 'left_at'])
    group.invitations.filter(invitee_user=member.user, status='pending').update(status='revoked', responded_at=now)


def update_personal_settings(group, user, patch):
    participation = group.challenge.participations.get(user=user)
    current = current_input(group.challenge, participation)
    if not isinstance(patch, dict) or set(patch) - {'plant', 'reminder'}:
        raise ValidationError('فقط plant و reminder مجاز هستند.')
    for key, value in patch.items():
        if not isinstance(value, dict) or set(value) - set(current[key]):
            raise ValidationError({key: 'فیلد نامعتبر است.'})
        current[key].update(value)
    serializer = PersonalSettingsInput(data={key: current[key] for key in patch})
    serializer.is_valid(raise_exception=True)
    if 'plant' in patch:
        plant = serializer.validated_data['plant']
        check_nickname(user, plant, group.challenge)
        save_plant(participation, plant)
    if 'reminder' in patch:
        save_reminder(participation, serializer.validated_data['reminder'], current_version(group.challenge).timezone)


def issue_link(group, admin, days):
    if group.visibility != 'private':
        raise ValidationError({'group': 'لینک خصوصی فقط برای گروه خصوصی است.'})
    now = timezone.now()
    group.invite_links.filter(revoked_at__isnull=True).update(revoked_at=now)
    nonce = uuid.uuid4()
    token = derive_token(group.pk, nonce)
    link = GroupInviteLink.objects.create(group=group, created_by_member=admin, token_nonce=nonce, token_hash=hash_token(token), expires_at=now + timedelta(days=days))
    return expose_link(link)


def derive_token(group_id, nonce):
    message = f'habitree-group-link-v1:{group_id}:{nonce}'.encode()
    digest = hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip('=')



def expose_link(link):
    token = derive_token(link.group_id, link.token_nonce)

    if not hmac.compare_digest(hash_token(token), link.token_hash):
        raise NotFound('لینک نیاز به تولید مجدد دارد.')

    link.token = token

    link.share_path = '/groups/join?token=' + token

    link.share_url = (
        settings.FRONTEND_BASE_URL + link.share_path
    )

    return link


def hash_token(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def load_group(group, user):
    """Caller holds group lock. Other members' raw logs and personal settings never leave the backend."""
    member = membership(group, user)
    challenge = group.challenge
    version = current_version(challenge)
    members = list(group.memberships.filter(status='active', user__is_active=True).select_related('user').order_by('id'))
    ids = [m.user_id for m in members]
    for p in challenge.participations.filter(user_id__in=ids):
        ensure_member_periods(p, version)
    participants = {p.user_id: p for p in challenge.participations.filter(user_id__in=ids).select_related('plant__species').prefetch_related('reminders', Prefetch('periods', queryset=HabitPeriod.objects.select_related('version').prefetch_related('logs').order_by('starts_at')))}
    challenge.current_versions = [version]
    now = timezone.now()
    for item in members:
        challenge.own_participations = [participants[item.user_id]]
        stats = metrics(challenge, now=now)
        for key in ('progress_percentage', 'completed_periods', 'total_periods', 'current_streak', 'best_streak', 'due_today', 'done_today', 'habit_status'):
            setattr(item, key, stats[key])
        if item.user_id == user.pk:
            challenge.stats = stats
    challenge.own_participations = [participants[user.pk]]
    group.members = members
    group.member_count = len(members)
    group.my_role = member.role
    group.can_edit = member.role == 'admin' and challenge.created_by_id == user.pk
    group.version_effective_from = version.effective_from
    group.today_goal = None
    if challenge.stats['due_today']:
        today = challenge.stats['local_date']
        for period in participants[user.pk].periods.all():
            start, end = period_dates(period)
            if start <= today <= end and today in due_dates_for_window(start, end, period.version.period_type, period.version.schedule_rule):
                v = period.version
                group.today_goal = {'version_no': v.version_no, 'goal_type': v.goal_type, 'target_value': str(v.target_value) if v.target_value is not None else None, 'unit': v.unit, 'comparison': v.comparison, 'binary_success': v.binary_success}
                break
    return group


def representation(group, user):
    return GroupRead(load_group(group, user)).data
