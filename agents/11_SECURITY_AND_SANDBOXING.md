# Security and sandboxing

Status: accepted threat model and MVP controls. The current Phase 1 increment
implements a substantial deterministic subset for bounded trusted processes, Git
acquisition and workspaces, tracked-content export, local-Docker lifecycle, and
pytest evidence capture, plus fail-fast local artefact-root writer coordination. This document still
describes minimum requirements, not
a claim that every control is implemented. No live Docker container execution has
yet been measured against an approved locally available pinned image.

The bounded verification-run store uses owner-only directories and anchors,
no-follow size-limited reads, immutable content-addressed child records, canonical
duplicate-key-safe JSON, fsync, and atomic no-replace start/final publication.
Those controls protect orderly local integrity against torn writes and accidental
replacement. An explicit writable artefact-store session now excludes another cooperating writer
for the same root on a fail-fast basis, while read-only sessions remain concurrent. These controls
do not authenticate evidence, defend against a malicious same-UID host process, support shared
writers, or recover a run after process failure. Interruption between no-replace link publication
and pending-link cleanup can leave an anchor deliberately unreadable because of its
extra hard link; no automatic repair currently decides that state is safe.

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

The original-test construction records have no dedicated host-path, Docker-socket,
configuration-directory, executable-path, ambient-environment, credential,
callable, ownership-token, or runtime-workspace fields. Bounded free-form policy
labels, warnings, and tool versions are still trusted-producer inputs and must be
sanitised before construction; their schema alone cannot prove that arbitrary text
contains no sensitive value. UID/GID remain included because they change container
permissions. Trusted executable content identities, verifier-source cleanliness,
tool versions, and injected acquisition/workspace/export policies require separate
observed evidence; the runner-owned configuration must not be presented as
attesting to those facts or opaque services.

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

The implementation applies the HTTPS, trusted-host, no-credential, no-proxy,
no-redirect, exact-object-format/commit, no-tag, no-gitlink, bounded-output,
bounded-object-count, and polled directory-size policy to a fresh owner-only bare
destination. It records host-path-free per-stage stream digests/sizes and cleanup
disposition for success and failure. Production HTTPS tests currently use an
adversarial fake Git runner. Actual-Git integration tests use only the test-local
fixture handle described above, so they do not establish that a network fetch has
been measured.

The acquired store is treated as read-only by the subsequent exact Git command
surface. It is nevertheless writable by the same host user; it is not mounted
read-only or protected against a malicious same-UID host process. Acquisition and
workspace Git clients require an absolute direct regular executable owned by root
or the effective user, reject group/world-writable and set-ID files, hash its exact
bytes, and revalidate inode, metadata, and content before and after each command.
Acquisition evidence persists the content digest without the host path. This
detects changes but cannot make the path lookup and kernel `exec` atomic against a
malicious same-UID host process; the workspace materialisation record also does not
yet persist the complete workspace-runtime policy or executable digest. These are
remaining host-isolation and provenance limitations, not properties to infer away
from passing integration tests.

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

Local artefact-store mode is explicit. Writable mode opens the validated root directory with
no-follow, non-blocking, close-on-exec flags and holds a fail-fast POSIX exclusive `flock` on that
descriptor until close. Mutating store, ingestion, runner, invocation, and run-store boundaries
retain the exact root authority through their complete effects; concurrent close waits for these
operation borrows rather than releasing the lock mid-publication. Read-only mode requires the root
and blob layout to exist, never creates them, and takes no lock. No PID file, age heuristic, or
stale-lock deletion
is used; normal close or process crash/exit releases the kernel lock only after the last inherited
descriptor closes. The descriptor is non-inheritable across `exec`, and a forked process is rejected
if it tries to use the parent lease. Advisory locking coordinates cooperating PatchProof processes
only and does not stop a malicious same-UID process from mutating the store or otherwise
interfering.

Writable roots require native directory-`flock` semantics on a reliable local filesystem. This
slice is measured on macOS; local Linux remains intended but unmeasured. Network, FUSE, and other
user-space filesystems are unsupported. Direct raw host `fork` while a writer is live is unsupported
because a child can retain the inherited descriptor until close or exit even though it cannot use
the authority. Set-ID writer execution is rejected.

The implemented local candidate ingester accepts only one explicit regular file. It uses
`lstat`, requests `O_NOFOLLOW` and `O_NONBLOCK` where the platform provides them,
descriptor/path inode comparison, a one-byte bounded-read
sentinel, and post-read size/time/identity checks. It preserves exact bytes without decoding or line
ending normalization, derives all persisted logical names from content identity, and does not
automatically store the local source-path argument. Caller-supplied `importer_version` remains
trusted persisted provenance, so trusted callers must keep it free of paths and secrets. These
filesystem checks prevent a CLI path from silently becoming a pipe, device, socket, symlink, or
unbounded input; they are not a defence against a malicious concurrent process sharing the same
host UID beyond the checked metadata window.

These checks establish bounded file and byte identity; they do not parse unified-diff syntax or
prove that the patch applies. Exact materialisation performs that later check.

The implemented Git materialiser creates separate, standalone run-local base and
candidate control repositories. Each has its own object/index state and a narrow
alternates reference to the acquired object store. The Git client accepts only
the exact inspection and non-repairing patch commands required by the
materialiser, disables protocols, hooks, filters, external diff, paging,
credentials, inherited configuration, and proxy/SSH-related environment, and
monitors each process. Candidate bytes are applied only after exact task, commit,
digest, byte-count, and non-mutating `git apply --check` binding. A check rejection
is kept distinct from a later Git or controller failure.

Those control repositories contain `.git` and are never Docker workspaces. The
execution exporter walks their stage-zero tracked tree with no-follow directory
descriptors, rechecks commit/tree/index and source inode facts before and after
copying, and rejects untracked content, unresolved stages, gitlinks,
assume-unchanged/skip-worktree or other unsupported index state, hard-linked
regular files, special files, cross-device entries, portable path collisions, and
unsafe symlinks. It copies only regular files and symlinks into a fresh `0700` tree,
normalising regular-file permissions to owner-only while preserving Git's
executable bit. Symlinks must resolve lexically through tracked files or
directories without escaping or cycling. The output is rewalked and hashed into a
host-path-free canonical content manifest before use. Workspace-export policy
version 2 persists the serialized-manifest byte ceiling, capped at 64 MiB; the
runner verifies the exact byte count, digest, recorded ceiling, and verifier
safety ceiling before parsing or persisting injected manifest bytes.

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
| Writable workspace tree | 10 GiB | Host-observed bind tree, including the initial export; future hard storage quota |
| Writable `/tmp` and `/dev/shm` | Explicit recorded sizes | Separate memory-backed allocations charged to the container memory ceiling |
| Captured stdout/stderr | 10 MiB per stream per command | Stream cap with explicit truncation marker |

These are experiment defaults, not universal repository requirements. A task may
declare a reviewed alternative, but changes are part of harness configuration and
must be applied consistently to paired candidates. The host also needs aggregate
limits so concurrent containers cannot each consume the full machine. Kill and
record a run that exceeds a hard limit; never report it as a test assertion
failure.

Docker applies CPU, memory/swap, PID, open-file, network, and timeout controls in
the create request and rejects the container unless a subsequent inspect exactly
matches the requested security and resource configuration. The persisted
`writable_storage_bytes` field scopes only the complete bind-mounted workspace tree;
the independently configured `/tmp` tmpfs and `/dev/shm` sizes are recorded
separately and remain inside the container memory cgroup. Writable workspace size
and Docker attach stdout/stderr are bounded by host polling/capture rather than
instantaneous kernel quotas. A process can overshoot between observations, and the
final observed size can exceed the configured ceiling before termination. These
limitations are emitted on every local-Docker outcome. Daemon support for all
requested resource features is not separately preflighted beyond checking the
effective created-container configuration.

### Timeouts

The target lifecycle uses layered monotonic deadlines:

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

The implemented slice currently enforces the per-command monotonic attach
deadline, terminates the bounded host client process group, and sends an explicit
Docker `KILL` before inspecting state. It does not yet compose the 20-minute phase
or 45-minute full-run deadlines, and it does not provide the target graceful
container shutdown interval. Those missing outer deadlines are capability gaps,
not permission to report a hung run as completed. The versioned runner-owned
configuration records its per-command sandbox deadline but does not invent
unenforced phase/run deadline fields.

### Malicious tests

Existing, candidate-modified, hidden, and generated tests have the same execution
authority as arbitrary repository code and receive the same isolation. Test
collection itself is unsafe and belongs in the sandbox. Candidate changes to tests,
fixtures, configuration, or test selection must be detected before execution and
reported as edit-integrity evidence; they are not trusted because the suite
passes. The current materialiser records deterministic changed-path and line
statistics, but the dedicated test-integrity classifier/finding is not yet
implemented.

For the implemented pytest slice, PatchProof supplies exactly one reserved JUnit
path inside the disposable workspace. The control plane creates an empty
owner-only file, retains its directory and file inode identities, and accepts the
result only after a bounded no-follow read proves that identity, size, mode, and
timestamps remained stable. The parser accepts only bounded strict UTF-8 XML,
rejects DTDs, entities, namespaces, unsupported structure, and inconsistent suite
aggregates, and never treats human-oriented terminal prose as semantic test
evidence. Missing or rejected XML produces unparsed/inconclusive evidence. This
does not authenticate the writer. Repository code runs as the same UID and can
write arbitrary bytes to the reserved inode; plugins, fixtures, hooks, and
configuration can influence collection and the report. The check proves bounded
path continuity, not pytest authorship, so this evidence cannot independently
justify patch acceptance. An all-skipped report is inconclusive.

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

The implemented local client accepts only an explicit absolute trusted Docker
executable, an owner-controlled control directory, a direct local Unix socket,
and an empty explicit Docker configuration directory. It passes an environment
containing only `DOCKER_HOST` and `DOCKER_CONFIG`, follows neither socket nor
configuration symlinks, and revalidates the executable's inode, metadata, and exact
content plus the directory, socket, and config inode identities before and after
every CLI invocation.

The current create profile uses `--pull=never`, a locally present named image
pinned by SHA-256 digest, non-root host-matching UID/GID, read-only root,
`network=none`, private PID/IPC/cgroup namespaces, `cap-drop=ALL`,
`no-new-privileges`, zero additional swap, PID/CPU/memory/open-file limits, an init
process, disabled healthcheck/restart/daemon logging/port publication, one
private-propagation bind mount for the `.git`-free execution tree, one bounded
`nosuid,nodev,noexec` `/tmp` tmpfs, and an explicit bounded `/dev/shm`. Images with
declared volumes or a non-Linux OS are rejected. After creation, the executor
inspects and compares image,
ownership-token label, command/entrypoint, exact environment, mount set,
HostConfig, healthcheck, and resource settings before starting the container.

The executor assigns an unpredictable name and private ownership label, and in a
`finally` path discovers cleanup candidates by that exact private name, removes
only a container whose ID/name/image/label ownership is verified, then asks the
daemon to confirm absence. A syntactically valid identifier printed by `docker
create` is not cleanup authority: when it disagrees with the exact-name candidate,
cleanup targets only the verified name candidate; when the name is absent but a
create identifier was returned, absence remains unverified because the container
could have been renamed. Primary command termination and cleanup reason/tri-state
absence evidence are separate records. If start/attach may have been invoked but
state inspection cannot prove whether the command started, start evidence remains
unknown, the persisted result is a timed `sandbox_error`, and no exit code is
invented. There is no
startup or crash-recovery orphan-container reaper: loss of the control-plane
process can leave a container behind. The implementation also relies on daemon
defaults for controls such as seccomp, AppArmor/SELinux, rootless mode, and user-
namespace remapping; it does not claim those host capabilities merely because
container configuration verification passed.

The original-test orchestrator removes an execution tree only when the Docker
outcome proves that no owned container was required or that the owned container is
absent. Any executor exception or unverified cleanup instead marks the lease
unusable, renames it within the owner-only runtime root to an unpredictable
quarantine, and retains manager ownership without unlinking inodes a surviving bind
mount may still reference. Its typed in-process error retains the runtime-only lease
needed to retry bounded removal after an independent container-absence decision;
the lease and host path are not persisted. No automatic reaper currently supplies
that absence decision.

The injected `VerificationInvocation` first requires active artefact-root writer authority, then
establishes its durable start before acquisition and
preflights every declared command before network access. It never sends a failed acquisition to the
runner. Instead it persists the host-path-free failed attempt and cleanup disposition under a
run-bound wrapper, then finalizes with `repository_acquisition_failed`. Original-test errors carry
an explicit batch/attempt root kind, so the application layer does not infer evidence shape from
failure prose. A finalizer exception is followed only by one strict reload for the exact intended
terminal record; the opposite finalizer is never attempted. `KeyboardInterrupt`, process death, and
a backward monotonic clock deliberately leave a truthful running start because cancellation/crash
recovery is not implemented. If interruption occurs during acquisition, a partial destination may
also remain without a terminal attempt, cleanup disposition, or run-bound root. Successful
acquisition stores are retained by their external owner; the invocation service has no authority to
recursively delete them.

When cleanup fails while another component error is already being propagated,
`VerificationInvocation` carries the typed secondary kind and any retained execution-workspace lease
or `RetainedControlWorkspaces` release authority only on its runtime outcome or terminal exception.
These objects can contain host paths and service capability and must not be serialized. Durable
lifecycle state therefore still needs host-path-free secondary-cleanup failure evidence, while a
public execution command needs an authorised runtime reaper/retry owner for the retained authority.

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

The implemented run-store manifest is narrower than that final requirement: it is
an identity-bearing root graph, not a complete flat inventory. It revalidates the
typed acquisition, materialisation, export, attempt/batch, execution, and test
records reachable from its original-test root, plus a strictly failed acquisition attempt reachable
from an acquisition-failure root, while retention and a complete
transitive inventory remain unresolved in Q-008.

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
   a bare source store without running repository hooks, filters or install code.
   Workspace Git commands treat that store as read-only, although the host user
   can still write it.
3. Phase 1 selects a trusted prebuilt environment image pinned by digest. A future
   isolated builder may replace this step only after its separate policy is
   accepted and implemented.
4. Separate base and candidate control repositories are created from the verified
   base; the candidate patch is checked and applied without executing repository
   code. A no-follow exporter then creates one fresh `.git`-free tracked-content
   tree per command.
5. The executor starts a non-root, capability-dropped, no-network container with
   a disposable writable execution tree and bounded writable storage.
6. The currently supported direct pytest command is instrumented with a fixed
   JUnit destination, then run under its per-command monotonic deadline while
   size-limited output is collected. Outer phase/run deadlines remain unimplemented.
7. After the command, verified owned-container removal is attempted and daemon
   absence is checked. Only the pre-reserved JUnit file is read through inode,
   no-follow, size, and change validation in this slice.
8. Results include limits, actual exit/timeout/resource state, image digest,
   inspected image/container identity, retained and total stream bytes, artefact
   digests, timing scope, and any unavailable host controls.
9. Disposable workspaces are removed only when container absence is established;
   otherwise they remain unusable under explicit quarantine ownership. Approved
   artefacts follow the retention policy. The base cache is never populated from
   a dirty workspace.

Temporary directories use one unpredictable, owner-only directory per run under a
dedicated PatchProof root. Paths are not shared between concurrent runs. Cleanup
occurs only after handles are closed and container absence is established; a
future startup janitor may remove abandoned directories only after verifying
ownership, identity, and container absence. Cleanup code must not recursively
follow symlinks.

Current directory cleanup is iterative, descriptor-relative, no-follow,
same-device, root-ownership/inode-aware, and bounded by entry and depth limits. A
partial acquisition is first renamed to an unpredictable quarantine when its
identity can be proven. If identity verification, quarantine, entry/depth bounds,
or removal fails, PatchProof may deliberately leave an unusable runtime directory
or quarantine for operator review. A general startup janitor is not implemented.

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
  especially Docker Desktop virtualisation; directory and output polling can
  overshoot their configured limits.
- Trusted host-tool cleanup is process-group scoped. Where `waitid(WNOWAIT)` is
  unavailable, observing normal leader exit requires reaping it before the final
  group signal, leaving a theoretical PID/PGID-reuse race if the group is already
  empty. Descendants that deliberately create a new session also leave this
  primitive's boundary; it therefore remains restricted to trusted tools.
- The acquired bare store is writable by the host user even though the workspace
  command policy treats it as read-only. Same-UID hostile host processes and
  some TOCTOU races remain outside this boundary.
- Docker cleanup covers the active invocation but has no crash orphan reaper, and
  bounded filesystem cleanup can leave quarantined or unusable paths rather than
  deleting an identity it can no longer prove.
- The application service has no outer run/phase deadline, cancellation finalizer,
  successful-acquisition lease/release policy, host-path-free durable
  evidence for secondary cleanup failures, or authorised runtime retry/reaper owner for retained
  resources. It remains an injected internal boundary rather than a generally safe public execution
  command.
- The Docker daemon/runtime feature set is not fully preflighted. Passing an
  effective-container configuration check is not proof of seccomp, LSM, rootless,
  user-namespace, disk-quota, or kernel containment properties.
- Production HTTPS acquisition has fake-runner coverage and real-Git integration
  uses a test-only local provider. No production network acquisition or live
  Docker execution result is claimed by the current test suite.
- Structured pytest JUnit can be influenced by repository-controlled pytest
  extensions and does not independently establish test integrity or patch
  correctness.
- Task command vectors are persisted verbatim. Validation rejects recognizable
  inline credentials and secret-bearing options, but curated inputs still require
  review because opaque secrets cannot be identified perfectly.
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
