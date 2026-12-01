#!/usr/bin/env python3
"""Extract published abstracts and available keywords from JSTOR metadata records.

pip install requests beautifulsoup4
py jstor_abstract_extractor.py "jstor(in).csv" --output jstor_abstracts_keywords.csv --limit 10
py jstor_abstract_extractor.py "jstor(in).csv" --output jstor_abstracts_keywords.csv

Author-supplied keywords are kept separate from database subjects and OpenAlex
algorithmic keywords. No missing abstract/keyword is fabricated. No login bypass.
"""
import argparse
import csv
import html
import json
import re
import time
from pathlib import Path
from urllib.parse import quote
import requests
from bs4 import BeautifulSoup

HEADERS = {'User-Agent': 'JSTORAcademicMetadataEnricher/2.0'}
EXTRA = ['abstract', 'abstract_source', 'abstract_status', 'keywords', 'keywords_source', 'keywords_status']


def clean(value):
    return re.sub(r'\s+', ' ', html.unescape(BeautifulSoup(str(value or ''), 'html.parser').get_text(' ', strip=True))).strip()


def unique_keywords(values):
    seen, out = set(), []
    for value in values:
        for word in re.split(r'\s*[;,|]\s*', clean(value)):
            word = word.strip(' .')
            if word and word.casefold() not in seen:
                seen.add(word.casefold())
                out.append(word)
    return '; '.join(out)


def get_json(session, url):
    try:
        response = session.get(url, timeout=22)
        if response.ok:
            return response.json()
    except (requests.RequestException, ValueError):
        pass
    return {}


def crossref(session, doi):
    if not doi:
        return '', ''
    msg = get_json(session, 'https://api.crossref.org/works/' + quote(doi, safe='/')).get('message', {})
    # Crossref 'subject' is subject classification, NOT author-supplied keywords.
    return clean(msg.get('abstract', '')), unique_keywords(msg.get('subject') or [])


def openalex(session, doi):
    if not doi:
        return '', ''
    data = get_json(session, 'https://api.openalex.org/works/https://doi.org/' + quote(doi, safe='/'))
    inv = data.get('abstract_inverted_index') or {}
    positions = {pos: word for word, indexes in inv.items() for pos in indexes}
    abstract = clean(' '.join(positions[i] for i in sorted(positions)))
    # OpenAlex keywords are machine-assigned, not author-supplied.
    keywords = unique_keywords([x.get('display_name', '') for x in data.get('keywords', []) if x.get('display_name')])
    return abstract, keywords


def jstor_page(session, url):
    if not url:
        return '', ''
    if not url.startswith(('http://', 'https://')):
        url = 'https://' + url
    if not url.startswith(('https://www.jstor.org/', 'https://jstor.org/')):
        return '', ''
    try:
        response = session.get(url, timeout=25)
        if not response.ok:
            return '', ''
    except requests.RequestException:
        return '', ''
    soup = BeautifulSoup(response.text, 'html.parser')
    abstract = ''
    for attrs in ({'name': 'citation_abstract'}, {'name': 'dc.description'}, {'name': 'description'}, {'property': 'og:description'}):
        tag = soup.find('meta', attrs=attrs)
        if tag:
            value = clean(tag.get('content', ''))
            if len(value) >= 100 and not any(p in value.lower() for p in ('jstor is a digital library', 'read and download', 'explore millions of')):
                abstract = value
                break
    if not abstract:
        for selector in ('[data-testid="abstract"]', '#abstract', '.abstract'):
            tag = soup.select_one(selector)
            if tag and len(clean(str(tag))) >= 80:
                abstract = clean(str(tag))
                break
    keywords = []
    for tag in soup.find_all('meta'):
        key = (tag.get('name') or tag.get('property') or '').lower()
        if key in ('citation_keywords', 'citation_keyword', 'dc.subject', 'dc.subject.keyword', 'keywords', 'article:tag'):
            keywords.append(tag.get('content', ''))
    for selector in ('[data-testid="keywords"]', '.author-keywords', '#keywords', '.keywords'):
        for tag in soup.select(selector):
            value = clean(str(tag))
            value = re.sub(r'^(author[- ]supplied )?keywords\s*:?\s*', '', value, flags=re.I)
            keywords.append(value)
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            ld = json.loads(tag.string or tag.get_text())
            for obj in (ld if isinstance(ld, list) else [ld]):
                if isinstance(obj, dict):
                    k = obj.get('keywords', [])
                    keywords.extend(k if isinstance(k, list) else [k])
        except (ValueError, TypeError):
            pass
    return abstract, unique_keywords(keywords)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('input', type=Path)
    parser.add_argument('--output', type=Path, default=Path('jstor_abstracts_keywords.csv'))
    parser.add_argument('--all', action='store_true', help='Include records beyond peer-reviewed research articles')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--delay', type=float, default=1.0)
    parser.add_argument('--retry-missing', action='store_true', help='Retry records missing abstract or keywords')
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error("Input and output must differ")
    with args.input.open(encoding='utf-8-sig', errors='replace', newline='') as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        rows = list(reader)
    if not args.all:
        rows = [r for r in rows if r.get('content_type', '').strip().lower() == 'article'
                and r.get('content_subtype', '').strip().lower() == 'research-article'
                and r.get('review_required', '').strip().lower() == 'true']
    if args.limit is not None:
        rows = rows[:args.limit]
    columns = list(dict.fromkeys(fields + EXTRA))
    def key(row):
        return row.get('item_id') or row.get('ithaka_doi') or row.get('url')
    done = {}
    if args.output.exists():
        with args.output.open(encoding='utf-8-sig', newline='') as f:
            done = {key(r): r for r in csv.DictReader(f) if key(r)}
    session = requests.Session()
    session.headers.update(HEADERS)
    for idx, row in enumerate(rows, 1):
        k = key(row)
        previous = done.get(k, {})
        if previous and 'keywords_status' in previous and not (args.retry_missing and (previous.get('abstract_status') != 'found' or previous.get('keywords_status') != 'found')):
            print(f'[{idx}/{len(rows)}] SKIP {row.get("title", "")[:55]}', flush=True)
            continue
        doi = (row.get('ithaka_doi') or '').strip()
        abstract = previous.get('abstract', '')
        if abstract == 'no abstract':
            abstract = ''
        abstract_source = previous.get('abstract_source', '') if abstract else ''
        keywords = previous.get('keywords', '')
        if keywords == 'no keywords':
            keywords = ''
        keywords_source = previous.get('keywords_source', '') if keywords else ''
        # JSTOR page keywords are candidates; verify author provenance manually.
        page_a, page_k = jstor_page(session, (row.get('url') or '').strip())
        if page_a and not abstract:
            abstract, abstract_source = page_a, 'JSTOR page'
        if page_k:
            keywords, keywords_source = page_k, 'JSTOR page metadata'
        time.sleep(args.delay)
        if not abstract or not keywords:
            cross_a, cross_subjects = crossref(session, doi)
            if cross_a and not abstract:
                abstract, abstract_source = cross_a, 'Crossref'
            time.sleep(args.delay)
        else:
            cross_subjects = ''
        if not abstract or not keywords:
            alex_a, alex_k = openalex(session, doi)
            if alex_a and not abstract:
                abstract, abstract_source = alex_a, 'OpenAlex'
            time.sleep(args.delay)
        enriched = dict(row)
        enriched.update(abstract=abstract or 'no abstract', abstract_source=abstract_source or 'none',
                        abstract_status='found' if abstract else 'not_found',
                        keywords=keywords or 'no keywords', keywords_source=keywords_source or 'none',
                        keywords_status='found' if keywords else 'not_found')
        done[k] = enriched
        with args.output.open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(done[key(x)] for x in rows if key(x) in done)
        print(f'[{idx}/{len(rows)}] abstract={enriched["abstract_status"]} keywords={enriched["keywords_status"]} | {row.get("title", "")[:60]}', flush=True)
    print('Saved:', args.output, '| records:', len(rows), '| abstracts:', sum(done.get(key(r), {}).get('abstract_status') == 'found' for r in rows), '| keywords:', sum(done.get(key(r), {}).get('keywords_status') == 'found' for r in rows))

if __name__ == '__main__':
    main()
