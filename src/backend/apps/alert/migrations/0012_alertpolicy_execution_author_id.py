from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("alerts", "0011_cache_space_warning_rule"),
    ]

    operations = [
        migrations.AddField(
            model_name="alertpolicy",
            name="execution_author_id",
            field=models.BigIntegerField(blank=True, null=True),
        ),
    ]
