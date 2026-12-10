from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0023_staff_inbox")]

    operations = [
        migrations.AddField(
            model_name="message",
            name="voice_message_id",
            field=models.UUIDField(blank=True, editable=False, null=True, unique=True),
        ),
    ]
