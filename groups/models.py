import uuid

from django.conf import settings
from django.db import models


def group_code():
    return uuid.uuid4().hex


class HabitGroup(models.Model):
    class Visibility(models.TextChoices):
        PUBLIC = 'public', 'Public'
        PRIVATE = 'private', 'Private'

    group_code = models.CharField(max_length=32, unique=True, default=group_code, editable=False)
    name = models.CharField(max_length=150)
    goal = models.TextField()
    description = models.TextField(blank=True, default='')
    visibility = models.CharField(max_length=7, choices=Visibility.choices, default=Visibility.PRIVATE)
    # Public groups can be open or invitation-only; private groups are always invite/link-only.
    join_policy = models.CharField(max_length=16, choices=[('open', 'Open'), ('invite_only', 'Invite only')], default='invite_only')
    warning_after_days = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'habit_groups'
        constraints = [models.CheckConstraint(condition=models.Q(visibility='public') | models.Q(join_policy='invite_only'), name='private_group_invite_only')]


class GroupMember(models.Model):
    group = models.ForeignKey(HabitGroup, on_delete=models.CASCADE, related_name='memberships')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='group_memberships')
    role = models.CharField(max_length=10, choices=[('admin', 'Admin'), ('member', 'Member')], default='member')
    status = models.CharField(max_length=10, choices=[('active', 'Active'), ('left', 'Left'), ('removed', 'Removed')], default='active')
    joined_at = models.DateTimeField(auto_now_add=True)
    left_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'group_members'
        constraints = [
            models.UniqueConstraint(fields=['group', 'user'], name='unique_group_member'),
            models.UniqueConstraint(fields=['group'], condition=models.Q(role='admin'), name='one_group_admin'),
        ]
        indexes = [models.Index(fields=['user', 'status'], name='group_member_user_status_idx')]


class GroupInvitation(models.Model):
    group = models.ForeignKey(HabitGroup, on_delete=models.CASCADE, related_name='invitations')
    inviter_member = models.ForeignKey(GroupMember, on_delete=models.CASCADE, related_name='sent_invitations')
    invitee_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='group_invitations')
    status = models.CharField(max_length=10, choices=[(x, x.title()) for x in ('pending', 'accepted', 'rejected', 'revoked', 'expired')], default='pending')
    expires_at = models.DateTimeField()
    responded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'group_invitations'
        constraints = [models.UniqueConstraint(fields=['group', 'invitee_user'], condition=models.Q(status='pending'), name='one_pending_group_invite')]
        indexes = [models.Index(fields=['invitee_user', 'status'], name='group_invitee_status_idx')]


class GroupInviteLink(models.Model):
    group = models.ForeignKey(HabitGroup, on_delete=models.CASCADE, related_name='invite_links')
    created_by_member = models.ForeignKey(GroupMember, on_delete=models.CASCADE, related_name='created_links')
    token_nonce = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'group_invite_links'
        constraints = [models.UniqueConstraint(fields=['group'], condition=models.Q(revoked_at__isnull=True), name='one_unrevoked_group_link')]


class GroupWarning(models.Model):
    group = models.ForeignKey(HabitGroup, on_delete=models.CASCADE, related_name='warnings')
    sender = models.ForeignKey(GroupMember, on_delete=models.CASCADE, related_name='sent_warnings')
    recipient = models.ForeignKey(GroupMember, on_delete=models.CASCADE, related_name='received_warnings')
    message = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'group_warnings'
        indexes = [models.Index(fields=['recipient', 'created_at'], name='group_warning_recipient_idx')]


class GroupMessage(models.Model):
    group = models.ForeignKey(
        HabitGroup,
        on_delete=models.CASCADE,
        related_name="messages",
    )

    sender = models.ForeignKey(
        GroupMember,
        on_delete=models.CASCADE,
        related_name="sent_messages",
    )

    content = models.TextField(max_length=2000)

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        db_table = "group_messages"

        ordering = ["-created_at", "-id"]

        indexes = [
            models.Index(
                fields=["group", "created_at"],
                name="group_message_time_idx",
            ),
        ]

    def __str__(self):
        return f"Message {self.pk} in group {self.group_id}"