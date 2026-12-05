from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0008_conversation_reporter")]

    operations = [
        migrations.AddField("resource", "category", models.CharField(blank=True, default="", max_length=40), preserve_default=False),
        migrations.AddField("resource", "specification", models.TextField(blank=True, default=""), preserve_default=False),
        migrations.AddField("resource", "unit", models.CharField(blank=True, default="", max_length=40), preserve_default=False),
        migrations.AddField("resource", "owner_agency", models.TextField(blank=True, default=""), preserve_default=False),
        migrations.AddField("resource", "area_location", models.TextField(blank=True, default=""), preserve_default=False),
        migrations.AddField("resource", "coordinator_contact", models.TextField(blank=True, default=""), preserve_default=False),
        migrations.AddField("resource", "mock_coordinates", models.BooleanField(default=False)),
        migrations.AlterField("resource", "latitude", models.DecimalField(blank=True, decimal_places=7, max_digits=10, null=True)),
        migrations.AlterField("resource", "longitude", models.DecimalField(blank=True, decimal_places=7, max_digits=10, null=True)),
    ]
