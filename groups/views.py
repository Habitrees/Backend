from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from challenges.serializers import LogInputSerializer
from challenges.services import set_log
from challenges.views import ChallengeLogView
from . import services as svc
from .models import HabitGroup, GroupMember, GroupInvitation, GroupInviteLink, GroupWarning
from .serializers import (
    GroupCreateInput, GroupPatchInput, GroupRead, GroupList, GroupSummary, UserSummary,
    InviteInput, InviteResponseInput, InvitationRead, LinkInput, LinkRead, LinkCreated,
    JoinLinkInput, PersonalSettingsInput, WarningInput, WarningRead,
)

TAG = ['Groups']


def validated(cls, request):
    obj = cls(data=request.data, context={'request': request})
    if not isinstance(request.data, dict):
        raise ValidationError('بدنه باید JSON object باشد.')
    obj.is_valid(raise_exception=True)
    return obj.validated_data


def search_query(request):
    q = request.query_params.get('q', '').strip()
    if len(q) < 2 or len(q) > 150:
        raise ValidationError({'q': 'عبارت جستجو باید بین ۲ تا ۱۵۰ نویسه باشد.'})
    try:
        offset = int(request.query_params.get('offset', 0))
        limit = int(request.query_params.get('limit', 20))
    except (ValueError, TypeError):
        raise ValidationError({'detail': 'limit و offset باید عدد باشند.'})
    if not 0 <= offset <= 10000 or not 1 <= limit <= 50:
        raise ValidationError({'detail': 'limit بین ۱ تا ۵۰ و offset بین ۰ تا ۱۰۰۰۰ باشد.'})
    return q, offset, limit


SEARCH_PARAMS = [OpenApiParameter('q', str, required=True), OpenApiParameter('limit', int), OpenApiParameter('offset', int)]


def search_result(qs, serializer, offset, limit):
    rows = list(qs[offset:offset + limit + 1])
    return Response({'results': serializer(rows[:limit], many=True).data, 'next_offset': offset + limit if len(rows) > limit else None})


class GroupListCreateView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses=GroupList, parameters=[OpenApiParameter('filter', str, enum=['all', 'today', 'completed']), OpenApiParameter('ordering', str, enum=['newest', 'oldest', 'progress', 'streak'])])
    def get(self, request):
        selected = request.query_params.get('filter', 'all')
        ordering = request.query_params.get('ordering', 'newest')
        if selected not in ('all', 'today', 'completed') or ordering not in ('newest', 'oldest', 'progress', 'streak'):
            raise ValidationError({'detail': 'filter یا ordering نامعتبر است.'})
        order = ('created_at', 'pk') if ordering == 'oldest' else ('-created_at', '-pk')
        ids = list(HabitGroup.objects.filter(memberships__user=request.user, memberships__status='active', challenge__status='active').order_by(*order).values_list('pk', flat=True))
        rows = []
        for pk in ids:
            with transaction.atomic():
                try:
                    group = svc.lock_group(pk)
                    rows.append(svc.representation(group, request.user))
                except NotFound:
                    # A concurrent removal/archive should not break the whole list.
                    continue
        buckets = {'all': rows, 'today': [row for row in rows if row['challenge']['due_today'] and (row['challenge']['habit_status'] != 'completed' or row['challenge']['done_today'])], 'completed': [row for row in rows if row['challenge']['habit_status'] == 'completed']}
        results = buckets[selected]
        if ordering in ('progress', 'streak'):
            key = 'progress_percentage' if ordering == 'progress' else 'current_streak'
            results = sorted(results, key=lambda row: row['challenge'][key], reverse=True)
        return Response({'counts': {key: len(value) for key, value in buckets.items()}, 'results': results})

    @extend_schema(tags=TAG, request=GroupCreateInput, responses={201: GroupRead})
    def post(self, request):
        data = validated(GroupCreateInput, request)
        try:
            with transaction.atomic():
                group = svc.create_group(request.user, data)
                result = svc.representation(group, request.user)
        except IntegrityError:
            svc.check_nickname(request.user, data['challenge']['plant'])
            raise
        return Response(result, status=201)


class GroupDetailView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses=GroupRead)
    @transaction.atomic
    def get(self, request, pk):
        return Response(svc.representation(svc.lock_group(pk), request.user))

    @extend_schema(tags=TAG, request=GroupPatchInput, responses=GroupRead)
    def patch(self, request, pk):
        try:
            with transaction.atomic():
                group = svc.lock_group(pk)
                svc.membership(group, request.user, admin=True)
                svc.edit_group(group, request.user, request.data, request)
                return Response(svc.representation(group, request.user))
        except IntegrityError:
            # Same nickname constraint used by personal habits, including concurrent edits.
            if isinstance(request.data, dict) and isinstance(request.data.get('challenge'), dict):
                plant = request.data['challenge'].get('plant', {})
                if isinstance(plant, dict):
                    svc.check_nickname(request.user, plant, group.challenge)
            raise

    @extend_schema(tags=TAG, request=None, responses={204: None})
    @transaction.atomic
    def delete(self, request, pk):
        group = svc.lock_group(pk)
        svc.membership(group, request.user, admin=True)
        challenge = group.challenge
        challenge.status = 'archived'
        challenge.save(update_fields=['status'])
        challenge.participations.update(status='archived')
        from challenges.models import Reminder, UserPlant
        Reminder.objects.filter(participation__challenge=challenge).update(enabled=False)
        UserPlant.objects.filter(participation__challenge=challenge).update(show_in_garden=False, garden_selected_at=None)
        now = timezone.now()
        group.invite_links.filter(revoked_at__isnull=True).update(revoked_at=now)
        group.invitations.filter(status='pending').update(status='revoked', responded_at=now)
        return Response(status=204)


class PublicGroupSearchView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, parameters=SEARCH_PARAMS, responses=inline_serializer(name='PublicGroupSearchResponse', fields={'results': GroupSummary(many=True), 'next_offset': serializers.IntegerField(allow_null=True)}))
    def get(self, request):
        q, offset, limit = search_query(request)
        qs = HabitGroup.objects.filter(visibility='public', challenge__status='active').filter(Q(name__icontains=q) | Q(group_code__iexact=q)).annotate(member_count=Count('memberships', filter=Q(memberships__status='active', memberships__user__is_active=True)), is_member=Exists(GroupMember.objects.filter(group=OuterRef('pk'), user=request.user, status='active'))).select_related('challenge').order_by('name', 'pk')
        return search_result(qs, GroupSummary, offset, limit)


class UserSearchView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, parameters=SEARCH_PARAMS, responses=inline_serializer(name='GroupUserSearchResponse', fields={'results': UserSummary(many=True), 'next_offset': serializers.IntegerField(allow_null=True)}))
    def get(self, request):
        q, offset, limit = search_query(request)
        qs = get_user_model().objects.filter(is_active=True).exclude(pk=request.user.pk).filter(Q(username__icontains=q) | Q(full_name__icontains=q)).order_by('username', 'pk')
        return search_result(qs, UserSummary, offset, limit)


class PublicJoinView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=None, responses=GroupRead)
    @transaction.atomic
    def post(self, request, pk):
        group = svc.lock_group(pk)
        if group.visibility != 'public':
            raise NotFound()
        if group.join_policy != 'open' and not group.memberships.filter(user=request.user, status='active').exists():
            raise PermissionDenied('عضویت در این گروه نیازمند دعوت است.')
        svc.add_member(group, request.user)
        return Response(svc.representation(group, request.user))


class LeaveGroupView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=None, responses={204: None})
    @transaction.atomic
    def post(self, request, pk):
        group = svc.lock_group(pk)
        member = svc.membership(group, request.user)
        svc.remove_member(group, member, removed=False)
        return Response(status=204)


class MemberRemoveView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses={204: None})
    @transaction.atomic
    def delete(self, request, pk, member_id):
        group = svc.lock_group(pk)
        svc.membership(group, request.user, admin=True)
        member = get_object_or_404(group.memberships.select_related('user'), pk=member_id, status='active')
        svc.remove_member(group, member, removed=True)
        return Response(status=204)


class GroupInvitationsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses=InvitationRead(many=True))
    @transaction.atomic
    def get(self, request, pk):
        group = svc.lock_group(pk)
        svc.membership(group, request.user, admin=True)
        now = timezone.now()
        group.invitations.filter(status='pending', expires_at__lte=now).update(status='expired', responded_at=now)
        qs = group.invitations.select_related('group__challenge', 'inviter_member__user', 'invitee_user').order_by('-created_at', '-pk')
        return Response(InvitationRead(qs, many=True).data)

    @extend_schema(tags=TAG, request=InviteInput, responses={201: InvitationRead(many=True)})
    @transaction.atomic
    def post(self, request, pk):
        group = svc.lock_group(pk)
        member = svc.membership(group, request.user, admin=True)
        data = validated(InviteInput, request)
        rows = svc.send_invitations(group, member, data['user_ids'])
        return Response(InvitationRead(rows, many=True).data, status=201)


class InvitationRevokeView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses={204: None})
    @transaction.atomic
    def delete(self, request, pk, invitation_id):
        group = svc.lock_group(pk)
        svc.membership(group, request.user, admin=True)
        invite = get_object_or_404(group.invitations, pk=invitation_id, status='pending')
        now = timezone.now()
        invite.status = 'expired' if invite.expires_at <= now else 'revoked'
        invite.responded_at = now
        invite.save(update_fields=['status', 'responded_at'])
        return Response(status=204)


class ReceivedInvitationsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses=InvitationRead(many=True), parameters=[OpenApiParameter('status', str, enum=['pending', 'all'])])
    def get(self, request):
        selected = request.query_params.get('status', 'pending')
        if selected not in ('all', 'pending'):
            raise ValidationError({'status': 'مقدار نامعتبر است.'})
        now = timezone.now()
        qs = GroupInvitation.objects.filter(invitee_user=request.user, group__challenge__status='active')
        # Conditional update is safe against acceptance/revocation that already changed status.
        qs.filter(status='pending', expires_at__lte=now).update(status='expired', responded_at=now)
        if selected == 'pending':
            qs = qs.filter(status='pending', expires_at__gt=now)
        return Response(InvitationRead(qs.select_related('group__challenge', 'inviter_member__user', 'invitee_user').order_by('-created_at', '-pk'), many=True).data)


class InvitationRespondView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=InviteResponseInput, responses=inline_serializer(name='GroupInvitationDecision', fields={'invitation': InvitationRead(), 'group': GroupRead(allow_null=True)}))
    @transaction.atomic
    def post(self, request, invitation_id):
        action = validated(InviteResponseInput, request)['action']
        candidate = get_object_or_404(GroupInvitation.objects.only('group_id'), pk=invitation_id, invitee_user=request.user)
        group = svc.lock_group(candidate.group_id)
        invite = get_object_or_404(group.invitations.select_for_update(), pk=invitation_id, invitee_user=request.user)
        if invite.status != 'pending' or invite.expires_at <= timezone.now():
            raise ValidationError({'invitation': 'دعوت معتبر نیست یا قبلاً پاسخ داده شده است.'})
        if action == 'accept':
            svc.add_member(group, request.user, invited=True)
            result = svc.representation(group, request.user)
            invite.status = 'accepted'
        else:
            result = None
            invite.status = 'rejected'
        invite.responded_at = timezone.now()
        invite.save(update_fields=['status', 'responded_at'])
        return Response({'invitation': InvitationRead(invite).data, 'group': result})


class InviteLinkView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses=LinkCreated)
    @transaction.atomic
    def get(self, request, pk):
        group = svc.lock_group(pk)
        svc.membership(group, request.user, admin=True)
        link = get_object_or_404(group.invite_links, revoked_at__isnull=True, expires_at__gt=timezone.now())
        return Response(LinkCreated(svc.expose_link(link)).data, headers={"Cache-Control": "no-store"})

    @extend_schema(tags=TAG, request=LinkInput, responses={201: LinkCreated})
    @transaction.atomic
    def post(self, request, pk):
        group = svc.lock_group(pk)
        member = svc.membership(group, request.user, admin=True)
        days = validated(LinkInput, request)['expires_in_days']
        return Response(LinkCreated(svc.issue_link(group, member, days)).data, status=201, headers={"Cache-Control": "no-store"})

    @extend_schema(tags=TAG, responses={204: None})
    @transaction.atomic
    def delete(self, request, pk):
        group = svc.lock_group(pk)
        svc.membership(group, request.user, admin=True)
        group.invite_links.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
        return Response(status=204)


class JoinLinkView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=JoinLinkInput, responses=GroupRead)
    @transaction.atomic
    def post(self, request):
        digest = svc.hash_token(validated(JoinLinkInput, request)['token'])
        candidate = get_object_or_404(GroupInviteLink.objects.only('group_id'), token_hash=digest, revoked_at__isnull=True, expires_at__gt=timezone.now())
        group = svc.lock_group(candidate.group_id)
        if group.visibility != 'private':
            raise NotFound()
        link = get_object_or_404(group.invite_links, token_hash=digest, revoked_at__isnull=True, expires_at__gt=timezone.now())
        svc.expose_link(link)  # Secret rotation invalidates old links.
        svc.add_member(group, request.user)
        return Response(svc.representation(group, request.user))


class GroupLogView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=LogInputSerializer, responses=GroupRead)
    @transaction.atomic
    def put(self, request, pk, day):
        group = svc.lock_group(pk)
        svc.membership(group, request.user)
        date = ChallengeLogView.parse_day(day)
        data = validated(LogInputSerializer, request)
        unknown = set(request.data) - set(LogInputSerializer().fields)
        if unknown:
            raise ValidationError({'detail': 'فیلد ناشناخته در درخواست وجود دارد.'})
        set_log(group.challenge, date, data, participant_user=request.user)
        return Response(svc.representation(group, request.user))

    @extend_schema(tags=TAG, request=None, responses=GroupRead)
    @transaction.atomic
    def delete(self, request, pk, day):
        group = svc.lock_group(pk)
        svc.membership(group, request.user)
        set_log(group.challenge, ChallengeLogView.parse_day(day), participant_user=request.user)
        return Response(svc.representation(group, request.user))


class PersonalSettingsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=PersonalSettingsInput, responses=GroupRead)
    def patch(self, request, pk):
        try:
            with transaction.atomic():
                group = svc.lock_group(pk)
                svc.membership(group, request.user)
                svc.update_personal_settings(group, request.user, request.data)
                return Response(svc.representation(group, request.user))
        except IntegrityError:
            plant = request.data.get('plant', {}) if isinstance(request.data, dict) else {}
            if isinstance(plant, dict):
                svc.check_nickname(request.user, plant, group.challenge)
            raise


class MemberWarningView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=WarningInput, responses={201: WarningRead})
    @transaction.atomic
    def post(self, request, pk, member_id):
        group = svc.lock_group(pk)
        sender = svc.membership(group, request.user, admin=True)
        recipient = get_object_or_404(group.memberships, pk=member_id, status='active', user__is_active=True)
        if sender.pk == recipient.pk:
            raise ValidationError({'member': 'ارسال هشدار به خود مجاز نیست.'})
        data = validated(WarningInput, request)
        row = GroupWarning.objects.create(group=group, sender=sender, recipient=recipient, **data)
        return Response(WarningRead(row).data, status=201)


class ReceivedWarningsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, responses=WarningRead(many=True))
    def get(self, request):
        rows = GroupWarning.objects.filter(recipient__user=request.user, recipient__status='active', group__challenge__status='active').select_related('group', 'sender__user', 'recipient__user').order_by('-created_at', '-pk')
        return Response(WarningRead(rows, many=True).data)


class WarningReadView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=None, responses=WarningRead)
    @transaction.atomic
    def post(self, request, warning_id):
        candidate = get_object_or_404(GroupWarning.objects.only('group_id'), pk=warning_id, recipient__user=request.user)
        group = svc.lock_group(candidate.group_id)
        member = svc.membership(group, request.user)
        row = get_object_or_404(group.warnings, pk=warning_id, recipient=member)
        if row.read_at is None:
            row.read_at = timezone.now()
            row.save(update_fields=['read_at'])
        return Response(WarningRead(row).data)
