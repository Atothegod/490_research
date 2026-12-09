from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0016_conversation_voice_draft")]
    operations = [
        migrations.AlterField("incident", "latitude", models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)),
        migrations.AlterField("incident", "longitude", models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)),
    ]
