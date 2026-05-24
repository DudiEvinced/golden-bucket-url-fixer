"""
Fix URL hash mismatches between Google Sheets and GCS annotation files.

Strategy:
1. Try encoding normalization (fast - just blob.exists() calls)
2. Group remaining by batch, scan each batch ONCE, match all URLs in that batch

Usage:
    python3 fix_url_hash_mismatch.py --csv /path/to/missing_urls.csv --output /path/to/fix_mapping.csv
"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from urllib.parse import unquote, unquote_plus

from google.cloud import storage


def create_hash(url: str) -> str:
    return hashlib.sha256(url.rstrip("/").encode("utf-8")).hexdigest()[:8]


def url_matches(sheet_url: str, json_url: str) -> bool:
    """Fuzzy match two URLs after normalization."""
    sheet_lower = unquote_plus(sheet_url).rstrip('/').lower()
    json_lower = unquote_plus(json_url).rstrip('/').lower()
    sheet_base = re.split(r'[?#]', sheet_lower)[0]
    json_base = re.split(r'[?#]', json_lower)[0]

    return (
        sheet_lower == json_lower or
        json_lower.startswith(sheet_lower) or
        sheet_lower.startswith(json_lower) or
        sheet_base == json_base
    )


def try_encoding_variants(url: str, bucket_obj, project: str):
    """Try URL normalizations - fast blob.exists() calls only."""
    original_hash = create_hash(url)
    variants = [
        ("unquote_plus", unquote_plus(url)),
        ("unquote", unquote(url)),
        ("strip_fragment", re.sub(r'#.*$', '', url)),
        ("unquote_plus+strip_fragment", re.sub(r'#.*$', '', unquote_plus(url))),
    ]

    for variant_name, variant_url in variants:
        variant_hash = create_hash(variant_url)
        if variant_hash == original_hash:
            continue
        blob_path = f"{project}/out/{variant_hash}.json"
        if bucket_obj.blob(blob_path).exists():
            return {
                'correct_hash': variant_hash,
                'json_path': f"gs://{bucket_obj.name}/{blob_path}",
                'issue_type': f'encoding_{variant_name}',
                'json_url': variant_url,
            }
    return None


def main():
    parser = argparse.ArgumentParser(description="Fix URL hash mismatches")
    parser.add_argument("--csv", required=True, help="Input CSV with 'url' and 'attempted_path' columns")
    parser.add_argument("--output", default=None, help="Output CSV path")
    parser.add_argument("--skip-scan", action='store_true', help="Skip slow batch scan")
    args = parser.parse_args()

    if args.output is None:
        args.output = os.path.join(os.path.dirname(args.csv), "url_fix_mapping.csv")

    urls_data = []
    with open(args.csv, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            url = row.get('url', '').strip()
            attempted_path = row.get('attempted_path', '').strip()
            if url and attempted_path:
                path_match = re.match(r'gs://([^/]+)/(.+)/out/([^/]+\.json)', attempted_path)
                if path_match:
                    bucket_name = path_match.group(1)
                    project = path_match.group(2)
                    urls_data.append((url, bucket_name, project))

    print(f"Loaded {len(urls_data)} URLs to fix")
    sys.stdout.flush()

    client = storage.Client()
    results = []
    need_scan = []  # (index_in_results, url, bucket_name, project)

    # Phase 1: Fast encoding checks
    print("\n--- Phase 1: Trying encoding variants ---")
    sys.stdout.flush()
    for idx, (url, bucket_name, project) in enumerate(urls_data, 1):
        expected_hash = create_hash(url)
        bucket_obj = client.bucket(bucket_name)

        result = {
            'sheet_url': url,
            'json_url': '',
            'expected_hash': expected_hash,
            'correct_hash': '',
            'project': project,
            'json_path': '',
            'issue_type': 'not_found',
        }

        fix = try_encoding_variants(url, bucket_obj, project)
        if fix:
            result.update(fix)
            print(f"  [{idx}] FIXED ({fix['issue_type']}): {expected_hash} -> {fix['correct_hash']}")
            sys.stdout.flush()
        else:
            need_scan.append((len(results), url, bucket_name, project))

        results.append(result)

    encoding_fixed = sum(1 for r in results if r['issue_type'].startswith('encoding'))
    print(f"\nPhase 1: {encoding_fixed} fixed, {len(need_scan)} need batch scan")
    sys.stdout.flush()

    # Phase 2: Group by batch, scan each batch ONCE
    if not args.skip_scan and need_scan:
        print(f"\n--- Phase 2: Batch scan ({len(need_scan)} URLs) ---")
        sys.stdout.flush()

        # Group by (bucket, project)
        batch_groups = defaultdict(list)
        for result_idx, url, bucket_name, project in need_scan:
            batch_groups[(bucket_name, project)].append((result_idx, url))

        print(f"  Grouped into {len(batch_groups)} batches")
        sys.stdout.flush()

        for batch_idx, ((bucket_name, project), url_list) in enumerate(batch_groups.items(), 1):
            print(f"\n  Batch {batch_idx}/{len(batch_groups)}: {project} ({len(url_list)} URLs to match)")
            sys.stdout.flush()

            bucket_obj = client.bucket(bucket_name)
            prefix = f"{project}/out/"
            blobs = list(bucket_obj.list_blobs(prefix=prefix))
            json_blobs = [b for b in blobs if b.name.endswith('.json')]
            print(f"    Found {len(json_blobs)} JSON files in batch, downloading...")
            sys.stdout.flush()

            # Download all JSONs in this batch and build a url->hash map
            batch_url_map = {}  # json_url -> (hash, blob_name)
            for i, blob in enumerate(json_blobs):
                if i % 10 == 0:
                    print(f"    Reading file {i+1}/{len(json_blobs)}...", end='\r')
                    sys.stdout.flush()
                try:
                    content = blob.download_as_text()
                    data = json.loads(content)
                    json_url = data.get('url', '')
                    if json_url:
                        file_hash = blob.name.split('/')[-1].replace('.json', '')
                        batch_url_map[json_url] = (file_hash, blob.name)
                except Exception:
                    continue

            print(f"    Loaded {len(batch_url_map)} URLs from batch                ")
            sys.stdout.flush()

            # Now match each missing URL against the batch
            for result_idx, sheet_url in url_list:
                matched = False
                for json_url, (file_hash, blob_name) in batch_url_map.items():
                    if url_matches(sheet_url, json_url):
                        results[result_idx].update({
                            'correct_hash': file_hash,
                            'json_path': f"gs://{bucket_name}/{blob_name}",
                            'issue_type': 'url_mismatch',
                            'json_url': json_url,
                        })
                        print(f"    MATCH: {sheet_url[:50]}... -> {file_hash} ({json_url[:60]}...)")
                        sys.stdout.flush()
                        matched = True
                        break
                if not matched:
                    print(f"    MISS:  {sheet_url[:50]}... -> genuinely missing")
                    sys.stdout.flush()

    # Write output
    with open(args.output, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=[
            'sheet_url', 'json_url', 'expected_hash', 'correct_hash',
            'project', 'json_path', 'issue_type'
        ])
        writer.writeheader()
        writer.writerows(results)

    # Summary
    fixed = sum(1 for r in results if r['issue_type'] != 'not_found')
    not_found = sum(1 for r in results if r['issue_type'] == 'not_found')
    encoding_fixes = sum(1 for r in results if r['issue_type'].startswith('encoding'))
    url_mismatches = sum(1 for r in results if r['issue_type'] == 'url_mismatch')

    print(f"\n{'='*60}")
    print(f"SUMMARY")
    print(f"{'='*60}")
    print(f"  Total URLs: {len(results)}")
    print(f"  Fixed: {fixed}")
    print(f"    - Encoding issues: {encoding_fixes}")
    print(f"    - URL mismatches: {url_mismatches}")
    print(f"  Not found (genuinely missing): {not_found}")
    print(f"\nOutput saved to: {args.output}")


if __name__ == "__main__":
    main()
