## Squash-merge commit message

<!--
  The repository uses squash merge. The subject of the merge commit is the PR
  title (Conventional Commits: `type: imperative summary`), so the fenced block
  below holds only the BODY and never repeats the title.

  GitHub does not fill the body from this block. Merge with
  `merge-pr.sh` of energy-node (run it inside this checkout), or copy the block
  into the merge dialog.

  End with the co-author trailer of the model that did the work (Sonnet or Opus).
-->

```text
<why the change is needed and what it does>

- <change>

Co-authored-by: Claude <Sonnet|Opus> <x.y> <noreply@anthropic.com>
```

## Notes for the reviewer

<!-- Anything that does not belong into the commit message. -->

## Checks

- [ ] `pytest -q`
- [ ] Live build of an affected integration (`python -m ha_ports_builder expert <domain> ...` or `build`)
- [ ] The report, `port.json` and the catalog stay readable for released installers
- [ ] No layer pin or catalog change, or it is described above
