# Task manifests

SWE-bench-style, versioned task manifests will live here after task selection and redistribution
constraints are resolved. No evaluation dataset has been selected yet.

Task manifest schema version `"1"` is documented in
[`docs/task-manifests.md`](../../docs/task-manifests.md). Validate a curated manifest without
executing repository code:

```bash
uv run patchproof task validate path/to/task.yaml
```

Validation does not make a repository or patch safe to execute. Production manifests accept only
credential-free HTTPS repository coordinates and digest-pinned prebuilt images; the later acquisition
and sandbox services must independently re-enforce those policies.
