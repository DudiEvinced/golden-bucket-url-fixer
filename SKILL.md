---
name: golden-bucket-url-fixer
description: Diagnose and fix any issue with the golden bucket annotation pipeline. Use when annotation JSONs are missing, URLs don't match expected files, artifacts (frame, evdom, parsed) are incomplete, or when the build_golden_bucket script fails to find files. Covers URL hash mismatches, encoding issues, truncation, missing artifacts, corrupted files, and wrong batch assignments.
---

# Golden Bucket Diagnostic & Fixer

## Purpose

General-purpose tool for diagnosing and resolving **any** issue in the golden bucket annotation pipeline. Not limited to URL hash mismatches — covers all failure modes.

## Issue Types Covered

| # | Issue | Cause | Detection |
|---|-------|-------|-----------|
| 1 | **URL encoding mismatch** | `%2C` vs `,`, `+` vs `%20` in URL | Hash differs, file exists under different hash |
| 2 | **URL truncation** | Sheet URL missing query params or fragment | e.g. `?tab=personal` stripped |
| 3 | **URL modification** | Annotation tool navigated/redirected to different URL | Base path same but full URL different |
| 4 | **Genuinely missing** | Annotation tool never processed the URL | No matching JSON anywhere in batch |
| 5 | **Wrong batch** | URL assigned to wrong batch in sheet | File exists in different batch folder |
| 6 | **Corrupted JSON** | File exists but invalid JSON or missing fields | Parse error or missing `url`/`screenshot_file_name` |
| 7 | **Missing artifacts** | Annotation JSON exists but frame/evdom missing | `screenshot_file_name` or `page_json_result` points to non-existent file |
| 8 | **Duplicate URLs** | Same URL processed multiple times | Multiple hashes for same base URL |

## Diagnostic Workflow

### Step 1: Check what's missing

```bash
cd /Users/dudimazia/Documents/rep/datasets/data_flow
python3 -m projects.demo.evaluation.build_golden_bucket.run_urls_with_logs \
  --csv /path/to/urls.csv \
  --output_dir /path/to/output
```

Output: per-URL txt log + `00_summary.csv` showing which artifacts exist/missing.

### Step 2: Diagnose root cause

Run the fixer script:

```bash
python3 ~/.cursor/skills/golden-bucket-url-fixer/scripts/fix_url_hash_mismatch.py \
  --csv /path/to/missing_urls.csv \
  --output /path/to/fix_mapping.csv
```

Resolution strategies (in order of speed):
1. **Encoding normalization** — `unquote_plus(url)`, `unquote(url)`, strip fragment → re-hash → check exists
2. **Batch folder scan** — download all JSONs in `{project}/out/`, compare `url` field with fuzzy matching

### Step 3: Manual investigation for unresolved

For URLs the script can't fix, use these GCS commands:

```bash
# Check if hash exists in expected batch
gcloud storage ls "gs://vp-datasets-prototype/{batch}/out/{hash}.json"

# Search entire bucket for a hash
gsutil ls -r "gs://vp-datasets-prototype/" | grep {hash}

# Read URL field from a JSON
gcloud storage cat "gs://vp-datasets-prototype/{batch}/out/{hash}.json" | \
  python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('url',''))"

# Check what URL a known hash maps to
gcloud storage cat "gs://vp-datasets-prototype/{batch}/out/{hash}.json" | \
  python3 -c "
import sys,json
d=json.load(sys.stdin)
print(f\"url: {d.get('url','')}\")
print(f\"screenshot: {d.get('screenshot_file_name','')}\")
print(f\"page_json: {d.get('page_json_result','')}\")
print(f\"image_width: {d.get('image_width','')}\")
"

# List all files in a batch out folder
gcloud storage ls "gs://vp-datasets-prototype/{batch}/out/"

# Hash a URL to check what hash it produces
python3 -c "
import hashlib
from urllib.parse import unquote_plus
url = 'YOUR_URL_HERE'
h = hashlib.sha256(url.rstrip('/').encode('utf-8')).hexdigest()[:8]
h2 = hashlib.sha256(unquote_plus(url).rstrip('/').encode('utf-8')).hexdigest()[:8]
print(f'As-is: {h}')
print(f'Decoded: {h2}')
"
```

## Key Architecture

```
Google Sheet (URL) → create_page_url_hash(url) → {hash}.json lookup in GCS
                                                          ↓
                              Source: gs://vp-datasets-prototype/{batch}/out/{hash}.json
                              Golden: gs://vp_datasets/projects/auditor/Eval_final/{dest}/Final_Annotated_Jsons/{hash}.json
```

### Hash Function (hash_utils.py)

```python
def create_page_url_hash(url: str) -> str:
    url = url.rstrip("/")
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
```

**No URL normalization** — hashes the raw string. Any encoding difference = different hash.

### Annotation JSON structure

```json
{
  "url": "the URL the tool actually processed",
  "screenshot_file_name": "https://storage.googleapis.com/bucket/path/to/screenshot.jpg",
  "page_json_result": "https://storage.googleapis.com/bucket/path/to/page.json",
  "image_width": 1920,
  "image_height": 1080,
  "pageAnnotation": [...],
  ...
}
```

## Config Files

| File | Purpose |
|------|---------|
| `data_flow/projects/demo/evaluation/helpers/hash_utils.py` | Hash function |
| `data_flow/projects/demo/evaluation/config/config.py` | Bucket/sheet/dest config |
| `data_flow/projects/demo/evaluation/build_golden_bucket/build_golden_bucket.py` | Main pipeline |
| `data_flow/projects/demo/evaluation/build_golden_bucket/run_urls_with_logs.py` | Per-URL checker |

## Fix Options

| Issue Type | Fix |
|-----------|-----|
| Encoding/truncation | Update sheet URL to match JSON's `url` field |
| Genuinely missing | URL needs to be re-processed by annotation tool |
| Wrong batch | Move row to correct batch in sheet, or find file in correct batch |
| Corrupted JSON | Re-run annotation tool for that URL |
| Missing artifacts | Check if source screenshot/evdom still exists, re-copy if needed |

## Buckets

- **Source**: `gs://vp-datasets-prototype/` — raw annotation output (organized by batch)
- **Golden**: `gs://vp_datasets/projects/auditor/Eval_final/{dest}/` — curated final dataset
