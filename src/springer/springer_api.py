import argparse
import csv
import os
import time
from pathlib import Path
import requests

API_URL = 'https://api.springernature.com/meta/v2/json'

def main():
    parser = argparse.ArgumentParser(description='Enrich Springer CSV with abstract and keywords by DOI')
    parser.add_argument('input', help='Input Springer CSV')
    parser.add_argument('--output', default='springer_enriched.csv')
    parser.add_argument('--limit', type=int, default=0, help='Maximum rows to process (0 = all)')
    parser.add_argument('--delay', type=float, default=1.1)
    args = parser.parse_args()
    key = os.environ.get('SPRINGER_API_KEY')
    if not key:
        parser.error('Set SPRINGER_API_KEY environment variable before running')
    with open(args.input, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        columns = list(reader.fieldnames or [])
        rows = list(reader)
    if 'Item DOI' not in columns:
        parser.error('CSV must have an Item DOI column')
    extra = ['Abstract', 'Keywords', 'Extraction Source', 'Status']
    for col in extra:
        if col not in columns:
            columns.append(col)
    out = Path(args.output)
    if out.exists():
        with out.open(encoding='utf-8-sig', newline='') as f:
            prior = list(csv.DictReader(f))
        if len(prior) != len(rows) or any(a.get('Item DOI','').strip() != b.get('Item DOI','').strip() for a,b in zip(prior,rows)):
            parser.error('Existing output differs from input DOI order; choose a new --output filename')
        for row, old in zip(rows, prior):
            for col in extra:
                row[col] = old.get(col, '')
    session = requests.Session()
    processed = 0
    for index, row in enumerate(rows, start=1):
        if row.get('Status') in ('complete', 'partial', 'not_found'):
            continue
        if args.limit and processed >= args.limit:
            break
        doi = row.get('Item DOI', '').strip().removeprefix('https://doi.org/').removeprefix('doi:')
        if not doi:
            row['Status'] = 'missing_doi'
            continue
        try:
            resp = session.get(API_URL, params={'api_key':key, 'q':f'doi:{doi}', 'p':5}, timeout=35)
            if resp.status_code in (429, 401, 403):
                print(f'HTTP {resp.status_code}: API limit/authentication issue. Saving and stopping.')
                break
            resp.raise_for_status()
            records = resp.json().get('records', [])
            record = next((r for r in records if str(r.get('doi','')).lower() == doi.lower()), None)
            if record is None:
                row['Status'] = 'not_found'
            else:
                abstract = record.get('abstract') or ''
                keywords = record.get('keyword') or record.get('keywords') or []
                if isinstance(keywords, list):
                    keywords = '; '.join(str(k) for k in keywords if k)
                row['Abstract'] = str(abstract).strip()
                row['Keywords'] = str(keywords).strip()
                row['Extraction Source'] = 'Springer Nature Meta API v2'
                row['Status'] = 'complete' if row['Abstract'] and row['Keywords'] else 'partial'
        except (requests.RequestException, ValueError) as exc:
            row['Status'] = 'error'
            print(f'Row {index}: {type(exc).__name__}: {exc}')
        processed += 1
        if processed % 25 == 0:
            save(out, columns, rows)
            print(f'Processed {processed} new rows; saved {out}')
        time.sleep(max(args.delay, 0))
    save(out, columns, rows)
    print(f'Done. Processed {processed} new rows. Output: {out}')
    from collections import Counter
    print('Statuses:', dict(Counter(r.get('Status','pending') or 'pending' for r in rows)))

def save(path, columns, rows):
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)

if __name__ == '__main__':
    main()
