from rest_framework import serializers

from challenges.serializers import JalaliDateField


MAX_CUSTOM_RANGE_DAYS = 366


class GrowthReportQuerySerializer(serializers.Serializer):
    period = serializers.ChoiceField(
        choices=("daily", "weekly", "monthly"),
        required=False,
    )

    date = JalaliDateField(required=False)
    start_date = JalaliDateField(required=False)
    end_date = JalaliDateField(required=False)

    habit_id = serializers.IntegerField(
        required=False,
        min_value=1,
    )

    habit_kind = serializers.ChoiceField(
        choices=("all", "positive", "negative"),
        required=False,
        default="all",
    )

    goal_type = serializers.ChoiceField(
        choices=("all", "time", "count", "binary"),
        required=False,
        default="all",
    )

    visibility = serializers.ChoiceField(
        choices=("all", "personal", "group"),
        required=False,
        default="all",
    )

    def validate(self, attrs):
        start_date = attrs.get("start_date")
        end_date = attrs.get("end_date")

        if (start_date is None) != (end_date is None):
            raise serializers.ValidationError({
                "date_range": "هر دو فیلد start_date و end_date باید ارسال شوند."
            })

        if start_date is not None:
            if "date" in attrs or "period" in attrs:
                raise serializers.ValidationError({
                    "date_range": (
                        "برای گزارش بازه دلخواه، start_date و end_date را "
                        "بدون date و period ارسال کنید."
                    )
                })

            if start_date > end_date:
                raise serializers.ValidationError({
                    "end_date": "تاریخ پایان نمی‌تواند قبل از تاریخ شروع باشد."
                })

            range_days = (end_date - start_date).days + 1
            if range_days > MAX_CUSTOM_RANGE_DAYS:
                raise serializers.ValidationError({
                    "date_range": (
                        f"بازه گزارش نمی‌تواند بیشتر از "
                        f"{MAX_CUSTOM_RANGE_DAYS} روز باشد."
                    )
                })

        elif "period" not in attrs:
            attrs["period"] = "weekly"

        return attrs


class GrowthReportResponseSerializer(serializers.Serializer):
    period = serializers.CharField()
    date = serializers.CharField()

    range = serializers.JSONField()
    filters = serializers.JSONField()
    options = serializers.JSONField()
    summary = serializers.JSONField()
    chart = serializers.JSONField()

    habits = serializers.ListField(
        child=serializers.JSONField()
    )
