from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("incidents", "0022_linesession_pending_location"),
    ]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="handled_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=models.SET_NULL,
                                    related_name="handled_conversations", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="message",
            name="author",
            field=models.ForeignKey(blank=True, null=True, on_delete=models.SET_NULL,
                                    related_name="inbox_messages", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AlterField(
            model_name="message", name="role",
            field=models.CharField(choices=[("user", "User"), ("assistant", "Assistant"), ("staff", "Staff")],
                                   max_length=16),
        ),
    ]
