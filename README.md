# Data Collection Workflow for Gamma 2

This workflow adapts [paihardware](https://github.com/IanMwai/paihardware)
to Gamma 2. It does the same job, measuring GPU power, with a different set of
cards and a different hardware setup. Gamma 2 has four TITAN RTX GPUs. An NI
USB-6341 measures their power at 10 kHz through voltage taps and shunts, while
`nvidia-smi` records what the cards are doing over the same period.

Acquisition runs inside a Windows virtual machine (VM) on the server. You
start it from the Linux shell with `pai`. The VM writes compressed CSV files
to the Linux server, and Globus transfers completed runs to the lab's FASRC
holylabs storage. These runs will form an open dataset of GPU power profiles.

## Before You Start

You need an account on Gamma 2 and an FASRC account in the lab's group to
read the archived data. Reach out to Ian or Raja for a Gamma 2 account. Your
Gamma 2 account also needs membership in the `pai` and `libvirt` groups,
and its own SSH key authorized in the Windows VM. This is a one-time setup
for **each Linux user**. Being able to SSH into Gamma 2 does not automatically
give you access from Gamma 2 to the VM.

You keep using your own Linux account, such as `ian`. The commands connect
to the shared Windows acquisition account (`PAI_VM_USER`, currently shown as
`daqvnc1` in this guide), using your own SSH key. The VM checks that key;
it does not grant access based on `ian@10.243.84.164` or the key's comment.
Follow [Adding Each Operator](docs/gamma2.md#adding-each-operator) before
your first measurement. You do not need to switch to Linux `admin`.

The shared setup script can add other users' keys only when the person
running it already has working SSH access to the VM. If your own key is not
yet authorized, use the [RDP bootstrap steps](docs/gamma2.md#first-key-or-repair-through-rdp)
first. A message saying you were added to groups does not confirm VM access.

## Check That the System Works

SSH into Gamma 2 from your own computer:

```bash
ssh username@10.243.84.164
```

Then check that the DAQ responds and record a short idle run:

```bash
pai devices
pai hardware --name g2_idle_1m --test -- sleep 60
pai runs list
```

`pai devices` should show `Dev1` (USB-6341). The second command records one
minute, then stops. Because it uses `--test`, the run stays local and is not
archived. Its folder is under `/srv/pai/output/test/`. Check the run folder
for power files, `manifest.json`, and the `nvml/` telemetry files. If anything
is missing, start with [Troubleshooting](docs/troubleshooting.md).

## Collect a Run

For a ten-minute idle measurement that will be archived:

```bash
pai hardware --name g2_idle_10m -- sleep 600
```

To measure a workload, put its command after `--`. Acquisition stops when
that command finishes. For example, if an inference server is already
running on port 8001:

```bash
pai hardware --name g2_nhpp_qwen7b_sin_1h -- nhpp-load --url http://127.0.0.1:8001/v1 \
    --model Qwen/Qwen2.5-7B-Instruct --hours 1
```

The workload tools come from [pai-workloads](https://github.com/IanMwai/pai-workloads).
To stop early, press `Ctrl+C`, or run `pai stop latest` in another shell.
Allow about 10–20 seconds for the VM to stop, collect the telemetry, and
finish the manifest.

Normal runs go to `/srv/pai/output/<name>_<timestamp>/`. The archive timer
checks for completed runs every ten minutes; the transfer can take longer.
Use `pai archive status latest` to check whether a run has reached holylabs.
You do not need your own Globus login to use the configured archive timer.

## Commands You Will Regularly Use

| Command | When to Use It |
| --- | --- |
| `pai` | Open the interactive menu if you do not remember a command. |
| `pai devices` | Check that the VM can see the DAQ. |
| `pai hardware --name NAME [--test] [-- CMD ...]` | Start a measurement, optionally around a workload. |
| `pai stop latest` / `pai stop NAME` | Stop a run from another shell. |
| `pai status` | See whether someone is measuring before you start (also shown at login). |
| `pai runs list` / `pai runs summary` | Recent runs and what needs a look; one line per campaign. `--all`, `--state`, `--match` for more. |
| `pai archive status latest` | Check the Globus transfer and verification status. |
| `pai archive push-ready` | Retry runs waiting to be archived. The timer also does this. |
| `pai fetch NAME` | Retry collecting a run's NVML files. |
| `pai runs delete NAME` / `pai runs clean --tests` | Remove a test run; list (then `--yes` to delete) old test and near-empty errored runs. |
| `pai dataset index ARCHIVE --out DIR` | Build `index.csv` / `partial.csv` / `excluded.csv` from archived manifests. |
| `pai dashboard latest [--replay]` | View a run live or replay it, if you need the dashboard. |
| `vllm serve <model> --dtype half --max-model-len 4096 --port 8001` | Start an inference server. Port 8000 is reserved for the dashboard. |

Use names that explain the experiment, such as `g2_nhpp_qwen7b_sin_24h`:
`<machine>_<workload>_<model>_<profile>[_<length>]`, in lower case without
spaces. The timestamp is added for you. A 24-hour run at 10 kHz takes roughly
30–50 GB, even with compression, so check available disk space before a long run.

## Viewing and Analyzing the Data

For routine analysis, let the run finish and archive, then download it through
Globus and decompress the `.csv.gz` files. Keep the archived copy unchanged.
The [archive guide](docs/archiving.md) explains access, and the
[dataset guide](docs/dataset.md) describes the files and their limitations.

The live dashboard is optional. An SSH session has no graphical browser, so
viewing plots requires a browser on your computer with access to the server,
or a remote desktop session. The configured host dashboard is at
[http://gamma2:8000/](http://gamma2:8000/); see the
[viewing instructions](docs/running.md#view-dashboard) for tunneling and VM access.

For the usual collection workflow, I recommend working from archived runs.
It avoids the extra setup, and lets you check the DAQ, NVML, and workload
timestamps together before analysis. If the VM has paused or restarted,
check its clock before starting another measurement.

## More Detailed Instructions

- [Running measurements](docs/running.md): GPU selection, workload logs, dashboard controls, and test runs.
- [Archiving and access](docs/archiving.md): FASRC, Globus, transfer status, and local cleanup.
- [Dataset files](docs/dataset.md): manifests, workload metadata, naming, and planned releases.
- [Hardware](docs/hardware.md): wiring, calibration, and the GPU index map for each server.
- [How the workflow works](docs/overview.md): where each part runs and how files move.
- [Gamma 2 setup](docs/gamma2.md): rebuilding the VM, shared storage, and lab access.
- [Theta setup](docs/theta.md): how theta differs from Gamma 2 and how it was built.
- [Lab PC setup](docs/setup.md): the Windows setup this deployment builds on.
- [Troubleshooting](docs/troubleshooting.md): what to check when a command fails.

## Supervised runs and recovery

Gamma 2 now uses a Windows-local supervisor and spool, bounded shutdown, and
verified export. Update both machines before using it. See
[supervised runs](docs/supervised-runs.md) for disk requirements, stop/recovery
commands, and the short validation sequence before retrying three hours.
