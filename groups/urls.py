from django.urls import path
from . import views
from .chat_views import (
    GroupMessageListView,
    GroupChatTicketView,
)

app_name = 'groups'
urlpatterns = [
    path('', views.GroupListCreateView.as_view(), name='list-create'),
    path('search/', views.PublicGroupSearchView.as_view(), name='search'),
    path('users/search/', views.UserSearchView.as_view(), name='user-search'),
    path('invitations/', views.ReceivedInvitationsView.as_view(), name='received-invitations'),
    path('invitations/<int:invitation_id>/respond/', views.InvitationRespondView.as_view(), name='invitation-respond'),
    path('warnings/', views.ReceivedWarningsView.as_view(), name='received-warnings'),
    path('warnings/<int:warning_id>/read/', views.WarningReadView.as_view(), name='warning-read'),
    path('join-link/', views.JoinLinkView.as_view(), name='join-link'),
    path('<int:pk>/', views.GroupDetailView.as_view(), name='detail'),
    path('<int:pk>/join/', views.PublicJoinView.as_view(), name='join'),
    path('<int:pk>/leave/', views.LeaveGroupView.as_view(), name='leave'),
    path('<int:pk>/members/<int:member_id>/', views.MemberRemoveView.as_view(), name='member-remove'),
    path('<int:pk>/members/<int:member_id>/warn/', views.MemberWarningView.as_view(), name='member-warn'),
    path('<int:pk>/invitations/', views.GroupInvitationsView.as_view(), name='invitations'),
    path('<int:pk>/invitations/<int:invitation_id>/', views.InvitationRevokeView.as_view(), name='invitation-revoke'),
    path('<int:pk>/invite-link/', views.InviteLinkView.as_view(), name='invite-link'),
    path('<int:pk>/logs/<str:day>/', views.GroupLogView.as_view(), name='log'),
    path('<int:pk>/my-settings/', views.PersonalSettingsView.as_view(), name='my-settings'),
    path(
        "<int:pk>/messages/",
        GroupMessageListView.as_view(),
        name="group-messages",
    ),

    path(
        "<int:pk>/chat-ticket/",
        GroupChatTicketView.as_view(),
        name="group-chat-ticket",
    ),
]
