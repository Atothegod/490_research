from django.urls import path

from . import api

urlpatterns = [
    path("chat/", api.chat_page, name="chat"),
    path("api/chat/", api.chat_api, name="chat_api"),
    path("api/chat/voice-token/", api.voice_token, name="voice_token"),
    path("api/chat/voice-transcript/", api.voice_transcript, name="voice_transcript"),
    path("api/chat/recommendation-tool/", api.recommendation_tool, name="recommendation_tool"),
    path("webhooks/line/", api.line_webhook, name="line_webhook"),
]
