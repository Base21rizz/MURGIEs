# ADR-001: Never fight a GitOps controller — remediate through Git

- **Status:** Accepted (freeze, 5 Dec 2026)
- **Context:** Scenario G (and the `gitops-*` variants) show a self-healing
  Argo CD / Flux controller re-applying the Git state within seconds. An
  out-of-band `kubectl` fix is reverted, the error rate flaps, and the
  platform enters a loop it must never enter.
- **Decision:** All config remediation goes **through Git** as a
  field-level revert PR. The engine never proposes an out-of-band write
  against an object owned by a controller with `self_heal: true`, and the
  safety chain refuses with guard `self-heal-conflict` (measured on
  Scenario G: commit 34 min old, so recency alone would have cleared).
  Two honest refinements are built in:
  1. An **active deny sync window** (`sync_windows`, kind `deny`) means
     self-heal will *not* fight during the window — refusing then would be
     a false positive, so the guard is suppressed (variant
     `gitops-sync-window`).
  2. A slow controller (Flux `interval: 10m`) silently reverts an
     out-of-band fix later; the reason string warns that the fix must be
     committed to Git instead (variant `gitops-flux-slow`).
- **Consequences:** Rollbacks are slower (PR + sync) but never loop; the
  revert is **field-level** so a later `EMERGENCY-` commit on the same
  object survives it (`gitops-revert-conflict`); the repeat-fix guard
  escalates instead of re-reverting when a prior rollback already exists
  (Scenario M).
