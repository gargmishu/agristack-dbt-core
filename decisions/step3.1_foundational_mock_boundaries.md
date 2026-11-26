# Step 3.1: Foundational Mock Boundaries & Offline Simulation Infrastructure

> Sequence authority: [roadmap.md](../roadmap.md).

## 1. Executive Summary & Architectural Motivation

This document establishes the design architecture, data structures, and deterministic simulation rules for **Phase 3, Step 3.1: Foundational Mock Boundaries** within the AgriStack Zero-Trust DPI Orchestrator.

### The "Inside-Out" Development Rationale
Building sophisticated orchestration workflows ("Outside-In"—Connectors $\rightarrow$ Gateway API $\rightarrow$ Brain $\rightarrow$ External Services) introduces severe engineering friction:
1. **The "Dangling Wire" Anti-Pattern:** Attempting to build or test the Layer 4 Orchestrator Brain without predictable backend service targets forces developmental guesswork and schema fragility.
2. **Eliminating Network & Latency Bottlenecks:** Real AI model execution (ASR translation, SLM extraction) and national DPI registry integrations involve HTTP latency, rate limits, and network volatility. Offline mocks guarantee sub-second, 100% deterministic test execution.
3. **Shift-Left Error Enforcement:** By controlling exact mock input triggers and fixture response mappings, we can systematically stress-test adversarial prompt injection defenses, multi-attempt conversational loops, and financial rejection boundaries without triggering real-world external API failures.

---

## 2. Foundational AI Block Simulation Abstractions

The AI Services provide zero-network, local RAM simulations for multi-lingual citizen engagement and sovereign NLU processing.

### 2.1 Speech & Translation Abstraction (Bhashini Service)
* **Capabilities:**
  * **ASR (Automatic Speech Recognition):** Maps simulated audio recording URL pointers to transcribed Indic language texts (e.g., Hindi `hi-IN` and English `en-IN` baseline subsidy claims).
  * **NMT (Neural Machine Translation):** Evaluates domain keywords (`kist`, `kharab`, `bima`, `fasal`) to produce standardized target language processing representations.
  * **TTS (Text-to-Speech):** Synthesizes response strings into formatted mock audio file pointers.

### 2.2 Sovereign SLM Entity Extractor
* **Capabilities:**
  * Uses deterministic keyword rule tables to convert unstructured text into validated domain entity payloads.
  * Simulates distinct governance confidence scores across operational scenarios:
    * **High-Confidence Subsidy Claim:** Confidence score `0.96` (triggers automated payout candidate routing).
    * **Status Query:** Confidence score `0.92` (triggers read-only registry status checks).
    * **Missing Entity Correction Loop:** Confidence score `0.65` with missing mandatory parameters (triggers bounded conversational dialogue loops).
  * **Security Zeroing Invariant Detection:** Scans text against adversarial injection keywords (e.g., `"ignore previous"`, `"override"`, `"system prompt"`). Flagged attempts set the security threat flag, allowing downstream security firewalls to instantly zero out AI confidence scores (`0.0`).

---

## 3. Authoritative DPI Registry Simulation Abstractions

The DPI Services simulate cross-matching and clearing operations against national digital public infrastructures without exposing cleartext PII or touching external networks.

### 3.1 Sovereign Identity Token Verification (Identity Verification Service)
* **Capabilities:**
  * Validates 64-character SHA-256 HMAC tokens against simulated verification status tables.
  * Enforces the **Identity Invariant**: no cleartext phone numbers, Aadhaar IDs, or names enter registry mock lookups.

### 3.2 AgriStack Cadastral Land Registry (Land Registry Service)
* **Capabilities:**
  * Evaluates citizen identity tokens against simulated cadastral land records (`LAND-REC-1002`, `LAND-REC-2004`, `LAND-REC-3006`).
  * Verifies parcel ownership matching (district, taluka, village, survey/Khasra number).

### 3.3 Sovereign AgriStack Digital Crop Survey & Weather Verification (Crop Verification Service)
* **Capabilities:**
  * Evaluates seasonal crop sown declarations (`Wheat`, `Rice`, `Paddy`, `Cotton`, `Onion`) against simulated **AgriStack Digital Crop Survey (`DCS` via `UFSI` / `OpenG2P crop-sown-registry` `FARMER_SEASON_SUMMARY`)** plot records and optional block-level **`WINDS` / IMD** weather calamity triggers.
  * Distinguishes deterministic outcomes across verified plots (`VERIFIED`), pending/disputed field enumerations (`PENDING_SURVEY`, `DISPUTED`, or partial confidence `< 0.85` routing cleanly to District Agricultural Officer review), explicit crop mismatches (`CROP_MISMATCH`), and unmet block weather triggers (`WEATHER_TRIGGER_NOT_MET`).

### 3.4 Scheme Policy & Calamity Notification Metadata (Scheme Policy Service)
* **Capabilities:**
  * Evaluates district- and season-level calamity notification coverage and scheme policy eligibility against National Metadata Dataset Service (Data DHARA NMDS 2.0 `/mcp`) records.

### 3.5 Beneficiary Social Welfare Registry & Internal Case Management
* **External DPI Connector (Beneficiary Registry Service):**
  * Simulates external OpenSPP / OpenG2P beneficiary registry synchronization for incident review tickets and social protection scheme eligibility queries.
  * Provides deterministic failure routing on simulated rejection prefixes to verify error handling pathways in Layer 4 orchestrators.
* **Internal Layer 4 Caseworker Service:**
  * Coordinates internal caseworker queue staging, officer adjudication review processing, and citizen clarification resolution loops (`INFO_REQUESTED` $\rightarrow$ `UNDER_REVIEW`).
  * Injects the Beneficiary Registry Service for external OpenSPP / OpenG2P synchronization.

### 3.6 Sovereign Payment Rails (Payment Rail Service)
* **Capabilities:**
  * Simulates asynchronous wire dispatch over NPCI APBS / PFMS Treasury clearing rails.
  * Emits final status callbacks adhering strictly to monotonic forward financial state transitions (`PENDING` $\rightarrow$ `INITIATED` $\rightarrow$ `SUCCESS`/`FAILED`).
  * Triggers deterministically simulated bank clearing rejections on test failure markers.

---

## 4. Verification & Handoff Criteria

The completion of Step 3.1 requires:
1. All AI and DPI simulation test suites passing with zero external network dependencies.
2. Complete static type checking and formatting compliance.
3. Stable mock interfaces are available for integration by security and orchestration consumers.

---

## 5. Architecture Update Note: Sovereign `DCS`-First Default & Optional Remote-Sensing Boundary

* **Decision:** Sovereign **AgriStack Digital Crop Survey (`DCS` via `UFSI` / `OpenG2P crop-sown-registry` `FARMER_SEASON_SUMMARY`)** combined with optional inline block-level **`WINDS` / IMD** weather triggers is the sole built-in Gate-2 crop verification provider. Optical remote sensing is intentionally excluded from core Gate-2 code; state deployments that wish to supplement sovereign `DCS` records with earth-observation imagery can wrap or implement the crop verification interface externally with zero changes to core adjudication.
* **Rationale:**
  1. **Statutory CAG Auditability:** Benefit disbursements must anchor on state-notified sovereign `DCS` (`UFSI`) and `WINDS`/IMD weather records rather than unnotified external imagery signals.
  2. **Agronomic & Physical Realism:** Kharif monsoon cloud cover and fragmented `<2`-acre multi-cropped smallholder plots limit standalone optical remote sensing; anchoring core adjudication on sovereign ground-truth surveys avoids false rejections of eligible farmers.
  3. **Platform Independence & Open Standards (DPGA Indicators 4 & 8):** Defaulting to open sovereign `UFSI` / `OpenG2P` standards eliminates any mandatory proprietary remote-sensing API dependency while preserving pluggable extensibility at the service interface boundary.
