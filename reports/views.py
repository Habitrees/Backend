from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.exceptions import ValidationError

from .serializers import (
    GrowthReportQuerySerializer,
    GrowthReportResponseSerializer,
)
from .services import build_growth_report


class GrowthReportView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Reports"],
        summary="Get the user's growth report",
        parameters=[
            OpenApiParameter(
                "period",
                str,
                required=False,
                enum=["daily", "weekly", "monthly"],
            ),
            OpenApiParameter(
                "date",
                str,
                required=False,
                description="Jalali date: YYYY-MM-DD",
            ),
            OpenApiParameter("habit_id", int, required=False),
            OpenApiParameter(
                "habit_kind",
                str,
                required=False,
                enum=["all", "positive", "negative"],
            ),
            OpenApiParameter(
                "goal_type",
                str,
                required=False,
                enum=["all", "time", "count", "binary"],
            ),
            OpenApiParameter(
                "visibility",
                str,
                required=False,
                enum=["all", "personal", "group"],
            ),
        ],
        responses={200: GrowthReportResponseSerializer},
    )
    def get(self, request):
        serializer = GrowthReportQuerySerializer(
            data=request.query_params
        )

        allowed = set(serializer.fields)

        unknown = set(request.query_params.keys()) - allowed

        if unknown:
            raise ValidationError({
                "query": (
                    f"پارامتر نامعتبر: "
                    f"{', '.join(sorted(unknown))}"
                )
            })

        serializer.is_valid(raise_exception=True)

        data = build_growth_report(
            request.user,
            serializer.validated_data,
        )

        return Response(data)


from django.shortcuts import render

# Create your views here.
