# Task manifest version 1

A task manifest binds verbatim issue text to an exact repository base commit, a trusted prebuilt
environment identity, and ordered original-test commands. Loading a manifest is deterministic and
does not acquire a repository or execute any repository code.

PatchProof accepts UTF-8 YAML (`.yaml` or `.yml`) and JSON (`.json`) up to 1 MiB. Mapping keys must be
unique, unknown fields are rejected, and YAML anchors and aliases are unsupported. Commands are
argument vectors, never shell strings. Repository URLs must be credential-free HTTPS URLs; base
commits must be full lowercase 40- or 64-character Git object IDs. Environment images use a bounded,
ASCII, named OCI-style reference ending in exactly one immutable lowercase
`@sha256:<64 hex>` digest; URL syntax, option-like/absolute values, uppercase repository names, IPv6
registry literals, and invalid ports are rejected. YAML values must stay within the JSON data model,
so timestamps are quoted strings rather than YAML-native timestamp values.

After validation, PatchProof expands schema defaults and serializes the model using
`canonical-json-v1`: UTF-8 JSON, sorted object keys, no insignificant whitespace, and no non-finite
numbers. The `manifest_hash` is SHA-256 over those canonical bytes. The separate `source_hash` covers
the exact submitted YAML or JSON bytes; the loader returns those bytes so the Phase 1 persistence
layer can retain them independently. Equivalent YAML and JSON therefore share a semantic manifest
hash while retaining different source identities.

## Required shape

```yaml
schema_version: "1"
task_id: dataset/example-1
revision: 1
title: Preserve the lower-boundary behaviour
issue:
  description: Return an empty result at the documented lower boundary.
  source_type: curated_fixture
  source_id: example-1
repository:
  schema_version: "1"
  repository_url: https://github.com/example/project.git
  base_commit: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  vcs_type: git
  checkout_subdirectory: .
  python_version: "3.12"
  environment_image: ghcr.io/patchproof/python:3.12@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
original_test_commands:
  - argv: [python, -m, pytest, -q]
    working_directory: .
source_provenance:
  source_name: example-dataset
  source_record_id: example-1
  imported_at: "2026-07-20T12:00:00Z"
  importer_version: example-importer@1
  usage_note: Illustrative only; not a runnable or selected evaluation task.
```

The example is deliberately illustrative: its repository, commit, and image have not been selected
or verified for execution.

Manifest commands are shell-free argument vectors and must themselves be secret-free because their
exact values are persisted. Validation rejects control characters, credential-bearing URLs, and
recognizable token/password/authorization/credential options or assignments; curators must still
review inputs because lexical checks cannot discover every opaque secret. The implemented Phase 1
original-test runner is narrower: it can instrument only direct `pytest`, `python -m pytest`,
`python3 -m pytest`, or `python3.12 -m pytest` commands. Shells, wrappers, and commands that select
their own `--junitxml`/`--junit-xml` destination are rejected in a typed preflight before repository
materialisation rather than guessed. PatchProof adds a fixed
`/workspace/.patchproof-results/pytest-junit.xml` destination and
derives test counts only from bounded, inode-revalidated, structurally consistent JUnit XML. It does
not infer a pass from terminal prose. Each declared command runs in a fresh tracked-content export,
so filesystem mutations do not carry to the next command.

Production repository acquisition remains limited to the credential-free curated HTTPS URL in the
manifest. Test-only local repository handles used by integration tests cannot be expressed here.
Execution also requires the digest-pinned image to exist locally; the Docker executor denies pulls
and does not build an image from repository content.

## Validation

```bash
uv run patchproof task validate task.yaml
uv run patchproof task validate task.yaml --json
```

The command reports the task ID, revision, base commit, command count, canonical manifest hash, and
exact source hash. A zero exit code means the input satisfies schema version 1; it is not evidence that
the repository is available, the base commit exists, the image is trusted, or the task is suitable for
the benchmark. Those checks belong to separate Phase 1 acquisition, materialisation, export, and
execution gates; the validation command does not run them.
