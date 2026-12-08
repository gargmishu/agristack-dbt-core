# Production Readiness & External AI/LLM Integration TODO Tracker

Tracks open engineering, security, and operational items required before cutting over live citizen traffic from offline open-vocabulary simulation to external hosted Large Language Model (LLM), sovereign Small Language Model (SLM), and speech/translation inference gateways.

---

## Summary Matrix

| ID | Architectural Boundary | Priority | Status | Objective |
| :--- | :--- | :--- | :--- | :--- |
| `LLM-01` | Layer 3 SLM Entity Extraction & Environment Configuration Boundary | P0 | Partial | Managed secret vaulting, endpoint allowlisting, token-budget telemetry, and latency/circuit-breaker guardrails for live external LLM chat-completions calls. |
| `LLM-02` | Layer 3 Gate 1 Intake Gateway & Layer 4 Multi-Turn Orchestration | P1 | Done | Inject active session pending-slot context and multilingual few-shot calibration into live structured JSON-schema prompts for single-word citizen replies. |
| `LLM-03` | Layer 3 SLM Entity Extraction Pipeline | P1 | Done | Benchmark confidence-score calibration and schema parity between dedicated sovereign SLM extraction endpoints and external chat-completions JSON-schema gateways. |
| `LLM-04` | Layer 2/3 Zero-Trust Perimeter & Outbound LLM Envelope | P0 | Done | Enforce outbound Zero-PII payload verification and provider zero-data-retention guarantees prior to transmitting citizen transcripts to external LLM endpoints. |
| `LLM-05` | Layer 3 Service Resolution & Interactive Sandbox Runtime | P1 | Done | Gate external hosted LLM activation behind an explicit sovereign data-residency compliance flag and sandbox preflight check. |
| `LLM-06` | Layer 3 Speech-to-Text (ASR), Translation (NMT) & Speech Synthesis (TTS) Adapter | P1 | Done | Validate live audio streaming timeouts, payload size caps, pipeline failover, and pre-LLM transcript PII redaction buffers against live speech inference gateways. |
| `LLM-07` | Layer 2B Semantic Prompt-Injection Defense Boundary | P1 | Done | Add a pluggable semantic prompt-injection classifier supporting sovereign self-hosted moderation endpoints and opt-in managed prompt sanitization behind strict data-residency gates. |

---

## Detailed Work Items

### `LLM-01` — External LLM Gateway Credentials, Secret Vaulting & Latency/Quota Guardrails
* **Architectural Boundary:** Layer 3 SLM Entity Extraction Pipeline & Environment Configuration Boundary.
* **Why Required:** Live structured JSON-schema chat-completions calls cross an external network boundary with variable tail latency, rate-limit quotas, and credential rotation requirements.
* **Checklist:**
  - [ ] Load external LLM API credentials from a managed hardware/cloud secret vault rather than static environment files in staging and production deployments.
  - [x] Enforce outbound egress domain allowlisting for configured chat-completions endpoints.
  - [x] Instrument per-request token usage, p50/p95/p99 inference latency, and HTTP 429/5xx circuit-breaker metrics.
  - [x] Tune per-call timeout budgets and bounded retry backoff so carrier webhook SLAs (WhatsApp, IVR, SMS) are never breached during upstream LLM brownouts.
  - [x] Reject mock SLM adapters and placeholder credentials in both staging and production deployment tiers so live environments fail closed.

### `LLM-02` — Multi-Turn Pending-Slot Context Injection into Live Structured Prompts
* **Architectural Boundary:** Layer 3 Gate 1 Intake Entity Extraction & Layer 4 Multi-Turn Claim Orchestration.
* **Why Required:** When a citizen answers a clarification prompt with a bare single-word reply (for example, naming only a regional crop or village), passing the active pending slot directly into the structured extraction prompt allows a live LLM to populate the exact target field without relying solely on downstream orchestrator slot filling.
* **Checklist:**
  - [x] Pass the session's next expected domain entity slot and prior verified parcel context as read-only metadata alongside the untrusted citizen content envelope.
  - [x] Evaluate multilingual Indic extraction accuracy (Devanagari Hindi, Romanized Hinglish, Punjabi, Marathi, Tamil, Telugu) across open-vocabulary districts, crops, and cadastral Khasra formats.

### `LLM-03` — Confidence Calibration & Schema Parity Across SLM Wire Protocols
* **Architectural Boundary:** Layer 3 SLM Entity Extraction Pipeline.
* **Why Required:** Gate 3 deterministic adjudication routes claims below the `0.85` AI confidence threshold to manual caseworker review; uncalibrated logprobs or self-reported confidence scores from external chat-completions gateways can skew automated approval vs. escalation rates.
* **Checklist:**
  - [x] Calibrate structured JSON-schema confidence scores against a held-out 100-case labeled agrarian benchmark so `0.85` maintains consistent precision across dedicated sovereign SLM RPC endpoints and chat-completions gateways.
  - [x] Verify strict JSON-schema enforcement across target inference providers so unsupported optional fields are omitted cleanly without schema rejections.

### `LLM-04` — Outbound Zero-PII Payload Audit & Zero-Data-Retention Enforcement
* **Architectural Boundary:** Layer 2 Zero-Trust Perimeter & Layer 3 Outbound LLM Envelope.
* **Why Required:** Zero-Trust DPI invariants prohibit raw citizen phone numbers, Aadhaar identifiers, or bank account numbers from ever leaving sovereign memory boundaries or being retained for third-party model training.
* **Checklist:**
  - [x] Run a pre-egress PII sentinel assertion on every outbound chat-completions prompt envelope to guarantee complete redaction before external transmission.
  - [x] Enforce provider zero-data-retention / no-training headers on all external hosted LLM connections.

### `LLM-05` — Sovereign Data-Residency Gate & Sandbox Opt-In Preflight
* **Architectural Boundary:** Layer 3 Service Resolution Boundary & Interactive Sandbox Launcher.
* **Why Required:** State Data Centre deployments require explicit sovereign data-residency approval before routing citizen text outside in-country sovereign GPU clusters, while local developers need an explicit opt-in preflight when testing live external LLM keys in the sandbox.
* **Checklist:**
  - [x] Add an explicit sovereign residency policy setting governing whether external hosted LLM endpoints are permitted in a given deployment tier.
  - [x] Add a live-LLM preflight connectivity and residency banner to the interactive multichannel sandbox launcher when non-placeholder LLM credentials are detected.

### `LLM-06` — Live Speech-to-Text (ASR), Translation (NMT) & Speech Synthesis (TTS) Guardrails
* **Architectural Boundary:** Layer 3 Speech & Translation Adapter & Layer 4 Voice Notification Synthesis.
* **Why Required:** Live IVR and WhatsApp voice notes invoke external speech-to-text and text-to-speech model pipelines prior to and following LLM entity extraction.
* **Checklist:**
  - [x] Enforce maximum audio byte-size and duration bounds before dispatching live speech-to-text inference payloads.
  - [x] Verify in-memory Zero-PII redaction on live speech transcripts before forwarding text into external LLM chat-completions endpoints.
  - [x] Support explicit live speech opt-in, pipeline credential refresh, verified ASR/NMT model failover, and browser voice-to-TTS audio playback in the interactive sandbox.
  - [x] Benchmark end-to-end voice turn latency (ASR + LLM extraction + Gate 3 DPI checks + TTS synthesis) against the `<3s` telephony SIP p95 target.

### `LLM-07` — Pluggable Layer 2B Semantic Prompt-Injection Classifier
* **Architectural Boundary:** Layer 2B Semantic Firewall & Layer 3 Intake Entity Extraction.
* **Why Required:** Deterministic regex filters catch known override idioms, while paraphrased vernacular or multi-turn indirect prompt injections require a semantic classifier that runs post-PII-redaction and fails closed into manual caseworker review.
* **Checklist:**
  - [x] Support sovereign self-hosted safety classifiers (loopback or State Data Centre GPU endpoints) with pre-egress Zero-PII assertions and circuit breakers.
  - [x] Support opt-in managed prompt sanitization gateways strictly gated behind the external egress data-residency policy and configured sanitization template.
  - [x] Fail closed to `0.0` confidence (routing to manual caseworker review) whenever semantic injection is detected or the classifier is unavailable in fail-closed mode.
