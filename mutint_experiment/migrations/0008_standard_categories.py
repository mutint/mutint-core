"""The standard study categories, added once: a site that deletes one does not get it back."""

from django.db import migrations

STANDARD = [
    ("bioproduction", "Bioproduction", "Improves a strain that makes a useful product"),
    ("chemical-tolerance", "Chemical tolerance",
     "Growth despite a toxic chemical, solvent, product or metal"),
    ("environmental-stress", "Environmental stress",
     "Growth under heat, acidity, salt, oxidation or similar"),
    ("antimicrobial-resistance", "Antimicrobial resistance",
     "Survival of antibiotics or antimicrobial peptides"),
    ("substrate-use", "Substrate use", "Growth on a new or poorly used nutrient"),
    ("growth-optimization", "Growth optimization", "Faster growth in one constant condition"),
    ("gene-loss-compensation", "Gene loss compensation",
     "Recovery after a gene is deleted or disrupted"),
    ("engineered-genome", "Engineered genome",
     "Recovery of a reduced, recoded or heavily edited genome"),
    ("long-term-evolution", "Long-term evolution",
     "Thousands of generations, to study evolution itself"),
    ("mutation-accumulation", "Mutation accumulation",
     "Repeated bottlenecks, so mutations build up with little selection"),
    ("mutation-rate-evolution", "Mutation rate evolution",
     "Mutator strains, or how mutation rates change"),
    ("changing-environments", "Changing environments",
     "Conditions that alternate or change on purpose"),
    ("spatial-structure", "Spatial structure",
     "Growth across space: plates, gradients, biofilms"),
    ("phage-bacteria-coevolution", "Phage\u2013bacteria coevolution",
     "Bacteria and phage evolving together"),
    ("species-interactions", "Species interactions",
     "Evolution alongside another species or a host"),
    ("gene-transfer-and-recombination", "Gene transfer and recombination",
     "Effects of plasmids, mating or recombination"),
]


def add(apps, schema_editor):
    StudyCategory = apps.get_model("mutint_experiment", "StudyCategory")
    StudyCategory.objects.bulk_create(
        [StudyCategory(key=key, name=name, definition=definition)
         for key, name, definition in STANDARD])


class Migration(migrations.Migration):

    dependencies = [("mutint_experiment", "0007_study_categories")]

    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
