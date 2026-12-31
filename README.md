# Rain Bird Local Plugin for Universal Devices eisy (PG3x)

Local LAN control for Rain Bird irrigation controllers (including ARC8) using `pyrainbird`.

## Features
- Automatic zone discovery and status monitoring
- Timed zone watering with manual run-minute countdown (`GV0`)
- Program triggering (`START_PROGRAM` for Programs A–D)
- Immediate post-command status refresh, `STOP_ALL`, rain delay, and rain sensor status

## Configuration Parameters

The plugin automatically pre-populates these custom parameters on startup via `udi_interface.Custom`. Enter your values on the **Configuration** tab in eisy-ui, click **Save Changes**, and restart the plugin.

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `controller_ip` | *(blank)* | Local IP address of your Rain Bird controller |
| `controller_password` | *(blank)* | Local password configured in the Rain Bird app |
| `num_zones` | `8` | Number of irrigation zones on the controller. Default is 8 |

## Notes
- Because the local ARC8 `/stick` firmware does not expose program schedules or remaining runtimes via `get_schedule()`, `Run Minutes` (`GV0`) remains `0` during program-triggered runs and tracks countdowns only for manually started zones.
- Verified on Rain Bird ARC8 (`0813`, firmware `2.12`).

## Disclaimer
Free community hobby project provided as-is without warranty.
