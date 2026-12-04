# Health Monitor

This is a fresh code-only project. Historical systems are archived import sources,
not an application to revive. Read README.md and DESIGN.md before implementation.

- Store all real data only on the NAS under `N:\Health` (agent box:
  `/mnt/nas/Health`). Access the NAS through WSL SSH to the agent box.
- Never put real records, source reports, databases, images, derived reports,
  credentials or personal handovers in this code project, GitHub, or another
  remote service. This rule includes private repositories and temporary files.
- The user has authorised ordinary-file NAS backup copies on specifically
  inspected local USB backup disks managed by the cluster backup service. This
  backup-only exception preserves private access; live health storage remains
  NAS-only, with no application fallback to USB or a node's system disk.
- Use NAS `Archive/` for preserved old systems and source snapshots. Do not alter
  archived originals. New runtime data belongs in NAS `health-monitor/`.
- Keep real payloads out of command-line arguments, console output, tests and
  diagnostics. Stream inputs directly to NAS; use synthetic fixtures in this repo.
- If the NAS is unavailable, fail without saving any local fallback.
- Keep routine device capture automatic. Manual historical and lab imports are
  allowed. Verify exact models and interfaces before integrating devices.
- Preserve source bytes, exact values, units, categories, bounds, timestamp
  precision, source method and laboratory intervals. Missing is never zero.
- Keep specimen, measurement and report times distinct; never invent timezones.
- Use deterministic calculations with traceable inputs and versions. Historical
  report scores and camera estimates are not validated direct measurements.
- Do not publish or push without explicit user instruction. Permission to make
  code changes never grants permission to transfer data off the NAS.
- Run `python -m unittest discover -s tests -v`. Tests must use synthetic data.
