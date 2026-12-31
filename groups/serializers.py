from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone
from rest_framework import serializers

from challenges.serializers import (
    ChallengeCreateSerializer, ChallengeReadSerializer, PlantInputSerializer,
    ReminderInputSerializer, TabCountsSerializer,
)
from .models import HabitGroup, GroupInvitation, GroupInviteLink, GroupWarning


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({key: 'فیلد ناشناخته است.' for key in sorted(unknown)})
        return super().to_internal_value(data)


class GroupChallengeInput(ChallengeCreateSerializer):
    # The group wizard has no mandatory plant-selection step. Same choices as personal habits.
    plant = PlantInputSerializer(required=False, default=lambda: {'species': 'pothos', 'nickname': ''})

    def to_internal_value(self, data):
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({key: 'فیلد ناشناخته است.' for key in sorted(unknown)})
            for key, fields in [
                    ('plant', {'species', 'nickname'}),
                    ('reminder', {
                        'enabled',
                        'local_time',
                        'remind_before_minutes',
                        'message',
                    }),
                ]:
                if isinstance(data.get(key), dict) and set(data[key]) - fields:
                    raise serializers.ValidationError({key: 'فیلد ناشناخته است.'})
        return super().to_internal_value(data)

    def validate(self, attrs):
        existing = self.context.get('challenge')
        if existing is not None:
            version = existing.versions.order_by('-version_no').first()
            try:
                today = timezone.localdate(timezone=ZoneInfo(version.timezone))
            except (ZoneInfoNotFoundError, ValueError):
                raise serializers.ValidationError({'timezone': 'منطقه زمانی حساب معتبر نیست.'})
            if attrs['start_date'] != version.start_date and attrs['start_date'] < today:
                raise serializers.ValidationError({'start_date': 'تاریخ شروع جدید نباید در گذشته باشد.'})
        return super().validate(attrs)

    def validate_policy_config(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError('policy_config باید JSON object باشد.')
        return value


class GroupFields(StrictSerializer):
    name = serializers.CharField(max_length=150)
    goal = serializers.CharField(max_length=2000)
    description = serializers.CharField(max_length=2000, allow_blank=True, required=False, default='')
    visibility = serializers.ChoiceField(choices=HabitGroup.Visibility.choices, default='private')
    join_policy = serializers.ChoiceField(choices=['open', 'invite_only'], required=False)
    warning_after_days = serializers.IntegerField(min_value=1, max_value=730, allow_null=True, required=False, default=None)

    def validate(self, attrs):
        if 'join_policy' not in attrs:
            attrs['join_policy'] = 'open' if attrs['visibility'] == 'public' else 'invite_only'
        if attrs['visibility'] == 'private' and attrs['join_policy'] != 'invite_only':
            raise serializers.ValidationError({'join_policy': 'عضویت گروه خصوصی فقط از طریق دعوت یا لینک است.'})
        return attrs


class GroupCreateInput(GroupFields):
    challenge = GroupChallengeInput()
    invitee_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, default=list, max_length=50)


class GroupChallengePatchInput(GroupChallengeInput):
    # Schema for a nested PATCH; validation occurs after merging in the service.
    def get_fields(self):
        fields = super().get_fields()
        for field in fields.values():
            field.required = False
            field.default = serializers.empty
        return fields


class GroupPatchInput(StrictSerializer):
    name = serializers.CharField(max_length=150, required=False)
    goal = serializers.CharField(max_length=2000, required=False)
    description = serializers.CharField(max_length=2000, allow_blank=True, required=False)
    visibility = serializers.ChoiceField(choices=HabitGroup.Visibility.choices, required=False)
    join_policy = serializers.ChoiceField(choices=['open', 'invite_only'], required=False)
    warning_after_days = serializers.IntegerField(min_value=1, max_value=730, allow_null=True, required=False)
    challenge = GroupChallengePatchInput(required=False)


class InviteInput(StrictSerializer):
    user_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), min_length=1, max_length=50)


class InviteResponseInput(StrictSerializer):
    action = serializers.ChoiceField(choices=['accept', 'reject'])


class LinkInput(StrictSerializer):
    expires_in_days = serializers.IntegerField(min_value=1, max_value=30, default=7)


class JoinLinkInput(StrictSerializer):
    token = serializers.RegexField(regex=r'^[A-Za-z0-9_-]{43}$', max_length=43)


class PersonalSettingsInput(StrictSerializer):
    plant = PlantInputSerializer(required=False)
    reminder = ReminderInputSerializer(required=False)


class UserSummary(serializers.Serializer):
    id = serializers.IntegerField()
    username = serializers.CharField()
    full_name = serializers.CharField()


class MemberSummary(serializers.Serializer):
    id = serializers.IntegerField()
    user = UserSummary()
    role = serializers.CharField()
    joined_at = serializers.DateTimeField()
    progress_percentage = serializers.IntegerField()
    completed_periods = serializers.IntegerField()
    total_periods = serializers.IntegerField()
    current_streak = serializers.IntegerField()
    best_streak = serializers.IntegerField()
    due_today = serializers.BooleanField()
    done_today = serializers.BooleanField()
    habit_status = serializers.CharField()


class GroupSummary(serializers.ModelSerializer):
    member_count = serializers.IntegerField(read_only=True)
    is_member = serializers.BooleanField(read_only=True)
    challenge_title = serializers.CharField(source='challenge.title', read_only=True)

    class Meta:
        model = HabitGroup
        fields = ['id', 'group_code', 'name', 'goal', 'description', 'visibility', 'join_policy', 'member_count', 'is_member', 'challenge_title']


class GroupRead(serializers.ModelSerializer):
    created_by = UserSummary(source='challenge.created_by', read_only=True)
    my_role = serializers.CharField(read_only=True)
    can_edit = serializers.BooleanField(read_only=True)
    member_count = serializers.IntegerField(read_only=True)
    members = MemberSummary(many=True, read_only=True)
    challenge = ChallengeReadSerializer(read_only=True)
    version_effective_from = serializers.DateTimeField(read_only=True)
    today_goal = serializers.JSONField(read_only=True, allow_null=True)
    progress_percentage = serializers.IntegerField(source='challenge.stats.progress_percentage', read_only=True)

    class Meta:
        model = HabitGroup
        fields = ['id', 'group_code', 'name', 'goal', 'description', 'visibility', 'join_policy', 'warning_after_days', 'created_at', 'updated_at', 'created_by', 'my_role', 'can_edit', 'member_count', 'members', 'challenge', 'version_effective_from', 'today_goal', 'progress_percentage']


class GroupList(serializers.Serializer):
    counts = TabCountsSerializer()
    results = GroupRead(many=True)


class InvitationRead(serializers.ModelSerializer):
    group_name = serializers.CharField(source='group.name', read_only=True)
    challenge_title = serializers.CharField(source='group.challenge.title', read_only=True)
    inviter = UserSummary(source='inviter_member.user', read_only=True)
    invitee = UserSummary(source='invitee_user', read_only=True)

    class Meta:
        model = GroupInvitation
        fields = ['id', 'group', 'group_name', 'challenge_title', 'inviter', 'invitee', 'status', 'expires_at', 'responded_at', 'created_at']


class LinkRead(serializers.ModelSerializer):
    class Meta:
        model = GroupInviteLink
        fields = ['id', 'expires_at', 'revoked_at', 'created_at']



class LinkCreated(LinkRead):
    token = serializers.CharField()
    share_path = serializers.CharField()
    share_url = serializers.CharField()

    class Meta(LinkRead.Meta):
        fields = LinkRead.Meta.fields + [
            'token',
            'share_path',
            'share_url',
        ]



class JoinResult(serializers.Serializer):
    group = GroupRead()


class WarningInput(StrictSerializer):
    message = serializers.CharField(max_length=500)


class WarningRead(serializers.ModelSerializer):
    group_name = serializers.CharField(source='group.name', read_only=True)
    sender = UserSummary(source='sender.user', read_only=True)
    recipient = UserSummary(source='recipient.user', read_only=True)

    class Meta:
        model = GroupWarning
        fields = ['id', 'group', 'group_name', 'sender', 'recipient', 'message', 'created_at', 'read_at']



from rest_framework import serializers
from .models import GroupMessage


class GroupMessageSerializer(serializers.ModelSerializer):
    sender = serializers.SerializerMethodField()

    class Meta:
        model = GroupMessage
        fields = [
            "id",
            "group_id",
            "sender",
            "content",
            "created_at",
        ]
        read_only_fields = fields

    def get_sender(self, obj):
        return {
            "id": obj.sender.user_id,
            "member_id": obj.sender_id,
            "full_name": obj.sender.user.full_name,
        }