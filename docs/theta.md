# Setting Up Theta

Theta is the second server measured with this pipeline. It follows the [Gamma 2 setup](gamma2.md) closely, so this guide records only what differs and why. Its wiring and calibration are in the [hardware guide](hardware.md#theta), and day-to-day use is in the [running guide](running.md#on-theta).

Theta is shared with other groups, which shaped most of the choices below. The setup avoids anything that changes the machine for other users (the time service, the login banner, a reboot) unless the measurements need it.

## The machine

Theta runs Ubuntu 24.04 with two A100 80GB PCIe cards (nvidia-smi indices 0 and 1) and two L40S cards (2 and 3). CUDA orders them differently, so anything that picks a card by index should set `CUDA_DEVICE_ORDER=PCI_BUS_ID`. The DAQ measures A100 0 and both L40S cards; A100 1 is not instrumented.

The NI USB-6341 is passed into a copy of Gamma 2's Windows VM, also called `daqwin`. NI names it `Dev2` on theta, because it is a different physical DAQ from the one the VM first saw.

## How theta differs from Gamma 2

| | Gamma 2 | Theta |
|---|---|---|
| Run folder | `/srv/pai` on its own volume | `/srv/pai` links to `/mnt/storage/pai`, because the root disk is 85% full |
| VM to host login (NVML logger) | `admin` | the `pai` service user, so it does not depend on a person's account |
| Channel map | `configs/default.yaml` | `configs/theta.yaml`, selected by `PAI_CONFIG` |
| Dashboard port | 8000 | 8050 (`PAI_DASHBOARD_PORT`), because other users serve on 8000 and 8001 |
| DAQ passthrough lines | old `-device usb-host,...` form | JSON form (see below) |
| Voltage sensing | resistor dividers | LEM LV20-P voltage transducers |
| Time sync for the VM | chrony serves the VM | not set up; the VM clock follows the host anyway |
| Globus collection | `Gamma2` | `theta-pai` |

## How it was set up

The steps below are in the order they were done, so they can be repeated on the next server.

### 1. Copying the VM

Gamma 2 and theta cannot reach each other directly, so the 243 GB disk image was relayed through a laptop on the SEAS VPN (about 19 MB/s, roughly four hours) and checked with `sha256sum` on both ends. The VM's firmware variables, TPM state and libvirt definition were copied with it. The definition kept the same UUID and network card address, so Windows saw the same hardware and neither asked for a BitLocker recovery key nor set up a new network profile.

On theta, the definition changed in three places. The disk path points at `/mnt/storage/libvirt/daqwin.qcow2`, the install ISOs were removed, and the DAQ passthrough lines were rewritten in JSON. The host side otherwise follows Gamma 2's section 1, with the same udev rule and the same three settings in `/etc/libvirt/qemu.conf`.

### 2. The QEMU passthrough lines

Gamma 2 passes the DAQ in with `-device usb-host,vendorid=0x3923,...`. On theta (QEMU 8.2) that form stops the VM from starting, with "No 'usb-bus' bus found". Newer QEMU creates old-style `-device` options before the JSON ones that libvirt generates, so the DAQ device is created before the USB controller exists. The same two lines in JSON work, and [deploy/theta/daqwin-qemu-commandline.xml](../deploy/theta/daqwin-qemu-commandline.xml) has them. Rebuilding Gamma 2 on a newer Ubuntu will need the same change.

### 3. Host: service user, run folder, Samba, repo

This is Gamma 2's sections 2 and 3, with three differences. The run folder lives on `/mnt/storage/pai`, with `/srv/pai` linking to it. Samba was installed only after checking that theta shared nothing else, because the share settings bind Samba to the VM network. The host's `.env` is [deploy/theta/env.host.example](../deploy/theta/env.host.example).

### 4. VM side

The copied VM already had Python, NI-DAQmx and the repo. Its `.env` gained `PAI_GAMMA_USER=pai` (the host account it logs in to), `PAI_MACHINE=theta` and `PAI_CONFIG=theta.yaml`. The VM's key went into `/opt/pai/.ssh/authorized_keys`, and the 167 Gamma 2 runs left in its spool were deleted, so recovery could never mistake them for theta runs.

Both VMs are set to skip the Windows repair screen after a failed boot (`bcdedit /set {current} recoveryenabled No` and `bootstatuspolicy IgnoreAllFailures`). Gamma 2's VM once sat on that screen for hours with no network, and on a headless VM nobody sees it.

### 5. Archiving

Globus Connect Personal runs as `pai` under a systemd service ([deploy/theta/globusconnectpersonal.service](../deploy/theta/globusconnectpersonal.service)) and shares `/srv/pai` and `/mnt/storage/pai` read-only. The Globus CLI login, the FAS RC session, the holylabs consent and the ten-minute sweep timer are the same as Gamma 2's section 6.

### 6. pai-workloads

The repository is private, so `pai` on theta has a read-only deploy key for it. It is installed in `/opt/pai/pai-workloads/.venv` with the research extras, and `pai-campaign` and `nhpp-load` are on everyone's PATH. The campaign files are still Gamma 2's, so theta needs its own before running a campaign.

### 7. Lab members

Each person is added to the `pai` and `libvirt` groups, and their public key is added to the VM's `C:\ProgramData\ssh\administrators_authorized_keys`, as in [Adding Each Operator](gamma2.md#adding-each-operator). The VM's host key is in `/etc/ssh/ssh_known_hosts`, so nobody gets a first-connection prompt. The group change applies from their next login.

## Open items

- The A100's current sensor does not respond yet; see the [hardware guide](hardware.md#theta).
- apt fails on every run, because `linux-image-6.8.0-149` cannot be configured (the NVIDIA driver does not build for that kernel). Theta runs 6.14, so measurements are unaffected, but the package needs sorting out by theta's administrator.
