"""A second caller that found the same mutations changes no answer: one test for every reader.

A page or plugin that counts mutations subclasses `SecondCallerMixin` beside its own fixture
and says what it answers:

    class SecondCallerTestCase(SecondCallerMixin, MyFixture):
        def answers(self):
            return my_payload(self.experiment)

It is also run with a caller that found *other* mutations, which must change the answer, and
must change it back once that caller is not counted or its calls are ignored.

The second caller gives every mutation another frequency, because breseq leads and its
frequency is the one that shows.
"""

import json

from mutint_experiment import paths
from mutint_experiment.caller_policy import set_not_counted
from mutint_sample.models import CallSet, Mutation, MutationCall, Sample


def add_second_caller(experiment, caller="gatk", frequency=0.37):
    """Give every sample of `experiment` a call set by `caller` with all of its calls."""
    samples = Sample.objects.filter(**{paths.to_experiment(): experiment})
    calls = list(MutationCall.objects.filter(sample__in=samples))
    for sample in samples:
        CallSet.objects.get_or_create(sample=sample, name="breseq",
                                      defaults={"caller": "breseq"})
        CallSet.objects.create(sample=sample, name=caller, caller=caller)
    MutationCall.objects.filter(pk__in=[call.pk for call in calls],
                                source=None).update(source="breseq")
    for call in calls:
        call.pk, call.source, call.frequency = None, caller, frequency
        call._state.adding = True
    MutationCall.objects.bulk_create(calls)
    return len(calls)


def add_mutations_only_it_found(experiment, caller="gatk"):
    """Give `caller` a mutation in every sample that nobody else reported there, made from one
    that sample carries. Returns how many."""
    made = 0
    for call in (MutationCall.objects.filter(source=caller, sample__in=Sample.objects.filter(
            **{paths.to_experiment(): experiment})).select_related("mutation")
            .order_by("sample_id", "mutation_id").distinct("sample_id")):
        mutation = Mutation.objects.get(pk=call.mutation_id)
        mutation.pk, mutation.allele_key = None, None
        mutation.start_position += 3
        mutation._state.adding = True
        mutation.save()
        MutationCall.objects.create(sample_id=call.sample_id, mutation=mutation, present=True,
                                    frequency=1.0, source=caller)
        made += 1
    return made


class SecondCallerMixin:
    maxDiff = 4000

    def answers(self):
        raise NotImplementedError

    def test_a_second_caller_with_the_same_mutations_changes_no_answer(self):
        before = json.dumps(self.answers(), sort_keys=True, default=str)
        self.assertGreater(add_second_caller(self.experiment), 0)
        self.assertEqual(before, json.dumps(self.answers(), sort_keys=True, default=str))

    def test_a_caller_that_is_not_counted_changes_no_answer(self):
        self._disagreeing_caller(
            lambda: set_not_counted(self.experiment, ["gatk"]))

    def test_a_caller_whose_every_call_is_ignored_changes_no_answer(self):
        self._disagreeing_caller(
            lambda: MutationCall.objects.filter(source="gatk").update(
                review=MutationCall.IGNORED))

    def counted_answers(self):
        """The answers that follow which calls count; a page about what is stored is not one."""
        return self.answers()

    def _disagreeing_caller(self, leave_out):
        before = json.dumps(self.counted_answers(), sort_keys=True, default=str)
        self.assertGreater(add_second_caller(self.experiment), 0)
        self.assertGreater(add_mutations_only_it_found(self.experiment), 0)
        self.assertNotEqual(before, json.dumps(self.counted_answers(), sort_keys=True, default=str))
        leave_out()
        self.experiment.refresh_from_db()
        self.assertEqual(before, json.dumps(self.counted_answers(), sort_keys=True, default=str))
