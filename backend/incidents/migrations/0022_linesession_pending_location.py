from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("incidents", "0021_staged_stock_transfer")]

    operations = [
        migrations.AddField(
            model_name="linesession",
            name="pending_location",
            field=models.CharField(blank=True, max_length=12),
        ),
    ]
