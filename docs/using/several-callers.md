# Several callers

A sample can hold the results of more than one program: *breseq*, GATK, CNVnator, and mutations
added by hand. Each keeps its own calls, and every page counts a mutation once per sample
however many of them found it. The frequency shown is the leading one's: a mutation added by
hand, then *breseq*, then GATK, then the rest.

## Importing

Give each program its own file, and drop them together or one at a time. The order does not
matter. A file says whose it is in its header, `#=CALLER gatk` in a `.gd` or `##caller=gatk` in a
VCF; a `caller` column in `metadata.csv` or the **Called by** box on the Import page says it for
files that do not. Without any of these a `.gd` is taken to be *breseq*'s, and a VCF is
recognised by its `##source` where that names a known caller.

Importing a caller's results again asks what to do with the ones that are there:

- **Replace them**, the default. Other callers' results are left alone.
- **Keep both**, under a name such as `breseq-0.40.0`. Only one of the two counts.

If mutations were edited by hand, it also asks whether to make those edits again on the new
results. Anything that cannot be matched is reported. Run *breseq* asks this when a run is
launched.

From a shell nothing is asked. `--caller`, `--call-set NAME`, `--primary` and `--keep-edits` on
`./mutint import` are the same choices.

## Seeing and deleting them

**Callers**, a button on the Samples page, lists what each sample holds from each program.
**Delete** removes one program's results from a sample or from every sample; reads, coverage and
the *breseq* report stay. **Use this one** appears where two runs were kept, and makes the other
one count. Deleting cannot be undone from the history page, but importing the files again brings
the results back.

```bash
./mutint delete_calls --experiment-id 4 --caller gatk --dry-run
```

On the Curate page a mutation is one row, and deleting it deletes every caller's call of it.
With several callers, **Called by** narrows that to one.

## Choosing which ones count

Every caller counts to begin with. On the **Callers** page, untick **Counts** under one to leave
its results out of every page, for everybody. The page says how many mutations would come or go
before you save. Nothing is deleted, and ticking it again brings everything back. The
ancestor's mutations are still subtracted whoever found them, and exported files still hold
everything.

To hide a caller for yourself alone, use the **Callers** tab on Compare, or the boxes beside the
frequency range on a sample's Mutations page.

A sample whose only results are from callers that do not count is marked *no results*: its
mutations are unknown, which is not the same as having none.

## Where they disagree

A small letter beside a number on Compare says who found a mutation that another caller could
have found and did not: `B` for *breseq*, `G` for GATK, `C` for CNVnator. `≠` marks frequencies
more than 10% apart. Point at it to see what each caller said. A caller is only held to what it
can report: GATK finds base changes and short indels, and CNVnator deletions and
amplifications of 1,000 bp or more.

Click the mark to settle it:

- **Ignore** a call that is wrong. It then counts nowhere, and the next caller's frequency shows.
  If nobody else found the mutation, the sample no longer has it.
- **Keep** a mutation that is right as it stands. Nothing changes but the mark.

The **Callers** column on a sample's Mutations page opens the same menu. To settle many at once,
use the **Disagreements** tab on the Curate page: narrow the list, tick rows, and ignore or keep
them together. It also lists what was ignored or kept, and both can be undone there or from the
history.

**Compare callers**, on a sample's Mutations page, shows any two of its sets of results side by
side, including two runs of *breseq*.

## Exporting

The **Export** tab on a sample's Mutations page gives a GenomeDiff or a VCF, without
ignored calls. Tick one source for
that program's own file, or several for one merged file with each mutation once. Hand-added
mutations are a source of their own. An experiment's archive carries every program's results, which
ones count, and what was ignored or kept.
