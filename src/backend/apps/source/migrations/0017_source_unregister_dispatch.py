import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('source', '0016_owner_local_tag_names'),
        ('task', '0017_task_initiator_context'),
    ]

    operations = [
        migrations.CreateModel(
            name='SourceUnregisterDispatch',
            fields=[
                ('task', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name='source_unregister_dispatch', serialize=False, to='task.task')),
                ('next_attempt_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
            ],
        ),
    ]
