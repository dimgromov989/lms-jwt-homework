from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [("lms", "0004_course_price_payment")]

    operations = [
        migrations.AddField(
            model_name="course",
            name="updated_at",
            field=models.DateTimeField(auto_now=True, default=timezone.now),
            preserve_default=False,
        ),
    ]
