# Datasets

This directory holds small, versioned task manifests and acquisition metadata—not unrestricted
repository snapshots or benchmark payloads.

Each manifest must record the source, task ID, issue provenance, repository URL, immutable base commit,
licence and redistribution status, retrieval time, schema version, and content hashes. Candidate
patches, trajectories, hidden tests, and derived labels require equivalent provenance. Do not commit
benchmark gold data where it could leak into verification inputs.

