from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):

    dependencies = [
        (
            "challenges",
            "0002_remove_userplant_unique_owner_plant_nickname_and_more",
        ),
        (
            "groups",
            "0001_initial",
        ),
    ]

    operations = [
        migrations.AddField(
            model_name="challenge",
            name="group",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="challenge",
                to="groups.habitgroup",
            ),
        ),

        migrations.AlterField(
            model_name="challenge",
            name="visibility",
            field=models.CharField(
                choices=[
                    ("personal", "Personal"),
                    ("group", "Group"),
                ],
                default="personal",
                max_length=16,
            ),
        ),

        migrations.AddConstraint(
            model_name="challenge",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        visibility="personal",
                        group__isnull=True,
                    )
                    |
                    models.Q(
                        visibility="group",
                        group__isnull=False,
                    )
                ),
                name="challenge_visibility_matches_group",
            ),
        ),
    ]