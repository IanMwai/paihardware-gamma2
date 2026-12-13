# Revisions for the next commit

Started 16 November 2026, while `gamma2-research` was still collecting. Nothing here goes into `/opt/pai` until the suite finishes: the deployed research campaign fingerprints every `.py` file in both repos, so any code change on gamma2 makes it redo finished runs (see item 8).

Repo tags: **[hw]** paihardware-gamma2, **[gamma]** paihardware (lab PC 3.102), **[wl]** pai-workloads, **[ops]** gamma2 administration (no commit).

## Status, 4 December

Items 1–13 are implemented in the working copies of all three repos and not committed. Tests: paihardware-gamma2 193 passed (1 skipped), paihardware 112 passed, pai-workloads 93 passed. Each item below ends with what was done. Still open: the [ops] list, the four-server calibration on gamma2, and a GPU-backed smoke run of the new code before the next campaign.

Deploying to gamma2: pull both repos into `/opt/pai`, `pip install -e .` in each (the `pai` entry point changed), rerun `setup-shared.sh` for the login banner, and add `PAI_GLOBUS_CLI_PREFIX=sudo -u pai -H` to the host `.env`. Resuming `gamma2-research` afterwards needs `--trust-previous` once (item 8).

## Agreed

### 1. Globus messages name the real fix [hw]

Every push failure currently says "run: globus login" (`globus_push.py` lines 52, 53, 66 and 130). In practice the login tokens last indefinitely, and what expires every few weeks is the FAS RC session, which needs `globus session update globus.rc.fas.harvard.edu`. The push code should tell the cases apart from the Globus error (session required for the `globus.rc.fas.harvard.edu` domain, consent required, or no credentials at all) and print the exact command, including the `sudo -u pai -H` prefix and `--no-local-server` on gamma2. This alone would have turned the 13–16 November backlog into a two-minute fix.

*Done [hw][gamma].* `globus_push.explain_cli_error` classifies the CLI's error (session, consent, login, credentials, network) and prefers the command Globus itself prints. Hints use `PAI_GLOBUS_CLI_PREFIX` and `PAI_GLOBUS_SESSION_DOMAIN` from `.env` and add `--no-local-server`. `GlobusUnavailable` carries a `kind`.

### 2. A shorter `pai runs list` [hw]

The list now has ~150 entries, and it is sorted by manifest modification time (`_list_runs`, `cli.py` line 84), so every archive status update reshuffles old runs to the top. Changes:

- Sort by the timestamp in the run id, newest first.
- Default view: one summary line with counts per state, then the runs that need attention (in progress, errored, push failed), then the 15 most recent, then "… 132 more: `pai runs list --all`".
- Filters: `--all`, `--state errored|pending|archived|test`, `--since 2026-11-13`, `--match research_v1`.
- `pai runs summary`, one line per name prefix, e.g. `g2_research_v1  107 runs  29 archived  78 transfer pending`. That is how campaigns are actually tracked.

*Done [hw][gamma]* in `runs_view.py`, with `--all`, `--state`, `--since`, `--match`, `--limit` and `summary --parts`. The `BrokenPipeError` from item 9 is handled in the new `entry()` console script.

### 3. Warn before starting over an active measurement [hw][wl][ops]

On 15 November a test run started from `admin` at 19:49 collided with `checkpoint_300s_s41`, and another started at 20:06 took the DAQ a minute before `four_synchronized_s41`, which errored and stopped the suite. Nothing warned the person starting them. Three layers, each catching people the previous one misses:

- **`pai hardware` refuses to start while something holds the DAQ.** A lock file under `/srv/pai/output/.pai/` records the run id, operator, start time and campaign, and `pai hardware` checks both the lock and the VM supervisor for an active session. The refusal names the run, who started it and when. `pai status` prints the same information on demand.
- **Campaigns hold a reservation for their whole duration, cooldowns included.** The 20:02 run started *between* two research runs, so a per-run lock alone would not have stopped it. `pai-campaign` writes a reservation with its expected end time, and `pai hardware` refuses during it unless given `--during-campaign` (for deliberate, coordinated tests).
- **A login banner reaches people who never use `pai`.** `/etc/profile.d/pai-status.sh` prints the active run or campaign, its GPUs and expected end at every login. Someone about to run a raw Python script on GPU2 then knows they would be loading a GPU that is being measured.

What the hardware already does on its own: NI-DAQmx lets only one analog-input task own the USB-6341 at a time, so a second acquisition is refused (error -50103, "resource is reserved") rather than mixing data. That protects the data but fails late and blindly: whichever run asks second loses, even when it is the 12th hour of a campaign. The lock above moves that refusal to the start and always against the newcomer. The GPUs offer no such protection. They run in Default compute mode, which accepts any number of CUDA processes and time-slices them, and NVML is read-only telemetry that any number of processes can query. A Python script started on a measured GPU therefore runs silently and adds its power to the measurement, which is why the banner and the detection below matter.

For those raw-script cases the measurement should also detect contamination after the fact: the NVML logger already polls each GPU, so it can record compute processes on the measured GPUs and write any foreign PID into the manifest (`gpu_contention`), which the dataset index can exclude or flag. Exclusive compute mode (`nvidia-smi -c EXCLUSIVE_PROCESS`) during a campaign would block other processes outright, but it would also break any workload that opens several processes per GPU, so it needs testing against the mixed-service run before adopting it.

*Done [hw][gamma][wl], with exclusive compute mode not adopted.*
- `activity.py`: `active_run.json` (held by `pai hardware`, exit status 3 on refusal, dead holders ignored), `reservation.json` (`pai reserve set|clear`, lapses at its end time or when the campaign process dies), `pai status`. The state folder is `/srv/pai/output/.pai` on gamma2 and `C:\ProgramData\pai` on the lab PC.
- `pai-campaign` reserves for its whole length, refreshes before each run, passes `PAI_RESERVATION_TOKEN` to its runs and clears it at the end.
- `deploy/gamma2/host/pai-status.sh` → `/etc/profile.d` runs `pai status --banner`, which stays silent when idle.
- Contamination: the NVML logger also polls `nvidia-smi --query-compute-apps` every 2 s (`nvml/compute_apps.csv`), summarised as `nvml.gpu_processes` in the manifest. The field is named `gpu_processes`, not `gpu_contention`: it lists every process, and deciding which ones are foreign is left to the index or the analysis.
- Not done: checking the VM supervisor for an active session as a second signal. The lock already covers every run started through `pai`.

## Found during this campaign

### 4. Failed archive pushes must be visible [hw]

The sweep failed every 10 minutes for three days and only the journal knew. `pai-archive-sweep.service` gets an `OnFailure=` unit that writes the reason and the first failure time into `/etc/motd` (cleared on the next success), and `pai runs list` shows the same line above the summary ("Globus pushes failing since 13 Nov 22:12: session expired; run …").

*Done differently [hw][gamma].* No `OnFailure=` unit and no motd editing. `push-ready` writes `archive_health.json` (reason, fix, first failure, last success), which `pai runs list|summary`, `pai status` and the login banner print. The sweep also refreshes pending transfers, stops after the first authentication failure, and records success. The lab PC gets `pai archive push-ready` (new there) and `deploy/windows/register-push-task.ps1`, a per-user scheduled task that runs every 30 minutes; `-SetupStateFolder` creates `C:\ProgramData\pai` writable by all users.

### 5. Spool pruning gets its own timeout [hw]

`vm.control` gives every supervisor action 12 s (`vm.py` line 104). Pruning re-hashes every chunk on both sides, which takes minutes for a one-hour run, so on 26 October it timed out after `train_b128_s17` and stopped the suite. Pruning should run with a long timeout, or start in the VM and be polled for completion, and `pai runs prune-spool --all` should prune every verified run in one pass, skipping the pre-supervisor runs (the ramp series) with a note instead of an error.

*Done [hw].* `vm.control(..., timeout=)`; prune uses 1800 s. `pai runs prune-spool --all` skips runs without `supervision` and prints a count.

### 6. A failed cleanup is a warning, not a stop [wl]

`campaign.py` breaks out of the whole campaign when `reclaim_spools` raises. Cleanup is housekeeping: the data is already verified on holylabs and complete on gamma2. It should warn, retry in the next cooldown, and stop only if the spool's free space is below the next run's estimate (the supervisor already checks this). With that in place, `reclaim_verified_spool` goes back to `true` in `gamma2-research.yaml`; it is `false` for the rest of this suite.

*Done [wl].* The code moved to `housekeeping.py`. Each run is tried on its own, all failures are reported together, the campaign warns and retries before the next run, and the subprocess timeout is 2000 s, above the VM's 1800 s. The repo's `gamma2-research.yaml` already has `true`. Check the deployed copy on gamma2.

### 7. Documentation [hw]

- The VM's SSH shell is PowerShell. From bash, wrap remote commands in single quotes, chain with `;` rather than `&&`, and never put a backtick inside double quotes.
- The spool is `P:\pai-spool` (`PAI_VM_SPOOL_ROOT` in the VM's `.env`), not C:. Growing it: shut the VM down from inside (`shutdown /s /t 0`; `virsh shutdown` is ignored while someone is logged in), `qemu-img resize` the image, then `Resize-Partition -DriveLetter P`. The disk was grown by 300 GB on 16 November.
- The Globus session needs `session update` every few weeks; say so in `docs/archiving.md`, with the command.
- Keep git clones out of iCloud-synced folders (`~/Desktop` on the new Mac): cloud-only `.git` files make every git command fail.

*Done [hw][gamma][wl].* gamma2: `running.md` (one run at a time, status, reservations, runs list and summary), `archiving.md` (session cadence, push-ready, the failing-sweep line, `runs clean`, `prune-spool --all`), `dataset.md` (partial runs, `pai dataset index`, `software`, `gpu_processes`), `gamma2.md` (new Administration section: accounts, banner, PowerShell quoting, P: spool and how to grow it, driver hold, a vCPU pinning placeholder), `troubleshooting.md`, `setup.md` (iCloud), and the README command table. Lab PC: README, archiving, collecting-data, troubleshooting, data-and-hardware. pai-workloads: README, `gamma2-research.md`, new `azure4.md`.

### 8. Narrow the research fingerprint [wl]

`research.fingerprint` hashes every `.py` in both packages, so a one-line fix anywhere invalidates every finished run's resume entry. That kept this suite from receiving the timeout fix in item 5. **Decided (16 Nov): narrow the hash** to the modules that change what is measured or what the workload does: acquisition, processing, the DAQ and NVML readers, the acquisition config, and the actor and load-generator code. CLI, archiving, listing, cleanup and messaging code stay out of it. Each run's manifest still records the full code version (git commit of both repos), so provenance is not lost, only resume is no longer blocked by unrelated fixes.

*Done [wl][hw][gamma].*
- `pai_workloads/provenance.py` (fingerprint v2) hashes `acquisition, chunks, config, daq, logging_writer, processing, remote` from the pipeline and `burn, nhpp_load, research, research_assets, research_tasks, traces` from pai-workloads.
- `reclaim_spools` moved out of `research.py`, into the unhashed `housekeeping.py`.
- Manifests gain `software` (`pipeline_commit`, `pipeline_dirty`, `pipeline_version`, `workload_version`); `pai-campaign` exports `PAI_WORKLOAD_VERSION`.
- Records written with the old fingerprint have no `fingerprint_version`, so `pai-campaign run --trust-previous` accepts their successes once after upgrading.

### 9. Test-run housekeeping [hw]

There are 20+ local test runs from late October onward. `pai runs clean --tests --older-than 14d` should list them and delete only with `--yes`. Errored runs that have a successful rerun of the same name (`g2_layers_20261111_195137`) belong in the same sweep.

`pai runs list | head` also prints a `BrokenPipeError` traceback when `head` closes the pipe; handle `SIGPIPE`/`BrokenPipeError` quietly in the CLI entry point.

*Done [hw][gamma].* `pai runs clean [--tests] [--errored] [--older-than DAYS] [--yes]` lists by default and deletes only with `--yes`. It never touches archived, pending, partial or in-progress runs. Errored runs that have a successful rerun are covered only when they are near-empty; longer ones become partial (item 10).

### 10. What happens to errored runs [hw]

Errored runs are not all alike, so they should not all be kept or all be deleted. Data written before an error is valid up to the error: an overrun or a refused DAQ stops acquisition, it does not corrupt the chunks already closed. The policy:

- **Under 5 minutes or 5% of the planned length of data** (a refused start, a collision, a crash during setup): useless, deleted automatically by `pai runs clean` after a 7-day grace period, with the error kept in the cleanup log.
- **Anything longer:** kept, archived like a normal run, and labelled `run_kind: partial` with `valid_until` (the timestamp of the last good sample) and the error. The dataset index leaves partial runs out of the main table and lists them in a separate `partial.csv`.

Partial runs earn their space in one specific way. A rerun with the same seed replays exactly the same requests, so the first 12 hours of a failed 15-hour run and the first 12 hours of its successful rerun are the same input measured on different days. That is a direct repeatability check, the only one the dataset gets for the long runs, which run on a single seed. Storage is cheap by comparison (about 0.6 GB per GPU-hour).

Current cases: `four_synchronized_s41_20261115_200721` and the `g2_kernels` runs were refused or collided within seconds, so they fall in the first group; check `duration_s` in their manifests to confirm.

*Done [hw][gamma].* `push-ready` triages errored and interrupted archive runs: under 300 s, or under 5% of the planned length, they stay local for `runs clean --errored` (7-day grace). Longer runs become `run_kind: partial` with `partial.{recorded_seconds, valid_until, original_status, error, planned_seconds}` and are pushed (`push_run` accepts partial runs). The recorded length comes from the chunk names, and `valid_until` is the end of the last closed chunk.

### 11. Dataset index [hw]

`pai dataset index`, building `gpu_power_dataset/v0.1/index.csv` from the manifests in the archive, is next once the suite finishes. Its exclusion list starts with `g2_replay_qwen7b_azure2024_code_d1_24h_20261019_094253` (replayed at Azure fleet rate against one GPU, so the server was saturated throughout), partial runs (item 10, listed separately), and any run with `gpu_contention` (item 3).

*Done [hw][gamma].* `pai dataset index ROOT --out DIR [--exclusions FILE]` reads only the manifests and writes `index.csv`, `partial.csv` and `excluded.csv`. The exclusions live in `configs/dataset-exclusions.yaml`, which starts with the Azure fleet-rate run. Contamination is not excluded automatically: `gpu_process_names` and `n_gpu_processes` are index columns to review before a release.

### 12. Azure traces on all four GPUs [wl]

The two Azure 6-hour windows were held out of the current suite: replayed at their recorded rate (conversation 65 requests/s average, 83 peak; code 16 average, 24 peak) they overload one GPU at 4 requests in flight, the queue never drains, the 120 s drain deadline fails the run, and `stop_on_failure` ends the campaign. The power trace would also be flat saturation rather than the traffic's shape.

Serving them across all four cards is both closer to real deployment and within reach. Estimated capacity: roughly 4x a single card at the same concurrency, more with larger vLLM batches. The code trace should then fit at its full rate; the conversation trace still needs a rate scale, but around 0.3–0.5 rather than a few percent. Two ways to split the traffic:

- One vLLM server with `--data-parallel-size 4` (a model copy per card behind one URL; no change to `nhpp-load`). Needs a test on the Titan RTXs with the installed vLLM first.
- Four servers on ports 8001–8004, with `nhpp-load --url` accepting several URLs and spreading requests across them, and campaign support for starting a server set.

**Decided (4 Dec): four servers.** The client chooses the card for each request and records it in the request log, so every request can be matched to the power trace of the GPU that served it. vLLM's internal data-parallel routing does not reliably report which card did the work. Run both traces this way: code at scale 1, conversation at the largest scale the four cards can serve (set by a four-server calibration run).

Tensor parallelism is the wrong tool: the model fits on one card and there is no NVLink. Measure new capacity with the calibration step before fixing the rate scales, and record `max_inflight`, the server layout and the scale in `meta.json`. Runs: `azure_code_busy6h_4gpu` at scale 1 and `azure_conv_busy6h_4gpu` at the largest scale that fits, measured on all four DAQ channels.

*Done [wl], calibration not yet run.*
- `nhpp-load` accepts repeated `--url`. `--routing least-loaded|round-robin` picks the server, `--max-inflight` applies per server, and each request logs `server` and `server_url`, with per-server counts in the summary.
- `meta.json` adds `server_urls`, `n_servers`, `routing`, `max_inflight_per_server`, `max_inflight_total` and `server_layout`.
- Campaign servers accept `instances: N` with `gpu_indices`, `base_port`, `{port}` and `{gpu}`. The instances start together, each pinned to its own GPU UUID, and `{server.url_flags}` passes the URLs to the workload.
- `campaigns/gamma2-azure4.yaml` has a `calibrate` stage (1 h test runs: code at 1.0, conversation at 0.3, 0.4 and 0.5) and a `collect` stage (`g2_azure4_v1_code_busy6h_d1`, and `g2_azure4_v1_conv_busy6h_d1` with a placeholder scale of 0.4 to set after calibration). The procedure is in `docs/azure4.md`.

### 13. Total power trace on the dashboard [hw, and paihardware for gamma]

Both dashboards show the aggregate only as numbers: the Power panel's big number (sum of visible GPUs), a "Total" stat row, and the header's window/run average, peak and energy. Add the total as a trace: a separate **Total power** panel under the per-GPU panels (hideable, remembered like the other display settings), because four cards reach ~1,100 W against ~280 W per card and a shared axis would flatten the per-GPU traces. It sums the visible GPUs, like the existing Total row, and is labelled as auxiliary-cable power, since the shunts exclude the PCIe slot share. The dashboard code is the same in both repos, so the change applies to gamma (3.102) and gamma2 alike.

*Done [hw][gamma].* A **Σ Total** button and a Total Power panel (sum of visible GPUs, own autoscaling axis, remembered in localStorage) show Avg, Peak and the number of GPUs. The over-limit warning is now per GPU. This also fixed an existing bug: `Math.min(...array)` / `Math.max(...array)` overflowed the stack on long replays (~100k samples) and blanked panels. Both were replaced with loops, and screenshots confirm every panel renders.

## Administration, no commit [ops]

- Give each coworker their own account (`setup-shared.sh --users <name>`) instead of the shared `admin`. Operator attribution then means something, and the item 3 banner and refusals reach a person.
- Ask FAS RC (rchelp@rc.fas.harvard.edu) whether a guest collection on `/n/holylabs/lexie_lab/Lab/gpu_power_logs` with a Globus client app is allowed. That removes the session renewal from item 1 entirely.
- Until item 3 is deployed, post a notice to the group and in `/etc/motd` whenever a campaign is collecting.
- Hold the NVIDIA driver packages (`sudo apt-mark hold $(dpkg -l | awk '/^ii/ && /nvidia/ {print $2}')`). On 4 December automatic updates installed driver 595.112 under a running 595.91.07 module, so NVML failed with "Driver/library version mismatch" until a reboot. Mid-campaign, that would break NVML logging and the vLLM servers. Update the driver only between campaigns: unhold, upgrade, reboot, check `nvidia-smi` and `pai devices`, hold again. Record this in `docs/gamma2.md`.
- Confirm whether the VM's vCPUs are pinned away from the workload cores (`virsh vcpuinfo daqwin`), and record the answer in `docs/gamma2.md` either way.
