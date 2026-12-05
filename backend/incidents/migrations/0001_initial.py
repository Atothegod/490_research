from django.db import migrations, models
import django.db.models.deletion
import uuid

class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(name="Conversation", fields=[
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("updated_at", models.DateTimeField(auto_now=True)),
        ]),
        migrations.CreateModel(name="Message", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("role", models.CharField(choices=[("user", "User"), ("assistant", "Assistant")], max_length=16)),
            ("content", models.TextField()), ("created_at", models.DateTimeField(auto_now_add=True)),
            ("conversation", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="messages", to="incidents.conversation")),
        ], options={"ordering": ["created_at"]}),
        migrations.CreateModel(name="Incident", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("latitude", models.DecimalField(decimal_places=7, max_digits=10)),
            ("longitude", models.DecimalField(decimal_places=7, max_digits=10)),
            ("location", models.TextField(blank=True)), ("problems", models.JSONField(default=list)),
            ("needs", models.JSONField(default=list)), ("vulnerable_people", models.JSONField(default=list)),
            ("priority", models.CharField(choices=[("CRITICAL", "CRITICAL"), ("HIGH", "HIGH"), ("MEDIUM", "MEDIUM"), ("LOW", "LOW")], default="LOW", max_length=10)),
            ("is_same_as_login_location", models.BooleanField(default=True)),
            ("updated_at", models.DateTimeField(auto_now=True)),
            ("conversation", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="incident", to="incidents.conversation")),
        ]),
    ]
