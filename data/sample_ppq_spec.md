# Sigmation Line PPQ Specification & Troubleshooting Reference

## 1. Process Scope
Semi-Automatic Packaging Process for Plastic-Free Packaging (F-Box Forming & Closing, Insert Tray Forming & Closing, SIPP Box Forming & Closing) using hot-melt glue dispensing (Henkel SUPRA 100).

## 2. Validated Process Inputs (PPQ Challenge Conditions)

| Process Input | Nominal Setpoint | Tolerance (+/-) | Validated Operating Window |
| :--- | :--- | :--- | :--- |
| **Pressure** | 3.5 bar | ±0.5 bar | **3.0 – 4.0 bar** |
| **Tank Temperature** | 160°C | ±5°C | **155°C – 165°C** |
| **Hose Temperature** | 165°C | ±5°C | **160°C – 170°C** |
| **Nozzle Temperature** | 170°C | ±5°C | **165°C – 175°C** |
| **Holding Time** | 0.8 s | — | **0.2 s – 1.5 s** |

### Fixed Machine Parameters
* **Conveyor Speed:** 900 (fixed)
* **Nozzle Size:** 0.4 mm (fixed)

## 3. Process Outputs & Acceptance Criteria (SEV5, c = 0)
* **Glue Dispense Quality:** Visual inspection (n = 32, 0 failures allowed; check bead continuity, position, and no glue leakage).
* **Fiber Tear Test:** **> 80%** fiber tear on bonded flaps using standard ruler (n = 32, 0 failures allowed).
* **Box Form Quality:** Filler Gauge & Visual inspection (n = 299, 0 failures allowed; check flap folding, alignment, and closing).

## 4. Troubleshooting Guide (Hot-Melt Glue Dispensing & Box Forming)

### A. Weak Bond / Fiber Tear Test < 80%
1. **Temperature too low (Tank < 155°C, Hose < 160°C, or Nozzle < 165°C):** Glue viscosity is too high and fails to wet carton fibers. Restore setpoints to 160°C / 165°C / 170°C.
2. **Pressure too low (< 3.0 bar):** Insufficient glue volume dispensed. Check pneumatic regulator and restore to 3.5 bar.
3. **Partial nozzle clog (0.4 mm nozzle):** Perform Lockout/Tagout and thermal-safe cleaning or replace 0.4 mm nozzle tip.
4. **Compression / flap closing misalignment:** Check box forming guides and compression pads with filler gauge.

### B. Glue Leakage, Stringing, or Splatters
1. **Nozzle or Hose Temperature too high (Nozzle > 175°C, Hose > 170°C):** Low viscosity causes dripping and stringing. Lower back to 170°C / 165°C.
2. **Pressure too high (> 4.0 bar):** Excess glue squeezed out during box closing. Lower pressure to 3.5 bar.
3. **Worn nozzle valve / module seal:** Inspect dispensing module for weeping between shots.

### C. Box Form / Closing Quality Defect (Skewed Flap, Gap, Crushed Corner)
1. **Forming guide / magazine alignment drift:** Verify box blank loading and guide rail spacing with filler gauge.
2. **Glue bead placement offset:** Run unformed box dispense check (bypass forming per PPQ protocol) to verify bead position before flaps fold.
