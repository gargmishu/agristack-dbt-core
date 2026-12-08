# Data DHARA MCP Integration Guide (NMDS 2.0 Scheme Policy & Calamity Notifications)

**Solution Name:** AgriStack Direct Benefits (`agristack-dbt-core`)  
**Standards Supported:** Data DHARA Toolkit (`Project-Dhara/Dhara`), Model Context Protocol (MCP) Streamable HTTP (`2025-03-26`), MoSPI NMDS 2.0 / MDDS Metadata, LGD State & District Codes, MHA SDRF Statutory Crop-Loss Norms (≥ 33%)  

---

## 1. Purpose & Architectural Role

In Indian agricultural disaster relief and Direct Benefit Transfer (DBT) programmes (SDRF/NDRF drought, hailstorm, and flood relief, state input subsidies, and crop-insurance co-benefits), **eligibility policy changes every agricultural season** via state Government Resolutions (GRs), district gazette notifications, and crop-wise payout ceilings.

Integrating **Data DHARA** (EkStep Foundation + MoSPI) solves that policy-ingestion bottleneck cleanly without introducing generative AI into financial adjudication:

- **What Data DHARA Supplies (Strictly Public, Non-PII Policy Ground Truth):** Machine-readable, LGD-harmonized seasonal calamity notification tables answering deterministically whether a claimed district and crop variety are covered under an active Government Resolution for the current season.
- **What Data DHARA Never Touches:** Zero citizen PII, zero Aadhaar or mobile numbers, zero farmer identity records, zero cadastral land titles, and zero plot-level crop-sown surveys.
- **Zero-Trust & Zero-Hallucination Guarantee:** Layer 4 Gate 3 queries Data DHARA over deterministic JSON-RPC 2.0 calls alongside AgriStack Digital Crop Survey (DCS), WINDS/IMD weather triggers, and ≥ 33% Girdawari loss verification. No language model ever interprets raw GR PDFs at payout time.
- **Zero Vendor Lock-In (DPGA Indicator 4):** Because the Scheme Policy boundary is protocol-driven, any state NIC team maintaining its own relational or REST calamity gazette service can swap in a custom adapter without modifying Gate 3 adjudication rules.

---

## 2. Gate 3 Data DHARA Verification Flow

```mermaid
flowchart TD
    A["Layer 3 Extracted Entities<br/>Vernacular District & Crop (Zero-PII)"]
    B["Canonical Taxonomy Normalization<br/>Hindi / Marathi / Punjabi to LGD Key"]
    C["Data DHARA Streamable HTTP MCP<br/>POST /mcp (JSON-RPC 2.0)"]
    D{"Published Season<br/>Dataset Found?"}
    E["Catalogue Auto-Discovery<br/>search_datasets + get_metadata"]
    F["Filtered Table Query<br/>get_table (exact equals + ILIKE fallback)"]
    G{"Active GR Row<br/>Covers District & Crop?"}
    H["Gate 3 Policy PASS<br/>Proceed to Beneficiary & Payout Rails"]
    I["Gate 3 Policy Exclusion<br/>Deterministic AUTO_REJECT"]
    J["Immutable Audit Trail<br/>Zero-PII Ledger History"]

    A --> B --> C --> D
    D -->|"Direct Dataset Match"| F
    D -->|"not_found"| E --> F
    F --> G
    G -->|"Active & Covered"| H --> J
    G -->|"Excluded / Inactive / Unnotified"| I --> J

    classDef ingress fill:#e8f0fe,stroke:#4c78a8,color:#172b4d,stroke-width:1.5px
    classDef security fill:#fff4dd,stroke:#c28a1a,color:#49330b,stroke-width:1.5px
    classDef intake fill:#e5f5f2,stroke:#3b8f83,color:#123c37,stroke-width:1.5px
    classDef governance fill:#eef2ff,stroke:#5968a8,color:#252b55,stroke-width:1.5px
    classDef approved fill:#e6f4ea,stroke:#4a8f5b,color:#173b20,stroke-width:1.5px
    classDef rejected fill:#fde8e8,stroke:#b94a48,color:#4a1515,stroke-width:1.5px
    classDef persistence fill:#f1eafe,stroke:#7955a1,color:#33214e,stroke-width:1.5px

    class A ingress
    class B intake
    class C,E,F governance
    class D,G security
    class H approved
    class I rejected
    class J persistence
```

---

## 3. Upstream Data DHARA MCP Wire Protocol Compliance

Verified directly against the upstream `Project-Dhara/Dhara` catalogue MCP server:

| Requirement | Wire Behavior Enforced by AgriStack DBT Core |
| :--- | :--- |
| **Endpoint Path** | `POST <SCHEME_POLICY_API_ENDPOINT>/mcp` using JSON-RPC `2.0` (`initialize`, `tools/list`, `tools/call`). |
| **Streamable HTTP `Accept` Header** | Sends `Accept: application/json, text/event-stream` on every request (mandatory for upstream FastMCP Streamable HTTP handlers; omitting either media type triggers `HTTP 406 Not Acceptable`). |
| **Response Framing** | Decodes both `application/json` envelopes (`json_response=True`) and `text/event-stream` (`data:` SSE frames), unwrapping `result.content[0].text` JSON payloads. |
| **Catalogue Tools** | Consumes all three published DHARA tools: `search_datasets`, `get_metadata`, and `get_table`. |
| **Dataset Resolution** | Uses `SCHEME_POLICY_DATASET_ID` when explicitly configured, or queries the active agricultural season ID (for example `KHARIF-2026`). On upstream `{"error": "not_found"}`, automatically queries `search_datasets` for the active season before failing closed. |
| **Vernacular & Case Resilience** | Normalizes regional scripts (for example Devanagari `नासिक` / `प्याज` or `करनाल` / `धान`) to canonical English/LGD names before querying `get_table` with `equals`, falling back once to case-insensitive `contains` (`ILIKE`) if exact-case matching returns zero rows. |
| **Fail-Closed Policy Invariants** | Rejects rows whose `status` / `notification_status` is `INACTIVE`, `EXPIRED`, `REVOKED`, `CLOSED`, or `SUSPENDED`, or whose `is_active` / `eligible` / `is_policy_covered` flag is false; rejects mismatched seasons; raises fail-closed errors on HTTP `401`/`403`, `422`, `5xx`, timeouts, or malformed schemas. |
| **Authentication Modes** | Supports all three upstream DHARA auth postures: open local demos (`MCP_HTTP_AUTH=off`, permitted **only** on loopback in non-production), static bearer tokens (`MCP_HTTP_AUTH=token` + `MCP_AUTH_TOKEN`), and Console Bearer JWTs (`MCP_HTTP_AUTH=jwt`). Production strictly requires a non-placeholder Bearer token/JWT. |

---

## 4. Sample Calamity GR Dataset & NMDS 2.0 Schema

Ready-to-upload Maharashtra, Haryana, and Punjab sample calamity Government Resolution seed files are bundled under `data/dhara_samples/`:

- **Tabular CSV Seed:** `data/dhara_samples/maharashtra_haryana_calamity_gr_kharif_2026.csv` (11 LGD-harmonized rows across Nashik, Pune, Solapur, Karnal, Hisar, Sangrur, and Barnala — including an intentionally `INACTIVE` Pune Onion row to verify negative policy exclusion).
- **NMDS 2.0 Metadata Manifest:** `data/dhara_samples/maharashtra_haryana_calamity_gr_kharif_2026.nmds_metadata.json`.

### Recommended Column Schema for Published GR Tables

| Column | Example Value | Role in Gate 3 Evaluation |
| :--- | :--- | :--- |
| `gr_notification_id` | `MH-SDRF-2026-NSK-01` | Gazette provenance reference for CAG auditability. |
| `state` / `state_lgd_code` | `Maharashtra` / `27` | MDDS / LGD state harmonization. |
| `district` / `district_lgd_code` | `Nashik` / `484` | Primary filter column queried via `get_table(column="district", ...)`. |
| `active_season` | `KHARIF-2026` | Verified against the active agricultural season to prevent cross-season leakage. |
| `crop_name` *(or `covered_crops`)* | `Onion` *(or `Onion, Soybean`)* | Matched against canonical crop taxonomy (English, Hinglish, Devanagari, Marathi, Punjabi). |
| `min_loss_threshold_pct` | `33.0` | Statutory MHA SDRF minimum crop-loss floor. |
| `sdrf_rate_per_ha_inr` | `17000` | Statutory per-hectare relief rate ceiling. |
| `status` / `is_active` | `ACTIVE` / `true` | Must be active; `INACTIVE`, `REVOKED`, or `false` fails closed to `POLICY_EXCLUSION`. |

---

## 5. Verification & Deployment Recipes

### 5.1 Zero-Dependency Local Self-Test (No Docker Required)

Validates the full FastMCP Streamable HTTP handshake (`Accept` header check, `initialize`, `tools/list`, `search_datasets` auto-discovery, `get_metadata`, and positive/vernacular/negative `get_table` checks) over real localhost TCP sockets using the bundled Maharashtra/Haryana/Punjab sample CSV:

```bash
PYTHONPATH=. .venv/bin/python scripts/verify_dhara_mcp_integration.py --self-test
```

### 5.2 Connecting to a Local `Project-Dhara/Dhara` Instance

1. Start `Project-Dhara/Dhara` locally (note: if running on the same workstation as AgriStack DBT Core on port `8000`, expose DHARA's backend on port `8010`, e.g. `uvicorn main:app --host 127.0.0.1 --port 8010`).
2. Upload and publish `data/dhara_samples/maharashtra_haryana_calamity_gr_kharif_2026.csv` through the Data DHARA catalogue workflow (attaching the NMDS 2.0 metadata from the companion JSON manifest).
3. Run the live MCP integration verifier against your running DHARA instance:

```bash
# Open local catalogue (upstream default MCP_HTTP_AUTH=off)
PYTHONPATH=. .venv/bin/python scripts/verify_dhara_mcp_integration.py \
  --endpoint http://127.0.0.1:8010 \
  --season KHARIF-2026

# Token-protected catalogue (upstream MCP_HTTP_AUTH=token + MCP_AUTH_TOKEN)
PYTHONPATH=. .venv/bin/python scripts/verify_dhara_mcp_integration.py \
  --endpoint http://127.0.0.1:8010 \
  --token "<MCP_AUTH_TOKEN>" \
  --dataset-id "<published-dataset-id>" \
  --season KHARIF-2026
```

4. Launch the interactive AgriStack E2E Sandbox wired live to your Data DHARA `/mcp` server:

```bash
PYTHONPATH=. .venv/bin/python scripts/run_e2e_webapp.py \
  --live-dhara \
  --dhara-endpoint http://127.0.0.1:8010 \
  --dhara-dataset-id "<published-dataset-id>"
```

Check the startup banner for `Data DHARA Policy MCP : LIVE` and `Data DHARA Connectivity : REACHABLE`, then open `http://127.0.0.1:8000/debugger` after submitting a claim to confirm the Gate 3 Scheme Policy step executed in `LIVE` mode.

### 5.3 Production NIC / MeghRaj / MoSPI Deployment

```bash
ENVIRONMENT=production
SCHEME_POLICY_API_ENDPOINT=https://dhara-mcp.mospi.gov.in
SCHEME_POLICY_API_KEY=<vault-managed-bearer-token-or-jwt>
SCHEME_POLICY_DATASET_ID=<published-seasonal-gr-dataset-id>
SCHEME_POLICY_TIMEOUT_SECONDS=3.0
```

In `ENVIRONMENT=production`, `SCHEME_POLICY_API_ENDPOINT` and a non-placeholder `SCHEME_POLICY_API_KEY` are strictly mandatory; open unauthenticated mode and offline fake fallbacks are disabled fail-closed.
