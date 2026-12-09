from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0015_merge_incident_branches")]
    operations = [
        migrations.AddField("conversation", "voice_draft", models.JSONField(blank=True, default=dict)),
    ]
