# Network Change Management Policy (synthetic demo document)

Document ID: NET-CHG-POL-2026 · Version 3.2 · Owner: Network Change Board

> All content is fictional and written for demonstration purposes only.

## 1. Scope and definitions

**CHG-01 Scope.** This policy applies to every change on IP/MPLS routers, aggregation switches and route reflectors in the production network.

**CHG-02 Classification.** Changes are classified as Standard, Normal or Emergency. Software upgrades on core routers (PE, P and route reflectors) are always Normal changes with risk level **High**.

**CHG-03 Method of Procedure (MOP).** Every Normal change requires a MOP containing: a unique ID, an owner, the maintenance window, numbered execution steps, verification steps and a rollback procedure.

## 2. Planning and approval

**CHG-04 Rollback.** For High-risk changes on core devices, a rollback timer or commit-confirm (maximum 15 minutes) MUST be used. The MOP MUST include an explicit rollback procedure with a decision deadline.

**CHG-05 Maintenance windows.** High-risk core changes may only be executed on Tuesdays and Thursdays between 01:00 and 05:00 local time.

**CHG-06 Change freeze.** No Normal change is allowed during a freeze period (the week of Black Friday and 15 December to 2 January). Only Emergency changes approved by the Change Manager are allowed.

**CHG-09 Peer review and approval.** High-risk changes require a documented peer review by a second qualified engineer and an approval by the Change Manager BEFORE the window starts. A MOP whose peer review is "pending" is not approved and MUST NOT be executed.

**CHG-10 Customer notification.** Changes that may impact services covered by an SLA require customer notification at least 5 working days before the window.

**CHG-12 Blast radius.** The MOP MUST state the affected services, the estimated number of affected customers, and the redundant path available while the change is in progress.

## 3. Preparation and execution

**CHG-07 Pre-checks.** Before the change starts, the engineer MUST (a) save an off-box backup of the running configuration and (b) record a baseline: BGP, IS-IS and LDP neighbor counts, number of interfaces up, and IPv4/IPv6 route counts.

**CHG-08 Software images.** After an image is copied to a device, its SHA-256 checksum MUST be verified against the vendor-published value before the image is activated.

**CHG-13 Abort criteria.** The MOP MUST define explicit abort criteria (for example "neighbor count lower than baseline after 10 minutes") and who decides to abort.

## 4. Verification and closure

**CHG-11 Post-change verification.** Verification MUST compare the post-change state with the recorded baseline and define success criteria with thresholds. A statement such as "verify sessions are up" without a baseline or threshold is insufficient.

**CHG-14 Closure.** The change ticket MUST be closed within 24 hours with the outcome and any deviations from the MOP.

## 5. Emergency changes

**CHG-15 Emergency changes.** Emergency changes may be executed outside the windows defined in CHG-05 with verbal approval from the Change Manager. Documentation MUST be completed retroactively within 24 hours.
