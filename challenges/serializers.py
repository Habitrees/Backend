from datetime import date, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone as django_timezone
from rest_framework import serializers

from .calendar_utils import format_jalali_date, parse_jalali_date
from .models import Challenge, ChallengeVersion, PlantSpecies, Reminder, UserPlant
from .scheduling import (
    DEFAULT_DURATION_DAYS,
    MAX_DURATION_DAYS,
    OPEN_PERIOD_LOOKAHEAD_DAYS,
    scheduled_periods,
)
from .services import normalize_nickname, plant_stage_from_progress


class JalaliDateField(serializers.Field):
    """REST field: Jalali YYYY-MM-DD in/out; Gregorian date internally."""

    default_error_messages = {
        "invalid": "تاریخ باید به‌صورت شمسی و با قالب YYYY-MM-DD ارسال شود.",
    }

    def to_internal_value(self, value):
        try:
            return parse_jalali_date(value)
        except (TypeError, ValueError, OverflowError):
            self.fail("invalid")

    def to_representation(self, value):
        if value is None:
            return None
        return format_jalali_date(value)


class ScheduleRuleSerializer(serializers.Serializer):
    # Persian week order: Saturday=0, Sunday=1, Monday=2, ..., Friday=6.
    weekdays = serializers.ListField(
        child=serializers.IntegerField(min_value=0, max_value=6),
        required=False,
        allow_empty=False,
    )
    month_day = serializers.IntegerField(min_value=1, max_value=31, required=False)

    def to_internal_value(self, data):
        if not isinstance(data, dict):
            raise serializers.ValidationError("schedule_rule باید یک شیء JSON باشد.")
        unknown = set(data) - {"weekdays", "month_day"}
        if unknown:
            raise serializers.ValidationError({"detail": "فیلد نامعتبر در schedule_rule وجود دارد."})
        return super().to_internal_value(data)


class PlantInputSerializer(serializers.Serializer):
    species = serializers.ChoiceField(choices=PlantSpecies.Code.choices)
    nickname = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
        default="",
    )

    def validate_species(self, value):
        if PlantSpecies.objects.filter(code=value, is_active=False).exists():
            raise serializers.ValidationError("این نوع گیاه فعال نیست.")
        return value


class ReminderInputSerializer(serializers.Serializer):
    enabled = serializers.BooleanField(required=False, default=False)

    local_time = serializers.TimeField(
        required=False,
        allow_null=True,
        default=None,
    )

    remind_before_minutes = serializers.IntegerField(
        min_value=0,
        max_value=1440,
        required=False,
        default=120,
    )

    message = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
        default="",
    )

    def validate(self, attrs):
        if attrs.get("enabled") and attrs.get("local_time") is None:
            raise serializers.ValidationError({
                "local_time": "برای یادآوری فعال، ساعت انجام عادت را انتخاب کنید."
            })

        return attrs

class ChallengeCreateSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=150)
    description = serializers.CharField(required=False, allow_blank=True, max_length=2000, default="")
    habit_kind = serializers.ChoiceField(choices=Challenge.Kind.choices)
    start_date = JalaliDateField()
    duration_days = serializers.IntegerField(
        min_value=1,
        max_value=MAX_DURATION_DAYS,
        required=False,
        allow_null=True,
        default=DEFAULT_DURATION_DAYS,
    )

    goal_type = serializers.ChoiceField(choices=ChallengeVersion.Goal.choices)
    target_value = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        allow_null=True,
        default=None,
    )
    unit = serializers.CharField(
    max_length=32,
    required=False,
    allow_null=True,
    allow_blank=True,
    default=None,
    )

    period_type = serializers.ChoiceField(choices=ChallengeVersion.Period.choices)
    schedule_rule = ScheduleRuleSerializer(required=False, default=dict)
    streak_policy = serializers.ChoiceField(choices=ChallengeVersion.Policy.choices, default="strict")
    policy_config = serializers.JSONField(required=False, default=dict)

    plant = PlantInputSerializer()
    reminder = ReminderInputSerializer(required=False, default=dict)

    def validate(self, attrs):
        user = self.context["request"].user
        existing = self.context.get("challenge")

        version = None
        if existing is not None:
            version = existing.versions.order_by("-version_no").first()

        timezone_name = version.timezone if version else (getattr(user, "timezone", None) or "Asia/Tehran")
        try:
            zone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            raise serializers.ValidationError({"timezone": "منطقه زمانی حساب معتبر نیست."})

        today = django_timezone.localdate(timezone=zone)
        if existing is None:
            if attrs["start_date"] < today:
                raise serializers.ValidationError({"start_date": "تاریخ شروع نباید در گذشته باشد."})
            if (attrs["start_date"] - today).days > MAX_DURATION_DAYS:
                raise serializers.ValidationError({"start_date": "تاریخ شروع بیش از حد دور است."})

        attrs["timezone"] = timezone_name

        # Goal validation and derived comparison semantics.
        is_binary = attrs["goal_type"] == "binary"
        is_positive = attrs["habit_kind"] == "positive"
        if is_binary:
            if attrs.get("target_value") is not None or attrs.get("unit") not in (None, ""):
                raise serializers.ValidationError("برای هدف انجام/عدم انجام، مقدار و واحد عددی نفرستید.")
            attrs["target_value"] = None
            attrs["unit"] = None
            attrs["comparison"] = "eq"
            # binary_value describes whether the behavior happened. For a negative
            # habit, success means that the behavior did NOT happen.
            attrs["binary_success"] = is_positive
        else:
            target = attrs.get("target_value")
            if target is None:
                raise serializers.ValidationError({"target_value": "مقدار هدف الزامی است."})
            if target < 0 or (is_positive and target == 0):
                raise serializers.ValidationError({"target_value": "مقدار هدف معتبر نیست."})
            if not attrs.get("unit"):
                raise serializers.ValidationError({"unit": "واحد هدف الزامی است."})
            attrs["comparison"] = "gte" if is_positive else "lte"
            attrs["binary_success"] = None

        # Schedule validation. Daily is every day; weekly selects weekdays;
        # monthly selects one Jalali month day.
        rule = dict(attrs.get("schedule_rule") or {})
        period_type = attrs["period_type"]
        if period_type == "daily":
            if rule:
                raise serializers.ValidationError({"schedule_rule": "برای برنامه روزانه schedule_rule باید خالی باشد."})
        elif period_type == "weekly":
            weekdays = rule.get("weekdays")
            if not weekdays:
                raise serializers.ValidationError({"schedule_rule": {"weekdays": "حداقل یک روز هفته را انتخاب کنید."}})
            if "month_day" in rule:
                raise serializers.ValidationError({"schedule_rule": "برای برنامه هفتگی فقط weekdays مجاز است."})
            if len(weekdays) != len(set(weekdays)):
                raise serializers.ValidationError({"schedule_rule": {"weekdays": "روز تکراری مجاز نیست."}})
            rule["weekdays"] = sorted(weekdays)
        elif period_type == "monthly":
            if "weekdays" in rule or "month_day" not in rule:
                raise serializers.ValidationError({"schedule_rule": {"month_day": "یک روز از ماه (۱ تا ۳۱) را انتخاب کنید."}})
            if set(rule) != {"month_day"}:
                raise serializers.ValidationError({"schedule_rule": "برای برنامه ماهانه فقط month_day مجاز است."})
        attrs["schedule_rule"] = rule


        # Check at least one scheduled interval exists in the challenge window.
        duration = attrs.get("duration_days", DEFAULT_DURATION_DAYS)
        if duration is None:
            check_end = max(attrs["start_date"], today) + timedelta(days=OPEN_PERIOD_LOOKAHEAD_DAYS)
        else:
            check_end = attrs["start_date"] + timedelta(days=duration - 1)
        if not list(scheduled_periods(attrs["start_date"], check_end, period_type, rule)):
            raise serializers.ValidationError({"schedule_rule": "در بازه انتخاب‌شده هیچ نوبتی برای عادت وجود ندارد."})

        # Nickname is optional. Only non-empty nicknames must be unique per user.
        nickname = normalize_nickname(attrs["plant"].get("nickname", ""))
        if nickname:
            names = UserPlant.objects.filter(owner_user=user, normalized_nickname=nickname)
            if existing is not None:
                names = names.exclude(participation__challenge=existing)
            if names.exists():
                raise serializers.ValidationError({"plant": {"nickname": "این نام گیاه قبلاً استفاده شده است."}})

        attrs["policy_config"] = attrs.get("policy_config") or {}
        return attrs


class GardenToggleSerializer(serializers.Serializer):
    show_in_garden = serializers.BooleanField()


class LogInputSerializer(serializers.Serializer):
    numeric_value = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=0,
        required=False,
        allow_null=True,
    )
    binary_value = serializers.BooleanField(required=False, allow_null=True)
    note = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")

    def validate(self, attrs):
        if attrs.get("numeric_value") is not None and attrs.get("binary_value") is not None:
            raise serializers.ValidationError("numeric_value و binary_value را هم‌زمان ارسال نکنید.")
        return attrs


class UserPlantSerializer(serializers.ModelSerializer):
    species = serializers.CharField(source="species.code", read_only=True)
    stage = serializers.SerializerMethodField()

    class Meta:
        model = UserPlant
        fields = [
            "id",
            "species",
            "nickname",
            "show_in_garden",
            "garden_selected_at",
            "stage",
        ]

    def get_stage(self, obj):
        progress = self.context.get("progress_percentage", 0)
        return plant_stage_from_progress(progress)


class ChallengeReadSerializer(serializers.ModelSerializer):
    goal = serializers.SerializerMethodField()
    schedule = serializers.SerializerMethodField()
    rules = serializers.SerializerMethodField()
    plant = serializers.SerializerMethodField()
    reminder = serializers.SerializerMethodField()

    participation_id = serializers.SerializerMethodField()
    participation_status = serializers.SerializerMethodField()

    progress_percentage = serializers.IntegerField(source="stats.progress_percentage", read_only=True)
    completed_periods = serializers.IntegerField(source="stats.completed_periods", read_only=True)
    total_periods = serializers.IntegerField(source="stats.total_periods", read_only=True)
    current_streak = serializers.IntegerField(source="stats.current_streak", read_only=True)
    best_streak = serializers.IntegerField(source="stats.best_streak", read_only=True)
    streak_unit = serializers.CharField(source="stats.streak_unit", read_only=True)
    local_date = JalaliDateField(source="stats.local_date", read_only=True)
    due_today = serializers.BooleanField(source="stats.due_today", read_only=True)
    done_today = serializers.BooleanField(source="stats.done_today", read_only=True)
    today_log = serializers.JSONField(source="stats.today_log", read_only=True, allow_null=True)
    habit_status = serializers.CharField(source="stats.habit_status", read_only=True)

    class Meta:
        model = Challenge
        fields = [
            "id",
            "title",
            "description",
            "habit_kind",
            "visibility",
            "status",
            "created_at",
            "goal",
            "schedule",
            "rules",
            "plant",
            "reminder",
            "participation_id",
            "participation_status",
            "progress_percentage",
            "completed_periods",
            "total_periods",
            "current_streak",
            "best_streak",
            "streak_unit",
            "local_date",
            "due_today",
            "done_today",
            "today_log",
            "habit_status",
        ]

    def _version(self, obj):
        return obj.current_versions[0]

    def _participation(self, obj):
        return obj.own_participations[0]

    def get_goal(self, obj):
        version = self._version(obj)
        return {
            "goal_type": version.goal_type,
            "target_value": str(version.target_value) if version.target_value is not None else None,
            "unit": version.unit,
            "comparison": version.comparison,
            "binary_success": version.binary_success,
        }

    def get_schedule(self, obj):
        version = self._version(obj)
        end_date = None
        if version.duration_days is not None:
            end_date = version.start_date + timedelta(days=version.duration_days - 1)
        return {
            "period_type": version.period_type,
            "start_date": format_jalali_date(version.start_date),
            "end_date": format_jalali_date(end_date),
            "duration_days": version.duration_days,
            "schedule_rule": version.schedule_rule,
            "timezone": version.timezone,
        }

    def get_rules(self, obj):
        version = self._version(obj)
        return {
            "streak_policy": version.streak_policy,
            "policy_config": version.policy_config,
        }

    def get_plant(self, obj):
        participation = self._participation(obj)
        return UserPlantSerializer(
            participation.plant,
            context={"progress_percentage": obj.stats["progress_percentage"]},
        ).data

    def get_reminder(self, obj):
        participation = self._participation(obj)
        reminder = participation.reminders.order_by("id").first()

        if reminder:
            return {
                "enabled": reminder.enabled,
                "local_time": reminder.local_time.isoformat() if reminder.local_time else None,
                "timezone": reminder.timezone,
                "message": reminder.message,
                "remind_before_minutes": reminder.remind_before_minutes,
            }

        return {
            "enabled": False,
            "local_time": None,
            "timezone": self._version(obj).timezone,
            "message": "",
            "remind_before_minutes": 120,
        }

    def get_participation_id(self, obj):
        return self._participation(obj).pk

    def get_participation_status(self, obj):
        if obj.stats["habit_status"] == "completed":
            return "completed"
        return self._participation(obj).status


class TabCountsSerializer(serializers.Serializer):
    all = serializers.IntegerField()
    today = serializers.IntegerField()
    completed = serializers.IntegerField()


class ChallengeListSerializer(serializers.Serializer):
    counts = TabCountsSerializer()
    results = ChallengeReadSerializer(many=True)


class GardenResponseSerializer(serializers.Serializer):
    slots_total = serializers.IntegerField()
    slots_used = serializers.IntegerField()
    counts = serializers.DictField(child=serializers.IntegerField())
    results = ChallengeReadSerializer(many=True)
