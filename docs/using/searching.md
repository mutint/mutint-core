# Searching

**Search** finds mutations across every experiment you can open.

## The search box

Type one or more genes. Upper or lower case does not matter.

| Type | To find |
|---|---|
| `pykF` | mutations in genes with pykF anywhere in the name |
| `pykF, rpoB` | mutations in either gene |
| `rpo*` or `*B` | genes that start with rpo, or end with B |
| `rpo*, -rpoS` | the same, leaving out rpoS |

A deletion that covers several genes is found by any of them. On a site with accession numbers, typing one goes
straight to that project, experiment or sample.

The number of a [public sequencing run](sequencing-runs.md) goes to the sample recorded as coming from it, and so
does the run's experiment (SRX), submission, BioSample or study. Several samples are listed.

**More filters** narrows a search by project, study category, mutation type, strain, reference sequence, position
or frequency. Each can also be used with the search box empty. The ones in use are listed under the box, and the
× on each removes it.

## The results

- **By experiment** lists the experiments with a match, and how many of their samples have one. Press **+** to see
  that experiment's mutations and which samples have them.
- **By mutation** lists each mutation once, the ones in the most experiments first. Press **+** to see the
  experiments. Two experiments share a mutation only if their reference sequences have the same name, so the same
  change against two genomes is two lines. It draws at most 500.
- **Every sample** is the full table of mutations by samples, with its own filters and export. A search that finds
  too much for one table says so.

Mutations in an experiment's designated ancestor are left out. The address holds the whole search, so you can
bookmark it or send it to someone. They will see only the experiments they can open.
