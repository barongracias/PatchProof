# Security and sandboxing

Status: accepted threat model and proposed MVP controls. This document describes
minimum requirements, not a claim that the current Phase 1 increment implements
every control. The Docker execution profile remains pending.

## Security position

PatchProof executes repositories, dependencies, candidate patches, existing tests,
and generated tests that may run arbitrary code. **Docker alone is not a complete
security boundary for hostile code.** A container shares the host kernel, daemon
misconfiguration can grant host-equivalent access, and kernel or runtime defects
can permit escape.

The local MVP is suitable only for curated public repositories and patches on a
dedicated development or CI host with no valuable secrets. It is not suitable for
running anonymous adversarial submissions on a contributor's everyday workstation
or for providing a multi-tenant public service. Stronger isolation is required
before those use cases.

Security failures must be distinguished from verification results. An environment
failure, timeout, OOM kill, or denied network request is not automatically evidence
that a candidate patch is incorrect.

## Assets and trust boundaries

Assets to protect include:

- host files, processes, kernel, Docker daemon and local network;
- source-control, model-provider, cloud and package-registry credentials;
- private repository content and benchmark hidden tests;
- PatchProof control-plane code, policies, task manifests and evidence records;
- integrity and confidentiality of reports, trajectories, logs and artefacts;
- compute availability and API/compute budgets;
- other runs and repository caches.

The trusted computing base for the MVP includes the host OS and kernel, Docker
Engine/runtime, selected base images, PatchProof control plane, Git acquisition
code, sandbox policy and artefact extractor. Repository content, issue text,
patches, model output, dependencies, install scripts, tests, generated tests,
filenames, archive metadata, and report-facing log text are untrusted.

The control plane runs outside the repository container. It holds only the minimum
credentials needed for acquisition or model calls and never passes them into the
execution environment. The container receives a disposable workspace and a
capability-bounded command, then returns size-limited artefacts through a validating
extractor. It never receives a writable host project mount or Docker socket.
The control plane never auto-discovers configuration from the process working
directory or a task checkout. Dotenv or other configuration files require an
explicit trusted path selected before candidate materialisation.

## Threats and required treatment

### Arbitrary command execution

Pytest collection, imports, build backends, compiler hooks, fixtures, and ordinary
application code can all execute commands. A command allowlist reduces accidental
surface but cannot make `pytest` safe. All repository-originated execution,
including environment discovery, occurs in the sandbox. Host shell interpolation
of repository/model strings is forbidden; commands use argument vectors where
possible. The sandbox must not expose host process namespaces, devices, privileged
mode, runtime sockets, or host control APIs.

### Trusted-host Git acquisition

Git acquisition runs in the trusted control plane and therefore needs a narrower
policy than ordinary user Git. The MVP accepts only curated HTTPS repository
origins. It rejects local paths, `file://`, SSH/scp syntax, custom remote-helper
schemes, redirects to a disallowed origin, and abbreviated or symbolic base
revisions. The resolved base must be a full commit object ID and remain reachable
from the acquired object store used for that task.

Invoke Git with a clean, explicit environment and isolated system/global config:
disable credential helpers, terminal prompts, hooks, aliases, protocol overrides,
clean/smudge filters, Git LFS, and submodule recursion unless a later reviewed
policy enables one. Do not forward proxy, SSH-agent, or repository-host
credentials into untrusted operations. Bound acquisition by monotonic timeout,
object/pack and checkout disk limits, and a reviewed maximum repository size;
record bytes, object count, resolved URL/commit, Git version, redirects, and
terminal state. A repository that needs authentication, custom helpers, submodules,
or unsupported protocols is ineligible for the first vertical slice rather than a
reason to weaken the trusted controller.

Automated tests may inject PatchProof-owned synthetic repositories through a
separate test-only fixture provider. That provider is not addressable from an
external task manifest and does not establish support for local repository paths.

### Filesystem access

Malicious code may read mounted files, modify evidence, fill disks, or probe procfs
and device nodes. Give each run a fresh, exclusive workspace. Mount immutable
inputs read-only where practical, copy the candidate into a disposable writable
layer, use a read-only container root filesystem, and provide only size-limited
`tmpfs` or ephemeral volumes for `/tmp`, caches, home, and work. Never mount the
host repository, home directory, SSH directory, credential helpers, package-manager
configuration, Docker socket, or artefact store into an untrusted container.

The base workspace, candidate workspace, and generated-test workspace are
separate. Tests cannot write back to canonical patch bytes or baseline evidence.
Trusted artefact and temporary-run roots are owner-controlled real directories,
created with mode `0700` on POSIX, and must not be symlinks or traverse
repository-controlled symlink components. Existing paths with unsafe ownership,
type, or group/other permissions fail preflight rather than being followed.

### Network access

Runtime containers use no network by default (`--network=none`). This prevents
ordinary exfiltration and external side effects but is not a substitute for kernel
isolation. Tests requiring network are unsupported in the MVP unless they target
an explicitly provisioned local fixture network with no route to the host,
internet, cloud metadata services, or other runs.

Any future dependency acquisition belongs to a separate, auditable image-build
phase. Where its reviewed policy permits network access, run it without secrets,
restrict destinations when the platform supports reliable egress policy, pin base
images by digest, prefer lockfiles and hashes, and retain package/build logs and
resolved dependency metadata. Do not allow arbitrary build containers onto the
host network. A simple Docker network flag cannot express a trustworthy domain
allowlist.

### Secret exposure

Run untrusted code with a fresh environment built from an empty deny-by-default
environment allowlist. Do not pass Git, SSH, registry, model-provider, cloud, CI,
or signing credentials; do not mount credential files or forward SSH agents.
Disable cloud metadata access in any future managed environment. Proxy variables,
credential-helper settings and inherited configuration count as secrets/capabilities
and must be removed.

The control plane should use short-lived, least-privilege credentials when it
fetches repositories or calls models. Secret scanning and output redaction reduce
accidental disclosure but are not relied upon as the primary boundary.

### Resource exhaustion and fork bombs

Untrusted code can consume CPU, memory, processes, file descriptors, storage and
log bandwidth. The initial per-container ceiling is:

| Resource | MVP default | Enforcement intent |
|---|---:|---|
| CPU | 2 logical CPUs | Docker CPU quota, not only scheduling priority |
| Memory | 4 GiB | Hard memory limit; record OOM evidence |
| Swap | 0 additional bytes where supported | Prevent host swap exhaustion |
| Processes | 256 PIDs | Container PID limit to constrain fork bombs |
| Open files | 1,024 | `nofile` ulimit |
| Writable storage | 10 GiB | Size-bounded ephemeral volume and build-cache quota |
| Captured stdout/stderr | 10 MiB per stream per command | Stream cap with explicit truncation marker |

These are experiment defaults, not universal repository requirements. A task may
declare a reviewed alternative, but changes are part of harness configuration and
must be applied consistently to paired candidates. The host also needs aggregate
limits so concurrent containers cannot each consume the full machine. Kill and
record a run that exceeds a hard limit; never report it as a test assertion
failure.

### Timeouts

Use layered monotonic deadlines:

- 10 minutes per individual command;
- 20 minutes per test or mutation phase;
- 45 minutes for the complete candidate-verification run;
- a shorter configurable idle-output watchdog only as a diagnostic, not proof of
  a hang.

On expiry, mark the execution timed out, send a brief graceful termination to the
container process group, then forcibly kill the container after at most 10
seconds. Child processes must not survive. Preserve partial, capped logs and
resource status. Environment builds have a separate bounded deadline and are not
silently charged as patch-test time. Any changed limits are recorded in the
experiment configuration.

### Malicious tests

Existing, candidate-modified, hidden, and generated tests have the same execution
authority as arbitrary repository code and receive the same isolation. Test
collection itself is unsafe and belongs in the sandbox. Candidate changes to tests,
fixtures, configuration or test selection are detected before execution and
reported as edit-integrity evidence; they are not trusted because the suite passes.

Hidden tests are withheld from the patch-producing agent and verifier model and
are injected read-only only for restricted evaluation. Candidate code runs in the
same evaluation boundary and may inspect files available there; the local MVP does
not provide a strong anti-oracle-extraction boundary against a deliberately
malicious candidate. Results are exported through a restricted aggregate channel,
and hidden source is excluded from the normal report. Stronger evaluator isolation
is required before accepting adversarial submissions.

### Package-install scripts

PEP 517 build backends, `setup.py`, native compilation and package-manager hooks
can execute arbitrary code during installation. Installation therefore occurs in
an isolated build container with the same no-secret and resource constraints,
not on the host. Prefer locked dependencies, wheel-only installs where viable,
hash verification, pinned index configuration, and digest-pinned base images.

The first Phase 1 vertical slice does not execute repository-authored Dockerfiles,
environment recipes, dependency installers, or build hooks. It uses only trusted
prebuilt images pinned by digest. Supporting repository-authored builds requires a
separate builder contract, network and output policy, cache isolation, provenance
schema, and adversarial tests; the runtime sandbox must not be reused by assumption.

Lockfiles and registry signatures improve provenance but do not make dependencies
benign. Repository-specific install scripts are preserved, hashed, and logged.
Images are scanned where tooling is available, assigned an immutable digest, and
used without runtime package installation. Builds that require broad credentials
or unbounded network access are unsupported in the MVP.

### Symlink, path and archive attacks

Patch paths, repository trees, submodules, archives and output paths may contain
traversal, absolute paths, symlinks, hard links, special files, case collisions or
Unicode ambiguity. Before materialisation, reject paths that escape the logical
workspace after normalisation. Do not follow symlinks while copying artefacts or
writing by a model-supplied name. Reject device nodes, sockets, FIFOs, setuid bits,
unexpected hard links, and artefacts whose resolved path crosses a mount boundary.

Use descriptor-relative/no-follow operations where supported and re-check the
resolved path at extraction time to reduce time-of-check/time-of-use races. Treat
Git submodules, LFS filters and clean/smudge filters as disabled unless explicitly
supported and pinned. Never extract untrusted archives directly into a host path.

### Unsafe Docker configuration

The executor must never use `--privileged`, host PID/IPC/user/network namespaces,
host devices, additional capabilities, writable sensitive mounts, or a mounted
Docker/containerd socket. It should use:

- a non-root UID/GID with no host identity assumption;
- rootless Docker or user-namespace remapping where available;
- `--cap-drop=ALL` and `no-new-privileges`;
- a current restrictive seccomp profile and AppArmor/SELinux policy where
  supported;
- read-only root filesystem plus explicitly sized writable locations;
- PID, CPU, memory, swap, file-descriptor and disk limits;
- an init process that reaps children and termination of the full process group;
- digest-pinned, minimal base images kept current through a documented rebuild
  process;
- no runtime network and no host port publication.

Unsupported host controls are captured as sandbox capability warnings and may make
a run ineligible for security-sensitive evaluation. Image labels or container
names are not security controls. Access to the Docker daemon is effectively
root-equivalent on typical installations and remains in the trusted executor only.

### Generated-test execution

Model output is untrusted code and may be malicious through prompt injection,
accident, or compromised model/context. Generated tests are stored first as inert
artefacts, size/type checked, and placed only in a disposable workspace. Static
parsing and forbidden-pattern checks are useful quality signals but are not a
security boundary. The test then receives the same container, network, secret,
resource and timeout controls as repository code.

A generated test cannot modify the candidate patch or canonical original tests,
and its artefacts are labelled with generator/model, prompt, context and validation
provenance. Invalid or unsafe proposals are findings about the verifier, not the
candidate patch.

### Logs and artefact retention

Logs can contain secrets present in the repository, personal data, proprietary
source, malicious terminal escapes, huge payloads and crafted HTML/Markdown. Capture
stdout and stderr as bytes with strict limits, digests and truncation status.
Render escaped plain text; strip or neutralise terminal control sequences in the
view while retaining access-controlled raw bytes when policy allows. Never render
repository-controlled HTML as trusted report markup.

Every extracted artefact has a declared type, size limit, digest, producer and
relative logical name. Reject links and unexpected file types. The run manifest
distinguishes raw, sanitised and rendered forms and provides integrity checks.

The MVP default retention proposal is 30 days for raw logs/trajectories and 90 days
for sanitised metadata/reports in local experiments, subject to repository licence,
privacy and dataset constraints. Published reproducibility bundles require an
explicit allowlist and review; source or secrets are not published merely because
they are content-addressed. Deletion must include blobs, caches and indexes, with
retention decisions recorded. Exact retention remains an operational policy to
review before an external pilot.

## MVP execution lifecycle

1. The trusted control plane validates task, commit, patch, command and path
   fields, then records their digests.
2. Repository acquisition follows the curated HTTPS-only Git policy and populates
   a read-only source cache without running repository hooks, filters or install
   code.
3. Phase 1 selects a trusted prebuilt environment image pinned by digest. A future
   isolated builder may replace this step only after its separate policy is
   accepted and implemented.
4. A fresh workspace is copied from the verified base; the candidate patch is
   applied and checked without executing repository code.
5. The executor starts a non-root, capability-dropped, no-network container with
   immutable inputs and bounded writable storage.
6. It runs one declared command under layered deadlines and streams size-limited
   output to the trusted collector.
7. The container is destroyed after the phase. Only allowlisted artefacts are
   copied out through no-follow, size/type/path validation.
8. Results include limits, actual exit/timeout/resource state, image digest,
   artefact digests and any unavailable host controls.
9. Disposable workspaces and volumes are removed; approved artefacts follow the
   retention policy. The base cache is never populated from a dirty workspace.

Temporary directories use one unpredictable, owner-only directory per run under a
dedicated PatchProof root. Paths are not shared between concurrent runs. Cleanup
occurs after handles are closed and containers stopped; a startup janitor may
remove abandoned directories only after verifying ownership and an expected marker
file. Cleanup code must not recursively follow symlinks.

## Network-dependent repositories

The MVP default is to mark tests requiring external services as unsupported or to
replace them with curated local fixtures defined by the task. If dependency
resolution cannot complete under the separate build policy, the task is an
environment failure and remains out of the valid experiment set under a
prespecified exclusion rule. PatchProof must not quietly enable general runtime
egress to improve pass rate.

## Incident and result classification

Execution terminal states include at least `exited`, `timed_out`, `oom_killed`,
`resource_limited`, `cancelled`, `sandbox_error`, and `not_started`. Test parsing is
a separate status. A verification finding may identify environment incompatibility
but must not turn a sandbox error into candidate incorrectness without independent
evidence.

Unexpected host access, daemon/runtime errors, cross-run data visibility, secret
detection, artefact path violations, or containment-control failures stop the run
and quarantine its outputs. The event is logged outside the untrusted workspace;
external publication or continued execution requires review.

## Known MVP limitations

- Containers share the host kernel and do not defend against all kernel/runtime
  vulnerabilities or side channels.
- Local Docker configuration varies; rootless mode, user namespaces, seccomp,
  AppArmor/SELinux, disk quotas and reliable egress filtering may not all be
  available.
- Curated dependency builds still execute third-party code and can be affected by
  supply-chain compromise, registry drift or mutable upstream artefacts.
- Resource accounting and termination can be imperfect across platforms,
  especially Docker Desktop virtualisation.
- Static generated-code checks cannot establish safety.
- Redaction cannot guarantee removal of unknown secrets or personal data.
- No multi-tenant isolation, public untrusted-submission service, or formal
  containment guarantee is provided.

These limitations must be visible in developer documentation and verification
reports. They are not waived by a successful `patchproof doctor` check.

## Future stronger isolation

Before accepting hostile or multi-tenant workloads, evaluate ephemeral VM or
microVM isolation (for example Firecracker-based workers), gVisor, Kata Containers,
or a managed batch platform with per-job identity and network policy. A stronger
design should add immutable worker images, verified boot/image provenance,
dedicated tenant boundaries, outbound proxies with auditable egress, metadata
service denial, per-run service accounts with no default permissions, encrypted
artefact transport, central audit logs, vulnerability/patch management, and an
incident-response process.

The interface between the control plane and a future worker remains a signed or
authenticated execution request containing immutable digests and bounded policy,
and a result containing execution metadata plus artefact digests. Moving to cloud
jobs does not by itself make execution safe and is intentionally deferred until
the local experimental harness is correct and reproducible.

## Pre-pilot security gate

Before any external pilot that executes participant repositories, require:

- an implementation review against every control in this document;
- adversarial tests for traversal, symlinks, fork bombs, log floods, environment
  leakage, network denial, timeouts, OOM and daemon-socket absence;
- documented supported host platforms and capability detection;
- dependency/image update and vulnerability response procedures;
- retention, deletion, privacy, licence and incident-response policies;
- isolation appropriate to the submitter trust level;
- explicit acceptance of remaining risk by the project owner.

Any architectural change that expands execution authority, networking, secrets,
multi-tenancy, cloud identity, or artefact publication requires a security review
and an entry in [13_DECISION_LOG.md](13_DECISION_LOG.md).
