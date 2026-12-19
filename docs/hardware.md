# Wiring, Calibration, and the GPU Map

Each measured server has its own wiring, calibration and GPU order, recorded
below. Gamma 2's settings are in `configs/default.yaml`; theta's are in
`configs/theta.yaml`.

## Gamma 2

Gamma 2 measures four GPUs, with a voltage tap and a current shunt for each
card. The shunts are on the 8-pin power cables, so these measurements exclude
the power supplied through the PCIe slot. Keep that limitation in mind when
comparing the results with `nvidia-smi`.

### Settings for the Current Wiring

The values below are recorded in `configs/default.yaml`. Leave them as they
are unless the wiring or calibration changes. The older single-GPU setup is
kept under `legacy/` for reference.

- One interleaved V/I channel pair per GPU on `Dev1`, `RSE`, −0.5…3.5 V:
  `ai0/ai1` (GPU1), `ai2/ai3` (GPU2), `ai4/ai5` (GPU3), `ai6/ai7` (GPU4)
- Per-GPU calibrated voltage divider ratios (12.18 V reference): `4.7411`,
  `4.6119`, `4.6119`, `4.6067`
- Shared 0.08 Ω shunt → current scale `12.5`. Each shunt sits in the GPU's
  ground return (`AI GND` on the supply side, `ai<n>` on the load side, so the
  input reads the shunt drop, not the 12 V rail). On gamma2 all four are
  wired the same way round (`current_sign: 1`); a shunt wired the other way
  reads negative under load and gets `current_sign: -1`.
- `nvidia-smi` index ↔ DAQ label on gamma2 (confirmed by loading one card at
  a time): index 0 = GPU1, 1 = GPU2, 2 = GPU3, 3 = GPU4, i.e. `gpu<N>` columns
  pair with `nvml/nvml.csv` index `N-1`. Re-check after any reseating or
  rewiring, since both orders can change. Under a full load each channel
  reads ~250-270 W against nvidia-smi's 280 W cap: the shunts are on the
  8-pin cables, so the ~30 W that comes through the PCIe slot is not
  measured.
- Sample rate `10000` Hz, power moving average `10` samples, CSV chunk
  rotation every `60` s
- CSV columns: `time_s`, then `gpuN_voltage_v / gpuN_current_a / gpuN_power_w`
  per GPU, then `total_power_w`


## Theta

Theta measures three of its four cards. Voltage is measured with LEM LV20-P
voltage transducers powered from a ±15 V supply, and current with a separate
sensor board, both wired by Bin. As on Gamma 2, the sensors sit on the
auxiliary power cables, so power drawn through the PCIe slot is not measured.

The channel map was found by loading one card at a time and watching which
channels moved (run `theta_wiring_20261217_102418`), rather than assuming the
legacy numbering.

| Label | Card (nvidia-smi index) | Voltage | Current | Notes |
|---|---|---|---|---|
| GPU1 | A100, 0 | `ai0` | `ai1` | The voltage reads negative, so its scale is negative. The current does not respond yet. |
| GPU2 | L40S, 2 | `ai4` | `ai5` | |
| GPU3 | L40S, 3 | `ai6` | `ai3` | The current is on `ai3`, not `ai7` |

`ai2` and `ai7` are not connected. An unconnected input on this DAQ reads
whatever the previous channel read, which is how they were spotted. The same
map, keyed by nvidia-smi index, is in `/srv/pai/research/gpu-map.json` for
`tools/burn_report.py`.

The voltage scale is `4.600`, from Bin's bench calibration of an LV20-P
(5.092 V in, 1.107 V out on a Fluke meter). With the board's 1500 Ω input and
150 Ω measuring resistors and the transducer's roughly 250 Ω primary coil,
theory gives 1750 / (2.5 × 150) = 4.667. The measured value is used because
it includes the real coil resistance, and the worst-case error is about 1.5%.
The coil's resistance changes by about 0.06% per °C as the transducer warms.

The current scale is Gamma 2's `12.5` A/V, and it agrees with NVML. In run
`theta_verify_20261217_105043`, a 314 W step on an L40S appeared as about
24 A at 12.6 V on the DAQ, and DAQ power stayed 3 to 16 W below NVML, roughly
what the PCIe slot supplies.

Two things are not settled yet.

- The A100's current input (`ai1`) dips by about 0.04 V under every card's
  load, not only the A100's, so GPU1 power is not usable. Its negative value
  is also added into `total_power_w`, so measure `2,3` until the wiring is
  checked.
- During one run, all three voltage channels rose from about 12.3 V to
  12.7 V together and came back down. That is too large for the transducers
  warming up, so it is probably the server's 12 V supply itself.
