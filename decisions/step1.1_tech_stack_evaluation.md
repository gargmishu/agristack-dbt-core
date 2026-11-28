# Stack Selection: Language, Runtime & AI Frameworks

**Framework Step:** Phase 1 · Step 1.1: Choose Language, Runtime & AI Frameworks
**Related Documents:**
- [roadmap.md](../roadmap.md)
- The Phase 0 data and security requirements.

---

## 1. Goal

Select the core application runtime, orchestration engine, and AI framework stack for the Zero-Trust DPI Orchestrator. Choices must satisfy 3 non-negotiable constraints:
1. **Sovereign compliance** — Sensitive data must not leave Indian DPI boundaries during processing.
2. **Real-time I/O** — WhatsApp webhooks, IVR SIP streams, and USSD sessions require low-latency, concurrent I/O handling.
3. **AI integration** — Structured entity extraction via local/sovereign SLM and ASR/NMT/TTS via Bhashini must integrate cleanly without leaking citizen data to commercial cloud proxies.

---

## 2. Decision 1: Core Application Runtime

The orchestrator must handle high-concurrency webhook ingestion while simultaneously coordinating downstream AI models and database transactions.

### Options Evaluated

| Option | Pros | Cons |
| :--- | :--- | :--- |
| **Python (FastAPI)** | Undisputed leader for AI/ML integration. Native support for Pydantic v2, SQLAlchemy 2.0, and async HTTP orchestration (`httpx`). FastAPI provides excellent async I/O. | GIL (Global Interpreter Lock) can bottleneck CPU-bound concurrent tasks, though less relevant for I/O bound webhooks. |
| **Node.js (TypeScript)** | Best-in-class event loop for handling thousands of concurrent I/O requests (webhooks, DB calls). Strong ecosystem for state machines (XState). | AI/ML ecosystem is secondary to Python. Often requires bridging to Python for complex AI pipelines. |
| **Go (Golang)** | Phenomenal concurrency (goroutines) and extremely low resource footprint. Great for strict API gateways. | Minimal native AI ecosystem. Writing complex state machines and handling unstructured JSON can be verbose. |

**Decision: Python (FastAPI + Pydantic v2)**

While Node.js excels at raw I/O, this project is primarily an **AI orchestration and policy-governance pipeline**. Python offers the most mature ecosystem for interacting with sovereign OpenAI-compatible SLM runtimes (`vLLM`, `SGLang`, `Ollama`, `MLX`, `llama.cpp`) and building robust data pipelines. FastAPI's async capabilities are more than sufficient for the expected webhook load, and Pydantic v2 provides the strict runtime validation required for DPI payloads.

---

## 3. Decision 2: Orchestration Engine for State Transitions

### The Problem
The governance routing engine requires a strict, testable, deterministic state machine across 3 evaluation gates (Gate 1: Security & Anti-Double-Dipping → Gate 2: Confidence & Completeness Loop → Gate 3: Sovereign Registry & Policy Matrix). Ad-hoc untyped `if/else` chains are fragile and untestable.

### Options Evaluated

| Option | Description | Pros | Cons |
| :--- | :--- | :--- | :--- |
| **Temporal / Cadence** | A polyglot, standalone infrastructure platform for microservice orchestration and durable execution. | Enterprise-grade orchestration with guaranteed execution, built-in retries, and seamless handling of long-running processes. | High infrastructure overhead requiring a separate managed cluster. |
| **External FSM Library (`transitions`)** | Third-party dynamic Finite State Machine library using runtime string callbacks and monkey-patched model methods. | Concise declarative table definition for simple state graphs. | Dynamic attribute injection breaks strict `mypy --strict` static typing and mutates models in-place, violating our immutable `frozen=True` Pydantic v2 contract invariants. |
| **Deterministic Native Python + Pydantic v2 State-Matrix Engine + SQLAlchemy Core** | Pure, type-safe async state evaluators enforcing immutable Pydantic v2 contract truth tables with synchronous SQLAlchemy 2.0 Core ledger persistence. | 100% compatible with `mypy --strict` and `frozen=True` domain models, zero third-party FSM dependency bloat, and exhaustive unit testability across every state transition. | State transition invariants must be explicitly codified in Pydantic `@model_validator(mode="after")` truth tables and orchestrator gate methods. |

**Decision: Deterministic Native Python + Pydantic v2 State-Matrix Engine + SQLAlchemy 2.0 Core Persistence**

We implement the 3-Gate Governance routing engine as a deterministic, strictly typed native Python orchestrator backed by immutable Pydantic v2 contract truth tables (`StrictBaseModel`). To handle persistence, auditability, and multi-turn compaction without the heavy operational overhead of Temporal, state transitions are persisted to our PostgreSQL database (or SQLite in local/CI environments) via **SQLAlchemy 2.0 Core** (`psycopg[binary]`) across the `session_telemetry_log`, `session_extraction_details`, `consent_registry`, and `governance_decisions` tables defined in Phase 0.

---

## 4. Decision 3: AI & ML Framework Stack

The AI stack is split into two concerns: **Speech processing** (ASR + NMT + TTS) and **Structured Entity Extraction** (SLM).

### 4.1 Speech Processing: Digital India Bhashini + Offline Deterministic Mock

| Service | Role | Decision |
| :--- | :--- | :--- |
| **Bhashini ULCA API** | Production ASR, NMT (Hindi→English, regional languages→English), TTS | **Primary for production.** Sovereign India DPI boundary compliance. Data does not leave Indian infrastructure. |
| **Deterministic Offline Mock (`ENVIRONMENT=development\|testing`)** | Hermetic local development and CI testing | **Development/testing default.** Eliminates external commercial cloud proxies (such as Groq Whisper) so zero citizen or test audio is ever transmitted outside sovereign/local boundaries, while guaranteeing sub-millisecond hermetic CI runs (see [step3.6_speech_and_translation_evaluation.md](step3.6_speech_and_translation_evaluation.md)). |

> [!WARNING]
> **Production Rule:** Commercial third-party cloud speech proxies are strictly prohibited. Production deployments (`ENVIRONMENT=production`) must route exclusively through the sovereign Bhashini ULCA pipeline (`BHASHINI_API_ENDPOINT`, `BHASHINI_API_KEY`), and the service factory fails fast at startup if credentials are omitted.

### 4.2 Structured Entity Extraction Framework (Protocol, Runtime Tiers & Model Criteria)

To perform structured entity extraction (e.g., parsing `district`, `crop_name`, and `survey_number` from text) while preserving **DPGA Indicator 4 (Platform Independence)**, we separate the **wire protocol** from both the **inference runtime** and the **underlying model weights**.

| Option | Description | Pros | Cons |
| :--- | :--- | :--- | :--- |
| **Vendor-Specific Cloud SDKs** | Direct coupling to proprietary commercial LLM client libraries. | Fast initial setup; zero local hardware requirements. | Vendor lock-in; routes citizen text to external cloud endpoints by default, conflicting with DPDP Act sovereign data-residency expectations. |
| **In-Process Hugging Face `transformers`** | Native Python library loading model weights inside the FastAPI process via PyTorch. | Direct control over tokenization and generation loops. | Poor concurrent throughput (no continuous batching), heavy container image bloat, and high VRAM coupling with the HTTP gateway. |
| **Stateless OpenAI-Compatible HTTP Client (`httpx.AsyncClient`)** | Gateway speaks the standard OpenAI-compatible `POST /v1/chat/completions` strict JSON-schema contract (or dedicated `/v1/extract` RPC) over a pooled async HTTP client. | Zero ML framework bloat or vendor SDK lock-in in the gateway; swaps seamlessly across sovereign GPU clusters, air-gapped local servers, or allowlisted test endpoints via env vars (`SLM_API_ENDPOINT`, `SLM_API_KEY`, `SLM_MODEL_NAME`). | Requires an external or local inference server process when running live extraction. |

**Decision 1 — Protocol & Sovereign Residency Gate:**
Use a stateless, connection-pooled `httpx.AsyncClient` speaking the vendor-neutral OpenAI-compatible `/v1/chat/completions` strict JSON-schema contract (with `/v1/extract` RPC support when `SLM_MODEL_NAME` is unset). Outbound calls enforce fail-closed **sovereign residency by default** (`ALLOW_EXTERNAL_LLM_EGRESS=false` permits only `.gov.in`, `.nic.in`, `.internal`, `.local`, and loopback hosts) plus an in-memory **pre-egress Zero-PII audit** (`PiiPurgeGuard.assert_zero_pii_outbound_payload`) before every HTTP dispatch.

**Decision 2 — Tiered Runtime Selection (by Deployment Environment):**
- **Production (NIC / MeghRaj / State Data Centre GPU Clusters):** High-concurrency OpenAI-compatible GPU serving engines (**`vLLM`**, **`SGLang`**, or **`TGI`**) hosted inside `.gov.in` / `.nic.in` / `.internal` networks with `ALLOW_EXTERNAL_LLM_EGRESS=false`.
- **Air-Gapped Local Development & Stakeholder Demos:** Lightweight single-user local servers (**`Ollama`**, Apple **`MLX`** (`mlx_lm.server`), **`llama.cpp`** (`llama-server`), or **LM Studio**) bound to `127.0.0.1` so the entire pipeline runs with zero internet access or external egress.
- **Opt-In Hosted Dev/Staging Testing:** Any OpenAI-compatible external inference endpoint explicitly authorized via `ALLOW_EXTERNAL_LLM_EGRESS=true` and a strict `SLM_ALLOWED_HOSTS` allowlist (still protected by pre-egress PII scrubbing).
- **Automated CI & Hermetic Offline Testing (`ENVIRONMENT=development|testing`):** Deterministic offline `MockSlmExtractor` (`VernacularEntityParser`) requiring zero credentials or GPU hardware.

**Decision 3 — Model-Agnostic Selection Criteria (No Hardcoded Model Lock-In):**
Rather than pinning this ADR to a single model release, deploying states configure any compliant model via `SLM_MODEL_NAME` provided it satisfies:
1. **Open-Weights & Sovereign-Hostable:** 7B–9B parameter class (or larger sovereign cluster model) deployable on-premises without proprietary API lock-in.
2. **Indic Multilingual Fidelity:** Reliable entity extraction across Devanagari Hindi, Romanized Hinglish, English, and target state regional languages.
3. **Strict Structured Output & Determinism:** Supports `temperature=0.0` and strict JSON Schema adherence matching `ExtractedEntityPayload` (`additionalProperties: false`).
4. **Confidence Calibration & Latency SLA:** Confidence scores calibrated around Gate 3's `>= 0.85` HITL escalation boundary (see [live_llm_production_hardening.md](../docs/live_llm_production_hardening.md)) with `< 2.0s` p95 extraction latency inside carrier webhook timeouts.

---

## 5. Summary: Confirmed Stack

| Concern | Technology | Environment |
| :--- | :--- | :--- |
| Core Application Framework | **Python 3.11+ (FastAPI + Uvicorn)** | Dev + Test + Prod |
| Data Validation & Contracts | **Pydantic v2 (`StrictBaseModel`)** | Dev + Test + Prod |
| State Machine & Governance | **Deterministic Native Python + Pydantic v2 Truth Tables** | Dev + Test + Prod |
| ASR / NMT / TTS (Prod) | **Digital India Bhashini ULCA API (`httpx.AsyncClient`)** | Prod (`ENVIRONMENT=production`) |
| ASR / NMT / TTS (Dev/Test) | **Deterministic Offline Speech Mock** | Dev + Test |
| Entity Extraction (Prod) | **Sovereign OpenAI-Compatible SLM (`vLLM` / `SGLang` / `TGI` over `httpx.AsyncClient`, model-agnostic via `SLM_MODEL_NAME`)** | Prod (`ENVIRONMENT=production`) |
| Entity Extraction (Local / Dev / Test) | **Air-Gapped Local SLM (`Ollama` / `MLX` / `llama.cpp`) or Deterministic Offline Extractor** | Dev + Test |
| Database Persistence | **SQLAlchemy 2.0 Core + PostgreSQL (`psycopg[binary]`) / SQLite** | Dev + Test + Prod |

