import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import groups.models


class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name='HabitGroup', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('group_code', models.CharField(default=groups.models.group_code, editable=False, max_length=32, unique=True)),
            ('name', models.CharField(max_length=150)), ('goal', models.TextField()),
            ('description', models.TextField(blank=True, default='')),
            ('visibility', models.CharField(choices=[('public','Public'),('private','Private')], default='private', max_length=7)),
            ('join_policy', models.CharField(choices=[('open','Open'),('invite_only','Invite only')], default='invite_only', max_length=16)),
            ('warning_after_days', models.PositiveIntegerField(blank=True, null=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)), ('updated_at', models.DateTimeField(auto_now=True)),
        ], options={'db_table':'habit_groups', 'constraints':[models.CheckConstraint(condition=models.Q(visibility='public') | models.Q(join_policy='invite_only'), name='private_group_invite_only')]}),
        migrations.CreateModel(name='GroupMember', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('role', models.CharField(choices=[('admin','Admin'),('member','Member')], default='member', max_length=10)),
            ('status', models.CharField(choices=[('active','Active'),('left','Left'),('removed','Removed')], default='active', max_length=10)),
            ('joined_at', models.DateTimeField(auto_now_add=True)), ('left_at', models.DateTimeField(blank=True, null=True)),
            ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='memberships', to='groups.habitgroup')),
            ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='group_memberships', to=settings.AUTH_USER_MODEL)),
        ], options={'db_table':'group_members','constraints':[models.UniqueConstraint(fields=('group','user'),name='unique_group_member'),models.UniqueConstraint(fields=('group',),condition=models.Q(role='admin'),name='one_group_admin')], 'indexes':[models.Index(fields=['user','status'],name='group_member_user_status_idx')]}),
        migrations.CreateModel(name='GroupInvitation', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('status', models.CharField(choices=[(x,x.title()) for x in ('pending','accepted','rejected','revoked','expired')], default='pending', max_length=10)),
            ('expires_at', models.DateTimeField()), ('responded_at', models.DateTimeField(blank=True,null=True)), ('created_at', models.DateTimeField(auto_now_add=True)),
            ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='invitations', to='groups.habitgroup')),
            ('inviter_member', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='sent_invitations', to='groups.groupmember')),
            ('invitee_user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='group_invitations', to=settings.AUTH_USER_MODEL)),
        ], options={'db_table':'group_invitations','constraints':[models.UniqueConstraint(fields=('group','invitee_user'),condition=models.Q(status='pending'),name='one_pending_group_invite')], 'indexes':[models.Index(fields=['invitee_user','status'],name='group_invitee_status_idx')]}),
        migrations.CreateModel(name='GroupInviteLink', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('token_nonce', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
            ('token_hash', models.CharField(editable=False,max_length=64,unique=True)),
            ('expires_at', models.DateTimeField()), ('revoked_at', models.DateTimeField(blank=True,null=True)), ('created_at', models.DateTimeField(auto_now_add=True)),
            ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='invite_links', to='groups.habitgroup')),
            ('created_by_member', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='created_links', to='groups.groupmember')),
        ], options={'db_table':'group_invite_links','constraints':[models.UniqueConstraint(fields=('group',),condition=models.Q(revoked_at__isnull=True),name='one_unrevoked_group_link')]}),
        migrations.CreateModel(name='GroupWarning', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('message', models.CharField(max_length=500)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('read_at', models.DateTimeField(blank=True, null=True)),
            ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='warnings', to='groups.habitgroup')),
            ('sender', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='sent_warnings', to='groups.groupmember')),
            ('recipient', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='received_warnings', to='groups.groupmember')),
        ], options={'db_table':'group_warnings','indexes':[models.Index(fields=['recipient','created_at'],name='group_warning_recipient_idx')]}),
    ]
