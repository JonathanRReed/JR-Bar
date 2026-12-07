---
name: release
description: Load before tagging, cutting, or publishing a release.
---

# Release

Check the release without publishing:

```sh
scripts/release.sh --dry-run    # or: make release-check
```

The dry run is safe at any time. The real run, `scripts/release.sh` or
`make release`, publishes, so run it only when Jonathan asks.

Never push, tag, publish a release or edit the GitHub repository unless
Jonathan asks.

When several branches are built in parallel, only the person merging them
edits `CHANGELOG.md` and the What's New catalog. Each branch reports its
bullets instead.
