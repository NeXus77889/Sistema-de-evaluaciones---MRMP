from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("evaluaciones", "0016_exam_demo_mode"),
    ]

    operations = [
        migrations.RemoveField(model_name="exam", name="demo_mode"),
    ]
