from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0019_remove_evacuationshelter")]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="confirmed_at",
            field=models.DateTimeField(null=True, blank=True, editable=False),
        ),
    ]
