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

## Exporting

The **Export** tab on a sample's Mutations page gives a GenomeDiff or a VCF. Tick one source for
that program's own file, or several for one merged file with each mutation once. Hand-added
mutations are a source of their own. An experiment's archive carries every program's results.
