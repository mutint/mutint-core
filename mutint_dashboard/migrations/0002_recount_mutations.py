"""Discard the stored mutation counts, so the next view of the Overview counts them again.

What is in the rows changed -- the bar's categories and each experiment's share are new -- and
a row that still reads as fresh would draw an empty bar until the next import.
"""

from django.db import migrations


def recount(apps, schema_editor):
    apps.get_model("mutint_dashboard", "InstallationCounts").objects.filter(
        name__in=("mutation_calls", "unique_mutations")).delete()
    # No row is what `is_stale` reads as "never built".
    apps.get_model("mutint_common", "DerivedDataState").objects.filter(
        name="mutation_counts").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("mutint_dashboard", "0001_initial"),
        ("mutint_common", "0003_storageusage"),
    ]

    operations = [migrations.RunPython(recount, migrations.RunPython.noop)]
