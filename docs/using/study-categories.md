# Study categories

A study category says what an experiment was for: bioproduction, long-term evolution, mutation
accumulation. An experiment can have any number of them, or none.

## Choosing them for an experiment

Anyone who can edit an experiment can choose its categories.

- **One experiment:** tick them on **Edit experiment**, or on **New experiment**.
- **Several at once:** in the experiment list or on a project's page, tick the experiments and press
  **Set categories**. Choose **Add** or **Remove** for each category you want to change. Experiments
  that are locked, or that you cannot edit, are skipped and named.

## Finding experiments

Click a category anywhere to list the experiments that have it, or use the **Category** menu above the
experiment list. **Search** can look for mutations in one category's experiments only. The site
**Overview** shows how many experiments have each.

You only see and count experiments you can open.

## Changing the list

The whole site shares one list, and only a site administrator can change it, on **Manage > Study
categories**. MutInt starts with sixteen, and these can be changed or deleted like any other. A deleted
one does not come back when MutInt is updated.

- **Field** is the color a category's label is drawn in everywhere: green for biotechnology,
  orange for medicine, blue for fundamental, and grey with none. The sixteen start with one each.
- **Renaming** keeps the category on its experiments. Archives made under the old name still match.
- **Merging** moves one category's experiments to another and removes the first.
- **Deleting** takes the category off every experiment that has it.

## Between sites

An [exported experiment](exporting-an-experiment.md) carries its categories. The site that imports it
matches them to its own list and never adds to it. The import's results name any it does not have.

## In a spreadsheet

```bash
./mutint categories --list                       # each category and how many experiments have it
./mutint categories --export > categories.csv    # every experiment and its categories
./mutint categories --apply categories.csv --dry-run
./mutint categories --apply categories.csv
```

Categories are separated by semicolons. `--apply` gives each experiment in the file exactly the
categories in its row, and leaves experiments not in the file alone. It works on locked experiments
too. If any row names an experiment or category that does not exist, nothing is changed.
