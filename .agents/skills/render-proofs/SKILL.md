---
name: render-proofs
description: Load before adding or changing render-proof suites or the PNGs they produce.
---

# Render proofs

Run render proofs separately from the behaviour suites:

```sh
JRBAR_RENDER_PROOF_DIR=<a scratch folder> make proofs-smoke
```

For one proof suite, run it with the render flag scoped to that command:

```sh
cd app && JRBAR_RENDER_PROOF=1 swift test --no-parallel --filter <ProofSuite>
```

Then open every PNG you added.

Run the behaviour suites with the render flag unset.
