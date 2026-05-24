# Golden Bucket URL Fixer

Diagnose and fix URL hash mismatches between Google Sheets and GCS annotation files in the golden bucket annotation pipeline.

## Problem

The annotation tool hashes URLs to create filenames in GCS (`sha256(url)[:8].json`). When the URL in the Google Sheet differs even slightly from what the annotation tool processed (encoding, truncation, query params), the hash won't match and the annotation appears "missing".

## What It Covers

| Issue | Cause | Example |
|-------|-------|---------|
| **Encoding mismatch** | `%2C` vs `,`, `+` vs `%20` | Same URL, different percent-encoding |
| **URL truncation** | Sheet URL missing query params | `?tab=personal` stripped |
| **URL modification** | Annotation tool redirected | Base path same, full URL different |
| **Genuinely missing** | Never annotated | No JSON anywhere in batch |
| **Wrong batch** | Assigned to wrong batch | File exists in different batch |
| **Corrupted JSON** | Invalid file | Parse error or missing fields |
| **Missing artifacts** | Partial annotation | Frame/evdom files missing |

## Usage

### Prerequisites

```bash
pip install google-cloud-storage
```

Requires GCS access to `gs://vp-datasets-prototype/`.

### Step 1: Run the fixer script

```bash
python3 scripts/fix_url_hash_mismatch.py \
  --csv /path/to/missing_urls.csv \
  --output /path/to/fix_mapping.csv
```

**Input CSV format** (columns: `url`, `attempted_path`):
```csv
url,attempted_path
https://www.example.com/page,gs://vp-datasets-prototype/batch1_v3.1/out/abc12345.json
```

### Step 2: Review the output

The output CSV categorizes each URL:

| `issue_type` | Meaning |
|-------------|---------|
| `encoding_*` | Hash mismatch due to URL encoding — fixable |
| `url_mismatch` | Found via fuzzy match in batch — fixable |
| `not_found` | Genuinely missing from GCS |

### Step 3: Apply fixes

- **Encoding/truncation**: Update the Google Sheet URL to match the JSON's `url` field
- **Genuinely missing**: Re-annotate or remove from sheet

## How It Works

1. **Phase 1 (fast)**: Tries encoding normalizations (`unquote_plus`, `unquote`, strip fragment) and checks if the re-hashed file exists via `blob.exists()`
2. **Phase 2 (thorough)**: Groups remaining URLs by batch, downloads all JSONs in each batch, and fuzzy-matches against sheet URLs

## Hash Function

```python
def create_page_url_hash(url: str) -> str:
    url = url.rstrip("/")
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
```

No URL normalization — hashes the raw string. Any encoding difference = different hash.

## Useful GCS Commands

```bash
# Check if a hash exists
gcloud storage ls "gs://vp-datasets-prototype/{batch}/out/{hash}.json"

# Read the URL from a JSON
gcloud storage cat "gs://vp-datasets-prototype/{batch}/out/{hash}.json" | \
  python3 -c "import sys,json; print(json.load(sys.stdin).get('url',''))"

# Hash a URL locally
python3 -c "import hashlib; print(hashlib.sha256('YOUR_URL'.rstrip('/').encode()).hexdigest()[:8])"
```

## AI Skill

This repo also works as a [Cursor skill](https://docs.cursor.com/context/skills). The `SKILL.md` file contains the full diagnostic workflow that an AI assistant can follow.
