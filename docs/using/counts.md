# Counting mutations

The **Counts** page (in an experiment's section of the sidebar) draws one horizontal bar per
sample, or per population, split into the kinds of mutation it carries.

## What is counted

- **Per sample**, each mutation the sample carries counts once.
- **Per population**, each *distinct* mutation found in any of the population's samples
  counts once. A mutation seen at five time points is one mutation.
- The designated ancestor's mutations are subtracted from every sample, and the ancestor has
  no bar of its own.
- Your frequency range and ignored genes apply. Set them in the **Showing** line above the
  plot. The same filter is used by the Mutations page.

A sample or population with nothing left after this still gets a bar, with *N* = 0.

## The kinds of mutation

The colours are the ones *Recurrent*'s Count plots use. A bar is a thick part for indels,
large deletions and insertions, mobile element insertions and other structural changes.
A thinner part continues it for base substitutions: nonsense, nonsynonymous, synonymous, RNA gene or
pseudogene, and intergenic.

Tick **Hatch predicted inactivating** to hatch the part of each segment made of mutations
predicted to inactivate a gene: a nonsense SNP, a frameshift, a mobile element
insertion in its first 80%, and so on, as *breseq* decides it.

## Colour and order

Sample and population names are coloured as Compare colours its sample columns: by
population (the default), by treatment where samples carry one, or not at all. The choice is
the one Compare remembers for the experiment, so changing it on either page changes both.

**Order by** puts rows in one of these orders:

- population, then timepoint (the Overview's order, and the default);
- timepoint, then population;
- treatment, then population, then timepoint;
- treatment, then timepoint, then population.

The two treatment orders are offered only when some sample carries a treatment. A light rule
separates the groups the order leads with.

Lumped by population there are no timepoints, so the menu offers **population** and, with
treatments, **treatment, then population**. A timepoint order you chose by sample shows as the
one it equals, and comes back when you switch to Sample.

## Exporting

**CSV** writes one row per bar, in the order shown. By sample, each row has its population,
time point and treatment. By population, each row has its treatment. Then come *N*, and for
each kind of mutation its count and how many of those are predicted to inactivate a gene.

**SVG** writes the plot with its legend drawn in, ready for Illustrator or Inkscape. **PNG**
is the same picture as an image, about 1400 pixels on its longer side, for a slide or a
document.
