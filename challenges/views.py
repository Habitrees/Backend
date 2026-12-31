from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .calendar_utils import parse_jalali_date
from .models import Challenge, ChallengeVersion, HabitPeriod, Participation, Reminder, UserPlant
from .serializers import (
    ChallengeCreateSerializer,
    ChallengeListSerializer,
    ChallengeReadSerializer,
    GardenToggleSerializer,
    LogInputSerializer,
)
from .services import (
    create_personal_challenge,
    edit_personal_challenge,
    ensure_periods,
    metrics,
    normalize_nickname,
    set_log,
    toggle_garden_visibility,
)


def owned_challenges(user):
    return Challenge.objects.filter(
        created_by=user,
        visibility="personal",
        status="active",
        participations__user=user,
    )


def ensure_user_periods(user):
    """Extend rolling windows for open-ended habits before serializing them."""
    base = owned_challenges(user).prefetch_related("versions", "participations")
    for challenge in base:
        version = challenge.versions.order_by("-version_no").first()
        participation = challenge.participations.filter(user=user).first()
        if version and participation:
            ensure_periods(participation, version)


def read_queryset(user):
    return owned_challenges(user).prefetch_related(
        Prefetch(
            "versions",
            queryset=ChallengeVersion.objects.order_by("-version_no"),
            to_attr="current_versions",
        ),
        Prefetch(
            "participations",
            queryset=(
                Participation.objects.filter(user=user)
                .select_related("plant__species")
                .prefetch_related(
                    "reminders",
                    Prefetch(
                        "periods",
                        queryset=(
                            HabitPeriod.objects.select_related("version")
                            .prefetch_related("logs")
                            .order_by("starts_at")
                        ),
                    ),
                )
            ),
            to_attr="own_participations",
        ),
    )


def load(user, pk):
    base = get_object_or_404(
        owned_challenges(user).prefetch_related("versions", "participations"),
        pk=pk,
    )
    version = base.versions.order_by("-version_no").first()
    participation = base.participations.filter(user=user).first()
    if version and participation:
        ensure_periods(participation, version)

    obj = get_object_or_404(read_queryset(user), pk=pk)
    obj.stats = metrics(obj)
    return obj


def representation(user, pk):
    return ChallengeReadSerializer(load(user, pk)).data


def validate_input(serializer_class, data, request, **extra):
    if not isinstance(data, dict):
        raise serializers.ValidationError("بدنه درخواست باید یک JSON object باشد.")
    serializer = serializer_class(data=data, context={"request": request, **extra})
    unknown = set(data) - set(serializer.fields)
    if unknown:
        raise serializers.ValidationError({"detail": "فیلد ناشناخته در درخواست وجود دارد."})
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def nickname_conflict(user, plant, exclude=None):
    nickname = normalize_nickname(plant.get("nickname", ""))
    if not nickname:
        return
    queryset = UserPlant.objects.filter(owner_user=user, normalized_nickname=nickname)
    if exclude is not None:
        queryset = queryset.exclude(participation__challenge_id=exclude)
    if queryset.exists():
        raise serializers.ValidationError({"plant": {"nickname": "این نام گیاه قبلاً استفاده شده است."}})


def merge_patch(obj, incoming):
    if not isinstance(incoming, dict):
        raise serializers.ValidationError("بدنه درخواست باید JSON object باشد.")

    version = obj.current_versions[0]
    participation = obj.own_participations[0]
    reminder = participation.reminders.order_by("id").first()

    merged = {
        "title": obj.title,
        "description": obj.description,
        "habit_kind": obj.habit_kind,
        "start_date": version.start_date,
        "duration_days": version.duration_days,
        "goal_type": version.goal_type,
        "target_value": version.target_value,
        "unit": version.unit,
        "period_type": version.period_type,
        "schedule_rule": version.schedule_rule,
        "streak_policy": version.streak_policy,
        "policy_config": version.policy_config,
        "plant": {
            "species": participation.plant.species.code,
            "nickname": participation.plant.nickname,
        },
        "reminder": {
            "enabled": reminder.enabled,
            "local_time": reminder.local_time,
            "remind_before_minutes": reminder.remind_before_minutes,
            "message": reminder.message,
        } if reminder else {
            "enabled": False,
            "local_time": None,
            "remind_before_minutes": 120,
            "message": "",
        },
    }

    for key, value in incoming.items():
        if key not in merged:
            raise serializers.ValidationError({key: "این فیلد قابل ویرایش نیست."})
        if key in ("plant", "reminder"):
            if not isinstance(value, dict):
                raise serializers.ValidationError({key: "این بخش باید یک JSON object باشد."})
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value

    # Switching a numeric habit to binary removes numeric-only values.
    if incoming.get("goal_type") == "binary" and version.goal_type != "binary":
        merged["target_value"] = None
        merged["unit"] = None
    return merged


class ChallengeListCreateView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Challenges"],
        responses=ChallengeListSerializer,
        parameters=[
            OpenApiParameter("filter", str, enum=["all", "today", "completed"]),
            OpenApiParameter("ordering", str, enum=["newest", "oldest", "progress", "streak"]),
        ],
    )
    def get(self, request):
        selected = request.query_params.get("filter", "all")
        ordering = request.query_params.get("ordering", "newest")
        if selected not in ("all", "today", "completed"):
            raise serializers.ValidationError({"filter": "فیلتر معتبر نیست."})
        if ordering not in ("newest", "oldest", "progress", "streak"):
            raise serializers.ValidationError({"ordering": "مرتب‌سازی معتبر نیست."})

        ensure_user_periods(request.user)
        order = ("created_at", "pk") if ordering == "oldest" else ("-created_at", "-pk")
        items = list(read_queryset(request.user).order_by(*order))
        now = timezone.now()
        for item in items:
            item.stats = metrics(item, now=now)

        today_items = [
            item for item in items
            if item.stats["due_today"]
            and (item.stats["habit_status"] != "completed" or item.stats["done_today"])
        ]
        completed_items = [item for item in items if item.stats["habit_status"] == "completed"]
        groups = {"all": items, "today": today_items, "completed": completed_items}
        results = groups[selected]

        if ordering in ("progress", "streak"):
            key = "progress_percentage" if ordering == "progress" else "current_streak"
            results = sorted(results, key=lambda item: item.stats[key], reverse=True)

        return Response({
            "counts": {key: len(value) for key, value in groups.items()},
            "results": ChallengeReadSerializer(results, many=True).data,
        })

    @extend_schema(tags=["Challenges"], request=ChallengeCreateSerializer, responses={201: ChallengeReadSerializer})
    def post(self, request):
        data = validate_input(ChallengeCreateSerializer, request.data, request)
        try:
            challenge = create_personal_challenge(user=request.user, data=data)
        except IntegrityError:
            nickname_conflict(request.user, data["plant"])
            raise
        return Response(representation(request.user, challenge.pk), status=status.HTTP_201_CREATED)


class ChallengeDetailView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["Challenges"], responses=ChallengeReadSerializer)
    def get(self, request, pk):
        return Response(representation(request.user, pk))

    @extend_schema(tags=["Challenges"], request=ChallengeCreateSerializer, responses=ChallengeReadSerializer)
    def patch(self, request, pk):
        try:
            with transaction.atomic():
                locked = get_object_or_404(
                    owned_challenges(request.user).select_for_update(of=("self",)),
                    pk=pk,
                )
                obj = load(request.user, pk)
                merged = merge_patch(obj, request.data)
                data = validate_input(
                    ChallengeCreateSerializer,
                    merged,
                    request,
                    challenge=locked,
                )
                edit_personal_challenge(locked, data)
        except IntegrityError:
            nickname_conflict(request.user, data["plant"], exclude=pk)
            raise
        return Response(representation(request.user, pk))

    @extend_schema(tags=["Challenges"], request=None, responses={204: None})
    def delete(self, request, pk):
        with transaction.atomic():
            challenge = get_object_or_404(
                owned_challenges(request.user).select_for_update(of=("self",)),
                pk=pk,
            )
            challenge.status = "archived"
            challenge.save(update_fields=["status"])
            challenge.participations.filter(user=request.user).update(status="archived")
            Reminder.objects.filter(participation__challenge=challenge).update(enabled=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ChallengeLogView(APIView):
    permission_classes = [IsAuthenticated]

    @staticmethod
    def parse_day(value):
        try:
            return parse_jalali_date(value)
        except (TypeError, ValueError, OverflowError):
            raise serializers.ValidationError({"date": "تاریخ باید شمسی و با قالب YYYY-MM-DD باشد."})

    @extend_schema(tags=["Challenges"], request=LogInputSerializer, responses=ChallengeReadSerializer)
    def put(self, request, pk, day):
        gregorian_day = self.parse_day(day)
        with transaction.atomic():
            challenge = get_object_or_404(
                owned_challenges(request.user).select_for_update(of=("self",)),
                pk=pk,
            )
            data = validate_input(LogInputSerializer, request.data, request)
            set_log(challenge, gregorian_day, data)
        return Response(representation(request.user, pk))

    @extend_schema(tags=["Challenges"], request=None, responses=ChallengeReadSerializer)
    def delete(self, request, pk, day):
        gregorian_day = self.parse_day(day)
        with transaction.atomic():
            challenge = get_object_or_404(
                owned_challenges(request.user).select_for_update(of=("self",)),
                pk=pk,
            )
            set_log(challenge, gregorian_day)
        return Response(representation(request.user, pk))
    
class GardenView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Garden"],
        parameters=[
            OpenApiParameter(
                "filter",
                str,
                enum=["all", "growing", "completed"],
            )
        ],
    )
    def get(self, request):
        from groups.models import HabitGroup
        from groups.services import lock_group, load_group
        from rest_framework.exceptions import NotFound

        selected = request.query_params.get("filter", "all")

        if selected not in ("all", "growing", "completed"):
            raise serializers.ValidationError({
                "filter": "فیلتر باغچه معتبر نیست."
            })

        # Personal challenges
        ensure_user_periods(request.user)

        items = list(read_queryset(request.user))

        for item in items:
            item.stats = metrics(item)

        selected_items = [
            item for item in items
            if item.own_participations[0].plant.show_in_garden
        ]

        # Group challenges
        group_ids = list(
            HabitGroup.objects.filter(
                memberships__user=request.user,
                memberships__status="active",
                challenge__status="active",
                challenge__participations__user=request.user,
                challenge__participations__plant__show_in_garden=True,
            ).values_list("pk", flat=True).distinct()
        )

        for group_id in group_ids:
            with transaction.atomic():
                try:
                    group = load_group(
                        lock_group(group_id),
                        request.user,
                    )
                except NotFound:
                    continue

                if group.challenge.own_participations[0].plant.show_in_garden:
                    selected_items.append(group.challenge)

        # Garden filters
        growing_items = [
            item for item in selected_items
            if item.stats["progress_percentage"] < 100
        ]

        completed_items = [
            item for item in selected_items
            if item.stats["progress_percentage"] >= 100
        ]

        groups = {
            "all": selected_items,
            "growing": growing_items,
            "completed": completed_items,
        }

        return Response({
            "slots_total": 5,
            "slots_used": len(selected_items),
            "counts": {
                key: len(value)
                for key, value in groups.items()
            },
            "results": ChallengeReadSerializer(
                groups[selected],
                many=True,
            ).data,
        })


class GardenToggleView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Garden"],
        request=GardenToggleSerializer,
        responses=ChallengeReadSerializer,
    )
    def patch(self, request, pk):
        from groups.models import HabitGroup
        from groups.services import lock_group, membership, load_group

        data = validate_input(
            GardenToggleSerializer,
            request.data,
            request,
        )

        with transaction.atomic():

            # Check whether this is a group challenge.
            group_id = HabitGroup.objects.filter(
                challenge__pk=pk,
                challenge__status="active",
            ).values_list("pk", flat=True).first()

            if group_id is not None:

                group = lock_group(group_id)

                # Only active members may access the group.
                membership(group, request.user)

                toggle_garden_visibility(
                    group.challenge,
                    show_in_garden=data["show_in_garden"],
                    participant_user=request.user,
                )

                group = load_group(
                    group,
                    request.user,
                )

                return Response(
                    ChallengeReadSerializer(
                        group.challenge
                    ).data
                )

            # Personal challenge
            challenge = get_object_or_404(
                owned_challenges(
                    request.user
                ).select_for_update(of=("self",)),
                pk=pk,
            )

            toggle_garden_visibility(
                challenge,
                show_in_garden=data["show_in_garden"],
            )

        return Response(
            representation(request.user, pk)
        )
