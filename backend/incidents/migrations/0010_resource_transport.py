from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("incidents", "0009_songkhla_resource_inventory")]

    operations = [
        migrations.AddField(
            model_name="resource", name="transport_mode",
            field=models.CharField(
                max_length=5, choices=[("ROAD", "ทางถนน"), ("WATER", "ทางน้ำ"), ("AIR", "ทางอากาศ")],
                null=True, blank=True,
                help_text="เลือกสำหรับยานพาหนะ เว้นว่างสำหรับอุปกรณ์หรือเมื่อยังไม่ทราบ",
            ),
        ),
        migrations.AddField(
            model_name="resource", name="payload_kg_per_unit",
            field=models.DecimalField(
                max_digits=9, decimal_places=3, null=True, blank=True,
                validators=[MinValueValidator(Decimal("0.001"))],
                help_text="น้ำหนักสิ่งของที่รับเพิ่มได้ต่อคันหรือต่อลำ (กก.) รถในแถวเดียวกันต้องมีความจุเท่ากัน",
            ),
        ),
        migrations.AddField(
            model_name="resource", name="weight_kg_per_unit",
            field=models.DecimalField(
                max_digits=9, decimal_places=3, null=True, blank=True,
                validators=[MinValueValidator(Decimal("0.001"))],
                help_text="น้ำหนักพร้อมขนต่อหน่วยตามช่องหน่วยนับ (กก.) เช่น ต่อเครื่องหรือต่อชุด",
            ),
        ),
        migrations.AddConstraint(
            model_name="resource",
            constraint=models.CheckConstraint(
                condition=models.Q(transport_mode__isnull=True) | models.Q(transport_mode__in=["ROAD", "WATER", "AIR"]),
                name="resource_valid_transport_mode",
            ),
        ),
        migrations.AddConstraint(
            model_name="resource",
            constraint=models.CheckConstraint(
                condition=models.Q(payload_kg_per_unit__isnull=True)
                | models.Q(payload_kg_per_unit__gt=0, transport_mode__isnull=False),
                name="resource_payload_requires_mode",
            ),
        ),
        migrations.AddConstraint(
            model_name="resource",
            constraint=models.CheckConstraint(
                condition=models.Q(weight_kg_per_unit__isnull=True) | models.Q(weight_kg_per_unit__gt=0),
                name="resource_positive_unit_weight",
            ),
        ),
    ]
