# Ridgeline Quote Desk

Turns customer RFQs (emails, forwarded chains, PDFs, spreadsheets, photos) into structured quote lines matched to Ridgeline part numbers, with a confidence score and a review flag on every line. It never outputs prices.

## Repository

https://github.com/TTbrazilian/ridgeline-quote-desk

| Path | Purpose |
|---|---|
| `quote_desk/schema.py` | Pydantic v2 output models (`RFQ`, `Line`) |
| `quote_desk/data.py` | Loads `products.csv`, `cross_reference.csv`, `customers.csv` once (no `list_price`) |
| `quote_desk/extract_text.py` | Emails and forwarded chains; shared quantity/unit parser |
| `quote_desk/extract_pdf.py`, `extract_xlsx.py`, `tables.py` | Table extraction for PDF and Excel |
| `quote_desk/matching.py`, `config.py` | Matching cascade, confidence, review threshold |
| `run_pipeline.py` | `rfqs/*` → `outputs/<rfq>.json` |
| `evaluate.py` | The only file that reads `answer_key/`; writes `evaluation/results.json` |

## How to Run

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python run_pipeline.py             # writes outputs/*.json and prints a summary table
python evaluate.py                 # scores rfq_01..03, writes evaluation/results.json
python check_submission.py         # format checks + submission zip
```

No API key is needed: this version makes no LLM calls.

## Approach

**Extraction per format.** Each file goes to an extractor chosen by its extension, and every extractor returns the same `RFQ` model.
- **Text** (`.txt`): strips headers, forward markers, greetings and signatures, then finds item lines (bullets, numbered lines, quantity + item). It parses `20 ea X`, `X x 3`, `X, 2 boxes`, `X - qty 24`, and similar.
- **PDF**: reads `pdfplumber` tables first, mapping columns by header name. If there is no table, it falls back to the text parser.
- **Excel** (`.xlsx`): finds the header row within the first 15 rows and reads until the first empty row. Rows with no quantity and no part (e.g. "Deliver to… Dock closes 2pm") go to `non_item_rows`.
- **Photos**: stubbed until OCR or a vision model is added.

The customer is identified by matching the names in `customers.csv`, including in email domains.

**Matching cascade** (first hit wins):
1. References to a previous order ("same as last order"): no part, sent to a human.
2. A Ridgeline number (`RL######`) that exists in the catalog → 0.99.
3. A competitor part in `cross_reference.csv` → 0.95. Discontinued parts follow `replaced_by` (0.85, flag `discontinued_replaced`), and cross-reference notes such as "pkg qty differs" become a flag.
4. "Same as above but 1/2\"": swaps the size in the referenced line's product description and matches that (capped at 0.75).
5. Description match: rapidfuzz `token_set_ratio` on normalized text, adjusted for sizes and specs the line and product share (6204, A42, 1/2-13, 3hp, size L). A near-tie between the top two candidates lowers confidence and adds `ambiguous_match`; a score below 60 gives `not_carried`.

If the line gives no unit, the catalog unit is used. Box, case or pack units are flagged, so that "300 bolts" doesn't silently become 300 boxes.

**Key decision: flag, don't guess.** Whenever the input is ambiguous, the pipeline leaves the field empty and adds a flag instead of picking a plausible answer. This covers unreadable quantities, a competitor part that maps to two Ridgeline parts, references to previous orders, unit conflicts, and near-ties. A wrong part on an auto-approved line costs far more than one more line in the review queue.

**No LLM in this version.** The cascade is deterministic, so it is reproducible and auditable. The production LLM step (for unmatched descriptions and photos) will use **Claude on AWS Bedrock, `us-east-1`**, which keeps customer data in the US. LLM matches will use `match_method: "llm"` and will always go to review.

## Evaluation

`evaluate.py` compares `outputs/` with `answer_key/` for rfq_01–03 (19 expected lines, 17 of them with a part). Predicted and expected lines are paired by line number, provided the `as_written` texts are similar (rapidfuzz ≥ 60). Otherwise each expected line is paired with the most similar unused predicted line.

| Metric | How it is computed | Result |
|---|---|---|
| `extraction_accuracy` | expected lines whose quantity **and** unit both match ÷ expected lines | 1.00 |
| `match_precision` | correct parts ÷ predicted lines that have a part | 1.00 (17/17) |
| `match_recall` | correct parts ÷ expected lines that have a part | 1.00 (17/17) |
| `flag_accuracy` | expected flags present on the paired predicted line ÷ expected flags | 1.00 (3/3) |
| `auto_approved_precision` | precision on lines with `needs_review = false` | 1.00 (3 lines) |
| `review_rate` | lines with `needs_review = true` ÷ predicted lines | 0.84 (16/19) |

**Threshold: `THRESHOLD = 1.00`** (`quote_desk/config.py`). A line goes to review if its confidence is below the threshold or it carries any flag.

| threshold | 0.5–0.7 | 0.8 | 0.85–0.95 | **1.0** |
|---|---|---|---|---|
| review rate | 26% | 32% | 37% | **84%** |
| auto-approved precision | 100% | 100% | 100% | **100%** |

Precision is 100% at every threshold, so 19 lines are not enough evidence to justify auto-approving more. At 1.0 everything except perfect-score lines goes to review. That costs little here because a person approves every quote anyway. Two caveats:
- At 1.0, the only lines that skip review are description matches that score a perfect 1.00, not the exact part-number matches (0.99 and 0.95).
- Once the eval set is larger, the threshold should come down to where auto-approved precision starts to drop.

**Growing the eval set.**
- Every reviewer correction in production becomes a labeled line (`as_written`, quantity, unit, correct part, flags).
- Add the remaining samples (rfq_04 to 06) to the answer key, and new RFQ formats as customers send them.
- Re-run the threshold sweep on each release, and track precision per match method.

## Production

```mermaid
graph TD
    IN["Email inbox"] --> Q["Intake queue"]
    Q --> RT{"Format router"}
    RT -->|".txt / email body"| TX["Text parser"]
    RT -->|".pdf"| PD["PDF table parser"]
    RT -->|".xlsx"| XL["XLSX parser"]
    RT -->|"image"| OCR["Vision OCR"]
    RT -->|"unknown format"| HQ["Human queue"]

    TX --> EX["Extraction + Pydantic validation"]
    PD --> EX
    XL --> EX
    OCR --> EX
    EX -->|"failure"| HQ
    HQ --> AL["Alert"]

    subgraph CASCADE["Matching cascade"]
        M1["RL number"] -->|"no hit"| M2["Cross-reference"]
        M2 -->|"no hit"| M3["Description match"]
        M3 -->|"low score"| M4["Optional LLM: Bedrock us-east-1"]
    end

    EX -->|"valid"| M1
    CASCADE --> CF{"Confidence + threshold"}
    CF -->|"auto-approved or needs review"| RV["Reviewer UI: human approves every quote"]
    HQ -.->|"manual entry"| RV
    ERP[("ERP: prices pulled, never generated")] --> RV
    RV -->|"approved"| SND["Approved quote sent by human"]

    RV -->|"corrections"| FB[("Feedback store")]
    FB --> XR["Cross-reference updates"]
    FB --> EV["Eval set"]
    XR -.-> M2

    MON["Monitoring dashboard"]
    CF -.-> MON
    RV -.-> MON
    AL -.-> MON
```

**1. Intake & routing**
- The quotes mailbox feeds a durable queue. Each attachment becomes an RFQ job, with an idempotency key so retries never create a duplicate quote.
- The router dispatches by detected file type, not just the extension. Unknown formats go straight to the human queue.

**2. Extraction & validation**
- The extractors run in this version. Photos go to vision OCR (Claude on Bedrock `us-east-1`).
- Every output is validated with Pydantic before matching. On failure, the original document goes to the human queue and an alert fires.

**3. Matching**
- The deterministic cascade runs first (RL number, then cross-reference, then description). The LLM runs only on what the cascade leaves unmatched, and only picks from catalog candidates, so it cannot invent a part number.
- All LLM calls go through AWS Bedrock in `us-east-1`, with no data leaving the US. Every LLM match is sent to review.

**4. Human review & pricing**
- A person approves every quote, and the threshold only decides which lines are pre-checked in the reviewer UI. Flags and notes are shown inline.
- Prices are pulled from the ERP at review time and are never generated or stored by the pipeline. Only a human sends the quote.

**5. Failures, feedback & monitoring**
- Reviewer corrections go into a feedback store. They become proposed cross-reference rows (applied after approval) and new eval-set lines.
- The dashboard tracks review rate, correction rate per match method, human-queue backlog, extraction failures and LLM cost and latency, with alerts on spikes.
