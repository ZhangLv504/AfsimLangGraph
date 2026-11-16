# blocks/ — Reusable AFSIM Code Blocks

These are extracted, verified AFSIM definition blocks from official demos.
Copy-paste the content you need into your project files.

## Index

### Launchers
| File | What it contains |
|------|-----------------|
| launcher_ballistic.txt | Ballistic missile launcher (SRBM/MRBM types) |
| launcher_sam.txt | SAM launcher with radar + weapon + processors |
| launcher_tbm.txt | TBM launcher types 1-3 |

### Missiles
| File | What it contains |
|------|-----------------|
| missile_ballistic.txt | SRBM/MRBM full stack: aero, mover, guidance phases, LC |
| missile_sam.txt | SAM missile: aero + 4-stage guided mover + weapon |
| missile_tbm.txt | TBM missiles with single/dual stage |
| missile_seekers.txt | Missile seeker radar sensors |
| weapon_aam_ir.txt | Air-to-air IR missile (~9 km, launched from fighter) |

### Sensors
| File | What it contains |
|------|-----------------|
| sensor_bistatic.txt | Bistatic radar with jamming variants |
| sensor_clutter.txt | Clutter model generation |
| sensor_coherent.txt | Coherent sensor processor |
| sensor_composite.txt | Composite sensor fusion |
| sensor_eoir.txt | EO/IR sensor |
| sensor_esm.txt | ESM passive RF sensor |
| sensor_jamming.txt | Jamming effects |
| sensor_nav.txt | Navigation radar |
| sensor_radar_ew.txt | EW radar with jamming |
| sensor_sar.txt | SAR sensor |
| sensor_spin_scheduler.txt | Spin scheduler demo |
| radar_sam.txt | SAM fire control radar |
| radar_tracker.txt | Generic tracker radar |

### EW & CNI
| File | What it contains |
|------|-----------------|
| ew_rf_jammer.txt | RF noise jammer: WSF_RF_JAMMER + StartJamming, verified J/S 65 dB |
| comm_network_track.txt | Datalink track sharing: COMM_TRANSCEIVER + group + report_to_group |

### Platforms
| File | What it contains |
|------|-----------------|
| platform_air_target.txt | Simple air target (WSF_AIR_MOVER) |
| platform_ground_target.txt | Simple ground target |
| platform_naval_ship.txt | Naval ship with SAM/ASM/SSM |
| platform_fighter_interceptor.txt | Fighter with radar + AAM + timed launch script |
| platform_types.txt | General platform_type syntax |

### Processors
| File | What it contains |
|------|-----------------|
| processor_definitions.txt | General processor syntax |
| processor_launch.txt | Launch timing script (fixed/random) |
| tactics_sam.txt | SAM engagement state machine |
| tactics_naval_sam.txt | Naval SAM engagement logic |
| tactics_naval_asm.txt | Naval ASM engagement logic |
| tactics_naval_ssm.txt | Naval SSM engagement logic |

### Signatures & Antennas
| File | What it contains |
|------|-----------------|
| signatures_shared.txt | Shared IR/optical/radar signatures, datalink, filter |
| signatures_optical.txt | Optical signature definitions |
| signatures_radar.txt | Radar signature definitions |
| antenna_patterns.txt | Antenna pattern templates |

### Multiresolution Demos
| File | What it contains |
|------|-----------------|
| multires_comm.txt | Communication components |
| multires_fuel.txt | Fuel system |
| multires_mover.txt | Mover types |
| multires_processor.txt | Processor types |
| multires_sensor.txt | Sensor types |

### Weapons
| File | What it contains |
|------|-----------------|
| weapon_aam.txt | Air-to-air missile (active radar) |

### LEO Satellite Communication
> Removed. The custom LEO constellation is archived at `backup/leo_custom_2026-11-15/`; see `备份.md` for restore steps.