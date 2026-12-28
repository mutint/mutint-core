"""``./mutint sequencing``: the public sequencing run each sample came from, in bulk."""

import csv
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from mutint_experiment import accessions
from mutint_sample import sequencing_runs
from mutint_sample.models import Sample, SampleRun, SequencingRun

COLUMNS = ["sample_id", "sample_accession", "experiment_id", "experiment_name", "sample",
           "sample_reads", "run", "basis", "note", "run_experiment", "submission", "biosample",
           "biosample_alias", "study", "study_alias", "submitted_name", "run_reads", "layout"]

#: The spreadsheet's name for each fact kept about a run, and other names accepted for a column.
FACT_COLUMNS = {"experiment": "run_experiment", "reads": "run_reads"}
ALSO_CALLED = {"sample_id": ("sample_pk",), "run": ("run_accession",),
               "biosample": ("run_biosample",), "study": ("study_accession",),
               "run_reads": ("run_read_count",)}


def _cell(row, column):
    for name in (column,) + ALSO_CALLED.get(column, ()):
        if (row.get(name) or "").strip():
            return row[name].strip()
    return ""


class Command(BaseCommand):
    help = ("Record which public sequencing run (SRR, ERR, DRR) each sample came from: from "
            "its read files, from a CSV, and what the archive says of each run.")

    def add_arguments(self, parser):
        what = parser.add_mutually_exclusive_group(required=True)
        what.add_argument("--from-reads", action="store_true",
                          help="Pair every sample with the runs its read files name or it was "
                               "downloaded from. Pairings people entered are left alone.")
        what.add_argument("--export", action="store_true",
                          help="Print a CSV of every sample and its runs, samples with none included.")
        what.add_argument("--apply", metavar="CSV",
                          help="Record the pairings in a CSV. Each row names its sample by "
                               "sample_id or sample_accession and its run; rows with no run are "
                               "skipped. A run's facts fill blanks only.")
        what.add_argument("--look-up", action="store_true",
                          help="Ask the European Nucleotide Archive about each run not asked "
                               "about before, and fill in what is blank. Sends run and study "
                               "numbers only.")
        parser.add_argument("--dry-run", action="store_true",
                            help="Say what would change and change nothing.")
        parser.add_argument("--limit", type=int, default=0,
                            help="With --look-up, ask about at most this many runs.")
        parser.add_argument("--again", action="store_true",
                            help="With --look-up, ask about every run, not only new ones.")

    def handle(self, *args, **options):
        if options["export"]:
            self._export()
        elif options["from_reads"]:
            self._from_reads(options["dry_run"])
        elif options["apply"]:
            self._apply(options["apply"], options["dry_run"])
        else:
            self._look_up(options["dry_run"], options["limit"], options["again"])

    # --- export ---------------------------------------------------------------------------

    def _export(self):
        writer = csv.writer(self.stdout, lineterminator="\n")
        writer.writerow(COLUMNS)
        samples = (Sample.objects.select_related("population__experiment")
                   .prefetch_related("sample_runs__run")
                   .order_by("population__experiment__name", "population__experiment_id",
                             "population__name", "time_point", "name", "pk"))
        for sample in samples.iterator(chunk_size=500):
            experiment = sample.population.experiment
            start = [sample.pk, accessions.shown(sample) or "", experiment.pk, experiment.name,
                     sample.label, sample.breseq.get("reads") or ""]
            pairings = sequencing_runs.runs_for(sample)
            if not pairings:
                writer.writerow(start + [""] * (len(COLUMNS) - len(start)))
            for pairing in pairings:
                run = pairing.run
                writer.writerow(start + [run.accession, pairing.basis, pairing.note] + [
                    "" if getattr(run, fact) is None else getattr(run, fact)
                    for fact in sequencing_runs.FACTS])

    # --- from the read files --------------------------------------------------------------

    def _from_reads(self, dry_run):
        samples = added = removed = 0
        runs = set()
        for sample in Sample.objects.iterator(chunk_size=500):
            new, gone = sequencing_runs.refresh_from_inputs(sample, dry_run=dry_run)
            if new or gone:
                samples += 1
            added += len(new)
            removed += len(gone)
            runs.update(new)
        self.stdout.write("%s %d pairing%s to %d run%s, on %d sample%s%s." % (
            "Would add" if dry_run else "Added", added, "" if added == 1 else "s",
            len(runs), "" if len(runs) == 1 else "s", samples, "" if samples == 1 else "s",
            "; and %s %d no longer named" % ("remove" if dry_run else "removed", removed)
            if removed else ""))

    # --- from a spreadsheet ---------------------------------------------------------------

    def _apply(self, path, dry_run):
        try:
            with open(path, encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise CommandError("Could not read %s: %s" % (path, error))
        if not rows:
            raise CommandError("%s has no rows." % path)

        problems, wanted, seen, skipped = [], [], set(), 0
        for line, row in enumerate(rows, start=2):
            run = sequencing_runs.clean(_cell(row, "run"))
            if not run:
                skipped += 1
                continue
            sample = self._sample(_cell(row, "sample_id"), _cell(row, "sample_accession"))
            if sample is None:
                problems.append("line %d: no one sample is %s" % (line, " and ".join(
                    word for word in (_cell(row, "sample_id"), _cell(row, "sample_accession"))
                    if word) or "named (give sample_id or sample_accession)"))
                continue
            basis = _cell(row, "basis")
            existing = SampleRun.objects.filter(sample=sample, run__accession=run).first()
            problem = sequencing_runs.check_pairing(sample, run, basis, existing)
            if problem is None and (sample.pk, run) in seen:
                problem = "sample %d and %s are in the file twice" % (sample.pk, run)
            if problem:
                problems.append("line %d: %s" % (line, problem))
                continue
            seen.add((sample.pk, run))
            facts = {fact: _cell(row, FACT_COLUMNS.get(fact, fact))
                     for fact in sequencing_runs.FACTS}
            wanted.append((sample, run, basis, _cell(row, "note"), facts))
        if problems:
            raise CommandError("Nothing was changed.\n" + "\n".join(problems))

        counts = {"added": 0, "changed": 0}
        filled, disagreements = 0, []
        with transaction.atomic():
            for sample, run, basis, note, facts in wanted:
                done = sequencing_runs.pair(sample, run, basis, note)
                if done:
                    counts[done] += 1
                got, differ = sequencing_runs.fill_run(
                    SequencingRun.objects.get(accession=run), facts)
                filled += bool(got)
                disagreements += [(run,) + one for one in differ]
            if dry_run:
                transaction.set_rollback(True)
        for run, fact, have, given in sorted(set(disagreements)):
            self.stdout.write("%s: %s is %s here and %s in the file; left as it is."
                              % (run, fact, have, given))
        self.stdout.write("%s %d and changed %d pairing%s of %d row%s with a run; filled in "
                          "%d run%s; skipped %d row%s with no run." % (
                              "Would have added" if dry_run else "Added", counts["added"],
                              counts["changed"], "" if counts["changed"] == 1 else "s",
                              len(wanted), "" if len(wanted) == 1 else "s",
                              filled, "" if filled == 1 else "s",
                              skipped, "" if skipped == 1 else "s"))

    def _sample(self, pk, accession):
        named = []
        if pk:
            named.append(Sample.objects.filter(pk=int(pk)).first() if pk.isdigit() else None)
        if accession:
            named.append(Sample.objects.filter(accession=accession.upper()).first())
        if not named or None in named or len({one.pk for one in named}) > 1:
            return None
        return named[0]

    # --- from the archive -----------------------------------------------------------------

    def _look_up(self, dry_run, limit, again):
        from mutint_import import sra_fetch

        runs = SequencingRun.objects.order_by("accession")
        if not again:
            runs = runs.filter(looked_up_at__isnull=True)
        pending = {run.accession: run for run in runs}
        total = len(pending)
        asked = filled = unknown = requests = 0
        disagreements = []

        def take(answer):
            nonlocal filled
            run = pending.pop(answer.accession, None)
            if run is None:
                return
            got, differ = sequencing_runs.fill_run(
                run, sequencing_runs.facts_from(answer), looked_up=True, dry_run=dry_run)
            filled += bool(got)
            disagreements.extend((run.accession,) + one for one in differ)

        def ask(token):
            nonlocal requests
            if requests:
                time.sleep(sra_fetch.POLITE_DELAY_SECONDS)
            requests += 1
            try:
                return sra_fetch.look_up(token)
            except sra_fetch.FetchError as error:
                raise CommandError("%s\nStopped after %d of %d runs; what was filled in is kept."
                                   % (error, asked, total))

        while pending and not (limit and asked >= limit):
            accession = next(iter(pending))
            before = len(pending)
            answers = ask(accession)
            mine = [answer for answer in answers if answer.accession == accession]
            if not mine:
                unknown += 1
                run = pending.pop(accession)
                self.stdout.write("%s: the archive does not know it." % accession)
                if not dry_run:
                    sequencing_runs.fill_run(run, {}, looked_up=True)
            else:
                take(mine[0])
                # The rest of its study in one request, where others are waiting.
                study = mine[0].study_accession
                if study and pending:
                    for answer in ask(study):
                        take(answer)
            asked += before - len(pending)

        for run, fact, have, given in disagreements:
            self.stdout.write("%s: %s is %s here and %s at the archive; left as it is."
                              % (run, fact, have, given))
        self.stdout.write("%s %d of %d run%s in %d request%s: %s %d, %d unknown to the archive%s." % (
            "Asked about", asked, total, "" if total == 1 else "s", requests,
            "" if requests == 1 else "s", "would fill in" if dry_run else "filled in", filled,
            unknown, ", %d left for next time" % len(pending) if pending else ""))
