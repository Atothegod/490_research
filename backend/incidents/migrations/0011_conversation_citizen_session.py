from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0010_resource_transport")]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="citizen_session_id",
            field=models.UUIDField(blank=True, editable=False, null=True),
        ),
    ]
