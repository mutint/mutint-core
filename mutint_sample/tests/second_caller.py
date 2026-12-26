"""A second caller that found the same mutations changes no answer: one test for every reader.

A page or plugin that counts mutations subclasses `SecondCallerMixin` beside its own fixture
and says what it answers:

    class SecondCallerTestCase(SecondCallerMixin, MyFixture):
        def answers(self):
            return my_payload(self.experiment)

The second caller gives every mutation another frequency, because breseq leads and its
frequency is the one that shows.
"""

import json

from mutint_experiment import paths
from mutint_sample.models import CallSet, MutationCall, Sample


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


class SecondCallerMixin:
    maxDiff = 4000

    def answers(self):
        raise NotImplementedError

    def test_a_second_caller_with_the_same_mutations_changes_no_answer(self):
        before = json.dumps(self.answers(), sort_keys=True, default=str)
        self.assertGreater(add_second_caller(self.experiment), 0)
        self.assertEqual(before, json.dumps(self.answers(), sort_keys=True, default=str))
