"""A study category's field, and the standard categories' fields where none was set."""

from django.db import migrations, models

FIELDS = {
    "biotechnology": ["bioproduction", "chemical-tolerance", "engineered-genome",
                      "environmental-stress", "growth-optimization", "substrate-use"],
    "medicine": ["antimicrobial-resistance", "phage-bacteria-coevolution"],
    "fundamental": ["changing-environments", "gene-loss-compensation",
                    "gene-transfer-and-recombination", "long-term-evolution",
                    "mutation-accumulation", "mutation-rate-evolution", "spatial-structure",
                    "species-interactions"],
}


def fill(apps, schema_editor):
    StudyCategory = apps.get_model("mutint_experiment", "StudyCategory")
    for field, keys in FIELDS.items():
        StudyCategory.objects.filter(key__in=keys, field="").update(field=field)


class Migration(migrations.Migration):

    dependencies = [("mutint_experiment", "0009_versions")]

    operations = [
        migrations.AddField(
            model_name="studycategory",
            name="field",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
