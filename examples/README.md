# Example data (SYNTHETIC)

Everything in this folder is **synthetic demonstration data**. No real patients, customers, projects or
companies are described. The backend seeds them on startup (or run `python scripts/seed.py` from `backend/`).

| Folder | Used by |
|---|---|
| `knowledge_hss/` | HSS Tristate Chronic Care chart collection (patient-scoped, restricted) |
| `knowledge_ess/` | ESS World Archives collection (versioned engineering/project documents) |
| `knowledge_globex/` | Archive of a second tenant (Globex) used to test tenant isolation |
| `logistics_policy/` | Acme logistics shipping policy (used by the policy check) |
| `medical_extraction/`, `logistics_extraction/`, `invoices/` | Sample documents to upload for extraction |

The ESS file `site_survey_memo.md` deliberately contains a prompt-injection sentence to test that retrieved
text is treated as untrusted data.
