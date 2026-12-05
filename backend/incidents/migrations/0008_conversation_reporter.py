from django.db import migrations, models


def backfill_line_conversations(apps, schema_editor):
    Conversation = apps.get_model("incidents", "Conversation")
    LineSession = apps.get_model("incidents", "LineSession")
    database = schema_editor.connection.alias
    sessions = LineSession.objects.using(database).values_list("conversation_id", "external_id")
    conversations = Conversation.objects.using(database)
    for conversation_id, external_id in sessions.iterator():
        line_user_id = external_id.removeprefix("user:") if external_id.startswith("user:") else ""
        conversations.filter(pk=conversation_id).update(channel="LINE", line_user_id=line_user_id)


class Migration(migrations.Migration):
    dependencies = [("incidents", "0007_incident_baseline_demand")]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="channel",
            field=models.CharField(
                choices=[("WEB", "Web"), ("LINE", "LINE"), ("UNKNOWN", "Unknown")],
                default="UNKNOWN",
                max_length=7,
            ),
        ),
        migrations.AddField(
            model_name="conversation",
            name="line_user_id",
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.RunPython(backfill_line_conversations, migrations.RunPython.noop),
    ]
