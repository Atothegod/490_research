from django.urls import path

from . import api

urlpatterns = [
    path("chat/", api.chat_page, name="chat"),
    path("api/chat/", api.chat_api, name="chat_api"),
    path("webhooks/line/", api.line_webhook, name="line_webhook"),
]
