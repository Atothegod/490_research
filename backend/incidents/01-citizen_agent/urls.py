from django.urls import path

from . import api, inbox, line_call

urlpatterns = [
    path("call/natee/", line_call.entry, name="line_call_entry"),
    path("dashboard/inbox/", inbox.inbox_page, name="staff_inbox"),
    path("dashboard/inbox/threads/", inbox.inbox_threads, name="staff_inbox_threads"),
    path("dashboard/inbox/threads/<uuid:conversation_id>/", inbox.inbox_thread, name="staff_inbox_thread"),
    path("dashboard/inbox/threads/<uuid:conversation_id>/action/", inbox.inbox_action, name="staff_inbox_action"),
    path("api/chat/<uuid:conversation_id>/staff-updates/", inbox.citizen_inbox_updates, name="citizen_inbox_updates"),
    path("chat/", api.chat_page, name="chat"),
    path("api/chat/", api.chat_api, name="chat_api"),
    path("api/chat/voice-token/", api.voice_token, name="voice_token"),
    path("api/chat/voice-transcript/", api.voice_transcript, name="voice_transcript"),
    path("api/chat/recommendation-tool/", api.recommendation_tool, name="recommendation_tool"),
    path("webhooks/line/", api.line_webhook, name="line_webhook"),
]
