from rest_framework import serializers

from challenges.serializers import JalaliDateField


class GrowthReportQuerySerializer(serializers.Serializer):

    period = serializers.ChoiceField(
        choices=("daily", "weekly", "monthly"),
        required=False,
        default="weekly",
    )

    date = JalaliDateField(required=False)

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