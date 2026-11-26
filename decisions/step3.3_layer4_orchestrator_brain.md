# Step 3.3: Layer 4 Orchestrator Brain & Governance Architecture

> Sequence authority: [roadmap.md](../roadmap.md).

## 1. Executive Summary & Orchestration Principles

This document defines the architectural specifications, state transitions, gatekeeping algorithms, and execution logic for **Phase 3, Step 3.3: Layer 4 Orchestrator Brain** within the AgriStack Zero-Trust DPI Orchestrator.

The Orchestrator Brain coordinates the policy evaluation pipeline from structured domain entity contracts (*Extracted Domain Entity Contract*) through deterministic governance gates, concluding in either straight-through automated benefit clearing, manual caseworker escalation, or deterministic automated rejection.

```
  [ Upstream Ingress: Layer 3 Intake Gateway (Gate 1 Contract) ]
                               │
                               ▼
 ┌─────────────────────────────────────────────────────────────┐
 │       GATE 2: INTAKE & INTENT VALIDATION GATE (LAYER 4)     │
 │  - Intent Classification (greeting menu, apply, status)     │
 │  - Mandatory Triad (District, Crop Name, Survey/Khasra No.) │
 │  - Progressive Multi-Turn Clarification & Officer Fallback  │
 └─────────────────────────────┬───────────────────────────────┘
                               │
                               ▼
 ┌─────────────────────────────────────────────────────────────┐
 │    GATE 3: DETERMINISTIC GOVERNANCE ROUTING MATRIX (LAYER 4)│
 │  - DPI Cross-Matching (AgriStack Cadastral + MOSIP Token)   │
 │  - Anti-Double-Dipping Season Ledger Validation             │
 │  - Tri-State Governance Routing:                            │
 │    1. AUTO_APPROVE (Score >= 0.85 & Eligible & Unique)      │
 │    2. ROUTE_FOR_MANUAL_REVIEW (Score < 0.85 / Flagged)      │
 │    3. AUTO_REJECT (Ineligible / Duplicate Claim Detected)   │
 └─────────────────────────────┬───────────────────────────────┘
                               │
            ┌──────────────────┼──────────────────┐
            ▼                  ▼                  ▼
   [ Payment Rails ]   [ Caseworker Queue ]   [ Terminal Rejection ]
   (DisbursementStatus    (SPP-CASE Ticket)       (rejection_reason)
      = PENDING)
```

---

## 2. Gate 1: Ingress Modality & Structure Gate (Hosted in Layer 3)

The Three-Gate Governance Architecture begins at **Gate 1**, encapsulated in Layer 3 (*Intake Entity Extractor*). Gate 1 decouples modality processing (Speech-to-Text ASR via Bhashini, USSD menu fast-path bypass, and SLM domain entity parsing) from Layer 4 governance. Layer 4 operates exclusively on validated, structured domain entity contracts emitted by Gate 1:

### 2.1 Modality Dispatch in Layer 3 (Gate 1)
* **Audio Ingress (IVR voice calls & WhatsApp voice notes):** Transmits the audio URL to the Speech-to-Text Service (Bhashini ASR) to generate the text transcript before SLM extraction.
* **Structured USSD / Menu Ingress:** Executes deterministic keypress mapping without model inference; the contract uses a fixed confidence baseline of `1.0`, not a calibrated model score. Measure latency savings on target infrastructure.
* **Free-Text Ingress (WhatsApp & SMS):** Dispatches directly to the sovereign SLM domain entity extraction pipeline.

---

## 3. Gate 2: Intake & Intent Validation Gate (Hosted in Layer 4)

### 3.1 Intent Classification & Routing
* Evaluates the classified Application Intent:
  * `APPLY_SUBSIDY`: Initiates seasonal crop damage relief claim flow.
  * `CHECK_STATUS`: Directs query to read-only citizen status ledger lookup.
  * `SUBMIT_APPEAL`: Routes rejected claim context to caseworker appellate review queue.
  * `GRIEVANCE_REDIRECTION` / `SCHEME_INQUIRY`: Presents a non-consuming bilingual service menu (`1` Apply for crop loss relief, `2` Check claim status, `3` File an appeal) without consuming a claim-clarification attempt.

### 3.2 Mandatory Entity Completeness & Multi-Turn Correction Loops
* For straight-through `APPLY_SUBSIDY` claims, the system requires all three parcel-verification entities:
  * `DISTRICT`
  * `CROP_NAME`
  * `SURVEY_NUMBER` *(Khasra / cadastral parcel identifier)*
* **Multi-Turn Conversational Re-Prompt & Officer-Lookup Fallback:**
  * When mandatory entities are missing and the citizen is progressively supplying requested slots (or stalled attempts remain below $3$), the orchestrator transitions state to `INFO_REQUESTED` and prompts for the next missing field while carrying forward previously verified session entities.
  * If the citizen explicitly indicates they do not know a requested parcel identifier (for example, *"pata nahi"* / *"don't know"*) or exhausts stalled clarification attempts ($\ge 3$), the orchestrator halts re-prompting and stages an escalation ticket into the District Caseworker Queue (`ROUTE_FOR_MANUAL_REVIEW`) for officer cadastral lookup.

---

## 4. Gate 3: Deterministic Governance Routing Matrix

### 4.1 DPI Cross-Matching & Anti-Double-Dipping Checks
Gate 3 evaluates five independent verification criteria across separated domain boundaries:
1. **Sovereign Identity Verification:** Confirms that the pseudonymous identity token exists and is valid in the sovereign identity registry (MOSIP / Aadhaar).
2. **Cadastral Land Parcel Ownership:** Cross-checks the citizen token, district, and survey/Khasra number against authoritative cadastral land records (AgriStack Land Registry).
3. **Sovereign Seasonal Crop & Weather Trigger Verification:** Verifies declared seasonal crop cultivation against state-notified **AgriStack Digital Crop Survey (`DCS` via `UFSI` / `OpenG2P crop-sown-registry`)** plot records and optional block-level **`WINDS` / IMD** weather calamity triggers (with optical remote sensing kept strictly as an optional pluggable secondary corroboration adapter disabled by default; pending or disputed `DCS` records route to human agricultural officer review).
4. **Scheme Policy & Calamity Notification Eligibility:** Verifies that the district, crop, and season are covered by an active calamity notification or scheme policy rule via the National Metadata Dataset Service (Data DHARA NMDS 2.0 `/mcp`).
5. **Anti-Double-Dipping Ledger Invariant:** Confirms that no approved claim exists for the tuple of `(tokenized_citizen_id, active_scheme_season)`.

### 4.2 Tri-State Governance Adjudication

| Governance Condition | Action | Application Status | Financial State | Generated Artifacts |
| :--- | :--- | :--- | :--- | :--- |
| $\text{Score} \ge 0.85 \land \text{Eligible} \land \text{No Duplicate}$ | `AUTO_APPROVE` | `APPROVED` | `PENDING` | `disbursement_txn_id = "TXN-YYYY-XXXXXX"` |
| $\text{Score} < 0.85 \lor \text{Adversarial} \lor \text{Attempts} \ge 3$ | `ROUTE_FOR_MANUAL_REVIEW` | `UNDER_REVIEW` | `None` (Bypassed) | `escalation_case_id = "SPP-CASE-YYYY-XXXXXX"` |
| $\text{Ineligible Record} \lor \text{Duplicate Active Claim}$ | `AUTO_REJECT` | `REJECTED` | `None` (Bypassed) | `rejection_reason` (Non-empty justification) |

---

## 5. Caseworker Lifecycle & Citizen Clarification Resolution

* **Officer Manual Adjudication:**
  * `MANUAL_APPROVE`: Assigns disbursement transaction ID, sets disbursement status to `PENDING`, and transitions application status to `APPROVED`.
  * `MANUAL_REJECT`: Records officer audit notes and mandatory rejection reason code, transitioning state to `REJECTED`.
  * `REQUEST_MORE_INFO`: Transitions application status to `INFO_REQUESTED`, opening the ticket for citizen conversational follow-up.
* **Citizen Clarification Resolution Loop:**
  * When a citizen replies to an open clarification inquiry, the Case Management Service captures the reply, attaches it to the active ticket, and transitions the case status back to `UNDER_REVIEW` (marked *"Clarification Received"*) for final caseworker decision.

---

## 6. Layer 4 Architectural Responsibilities

* **Claim Orchestrator Engine:** Coordinates the governance execution cycle from entity intake to payout/caseworker staging.
* **Claim Adjudication Engine:** Enforces the deterministic Gate 3 rules matrix (Auto-Approve vs. Manual Review vs. Auto-Reject).
* **Case Management Service:** Manages incident tickets, officer adjudication workflows, audit trails, and citizen clarification loops.
