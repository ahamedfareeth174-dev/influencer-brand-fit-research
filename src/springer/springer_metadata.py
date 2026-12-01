"""Enrich a Springer Nature CSV with abstracts and keywords from public article pages.

Usage: py springer_playwright.py "SearchResults (2).csv" --limit 10 --headed
       py springer_playwright.py "SearchResults (2).csv"
"""
import argparse
import csv
import re
import time
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

EXTRA = ['Abstract', 'Keywords', 'Extraction Source', 'Scrape Status', 'Scrape Error', 'Volume Issue Status', 'Journal Volume', 'Journal Issue']
ABSTRACT_SELECTORS = [
    'section#Abs1 .c-article-section__content',
    'section#Abs1',
    'section[aria-labelledby="Abs1"]',
    'section[data-title="Abstract"]',
    '#Abs1-content',
    '.c-article-section__content',  # only if inside an abstract section (handled separately)
]
KEYWORD_SELECTORS = [
    'section[aria-labelledby="keywords"]',
    'section#Keywords',
    'div.c-article-subject-list',
    'ul.c-article-subject-list',
    '[data-test="article-keywords"]',
]

def normalize(s):
    return re.sub(r'\s+', ' ', s or '').strip()

def extract(page):
    # Read structured citation metadata first, then fall back to visible content.
    data = page.evaluate('''() => {
      const metas = [...document.querySelectorAll('meta')];
      const find = (...names) => metas.filter(m => names.includes((m.getAttribute('name') || m.getAttribute('property') || '').toLowerCase())).map(m => m.content || '').filter(Boolean);
      return {abstract: find('citation_abstract', 'dc.description', 'description'),
              keywords: find('citation_keywords', 'keywords', 'dc.subject')};
    }''')
    # Generic description is often a teaser, so prefer citation_abstract or visible abstract.
    abstract = ''
    citation = page.locator('meta[name="citation_abstract"]')
    if citation.count():
        abstract = normalize(citation.first.get_attribute('content'))
    if not abstract:
        for selector in ABSTRACT_SELECTORS[:4]:
            loc = page.locator(selector)
            if loc.count():
                text = normalize(loc.first.inner_text(timeout=3000))
                text = re.sub(r'^Abstract\s*', '', text, flags=re.I)
                if len(text) > 40:
                    abstract = text
                    break
    if not abstract:
        # Springer commonly nests the abstract in a section whose heading is Abstract.
        loc = page.locator('section').filter(has=page.get_by_role('heading', name=re.compile(r'^Abstract$', re.I)))
        if loc.count():
            abstract = normalize(loc.first.inner_text(timeout=3000))
            abstract = re.sub(r'^Abstract\s*', '', abstract, flags=re.I)

    keywords = []
    for value in data['keywords']:
        keywords.extend(re.split(r'\s*[;,]\s*', value))
    if not keywords:
        for selector in KEYWORD_SELECTORS:
            loc = page.locator(selector)
            if loc.count():
                keywords = [normalize(x) for x in loc.first.locator('li, a').all_inner_texts()]
                if not keywords:
                    keywords = re.split(r'\s*[;\n]\s*', loc.first.inner_text(timeout=3000))
                break
    if not keywords:
        # Keyword lists are often in a section with the heading 'Keywords'.
        loc = page.locator('section').filter(has=page.get_by_role('heading', name=re.compile(r'^Keywords$', re.I)))
        if loc.count():
            keywords = [normalize(x) for x in loc.first.locator('li').all_inner_texts()]
            if not keywords:
                keywords = re.split(r'\s*[;\n]\s*', loc.first.inner_text(timeout=3000))
    cleaned = []
    for item in keywords:
        item = re.sub(r'^Keywords\s*', '', normalize(item), flags=re.I).strip(' ;,')
        if item and item.lower() not in {x.lower() for x in cleaned}:
            cleaned.append(item)
    return abstract, '; '.join(cleaned)

def extract_volume_issue(page):
    """Read citation metadata first; leave absent bibliographic values blank."""
    return page.evaluate("""() => {
      const meta = name => (document.querySelector(`meta[name="${name}"]`)?.content || '').trim();
      let volume = meta('citation_volume');
      let issue = meta('citation_issue');
      // Springer sometimes supplies these in JSON-LD instead of citation tags.
      for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
        try {
          const raw = JSON.parse(script.textContent);
          const stack = Array.isArray(raw) ? [...raw] : [raw];
          while (stack.length) {
            const obj = stack.pop();
            if (!obj || typeof obj !== 'object') continue;
            if (Array.isArray(obj['@graph'])) stack.push(...obj['@graph']);
            if (!volume && obj.volumeNumber != null) volume = String(obj.volumeNumber).trim();
            if (!issue && obj.issueNumber != null) issue = String(obj.issueNumber).trim();
            if (obj.isPartOf && typeof obj.isPartOf === 'object') stack.push(obj.isPartOf);
          }
        } catch (_) {}
      }
      return {volume, issue};
    }""")

def save(path, rows, fields):
    temp = path.with_suffix(path.suffix + '.tmp')
    with temp.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)

def main():
    p = argparse.ArgumentParser(description='Extract Springer abstracts and keywords using Playwright')
    p.add_argument('input', help='Input CSV from Springer')
    p.add_argument('--output', default='springer_playwright_enriched.csv')
    p.add_argument('--limit', type=int, default=0, help='Process at most N pending articles (0 = all)')
    p.add_argument('--headed', action='store_true', help='Show browser window')
    p.add_argument('--delay', type=float, default=2.0, help='Seconds between article requests')
    p.add_argument('--metadata-only', action='store_true', help='Only fill volume and issue; preserve all existing abstracts and keywords')
    p.add_argument('--retry-errors', action='store_true', help='Retry rows previously marked HTTP_ERROR, TIMEOUT or ERROR')
    args = p.parse_args()
    inp, out = Path(args.input), Path(args.output)
    if inp.resolve() == out.resolve():
        p.error('Input and output must be different files')
    with inp.open(newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    if not {'URL', 'Item DOI'}.intersection(fields):
        p.error('CSV needs a URL or Item DOI column')
    fields = fields + [x for x in EXTRA if x not in fields]
    if out.exists():
        with out.open(newline='', encoding='utf-8-sig') as f:
            prior = list(csv.DictReader(f))
        if len(prior) != len(rows) or any(a.get('Item DOI') != b.get('Item DOI') for a, b in zip(prior, rows)):
            p.error('Existing output does not match input order/DOIs; use a different --output filename')
        rows = prior
        print(f'Resuming {len(rows)} existing rows')
    done = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed)
        context = browser.new_context(locale='en-US', viewport={'width': 1280, 'height': 900})
        page = context.new_page()
        for idx, row in enumerate(rows, 1):
            status = row.get('Scrape Status', '')
            if row.get('Volume Issue Status') and (args.metadata_only or status) and not args.retry_errors:
                continue
            if args.limit and done >= args.limit:
                break
            url = (row.get('URL') or '').strip()
            doi = (row.get('Item DOI') or '').strip()
            if not url and doi:
                url = f'https://link.springer.com/article/{doi}'
            if not urlparse(url).scheme in ('https', 'http'):
                row.update({'Volume Issue Status': 'NO_URL'})
                if not args.metadata_only: row.update({'Scrape Status': 'NO_URL', 'Scrape Error': 'Missing valid URL'})
            else:
                try:
                    response = page.goto(url, wait_until='domcontentloaded', timeout=45000)
                    page.wait_for_timeout(1000)
                    http_status = response.status if response else None
                    if http_status and http_status >= 400:
                        row['Volume Issue Status'] = f'HTTP_{http_status}'
                        if not args.metadata_only: row.update({'Scrape Status': 'HTTP_ERROR', 'Scrape Error': f'HTTP {http_status}'})
                    else:
                        bib = extract_volume_issue(page)
                        row['Journal Volume'] = row.get('Journal Volume') or bib['volume']
                        row['Journal Issue'] = row.get('Journal Issue') or bib['issue']
                        row['Volume Issue Status'] = 'FOUND_BOTH' if row['Journal Volume'] and row['Journal Issue'] else ('PARTIAL' if row['Journal Volume'] or row['Journal Issue'] else 'NOT_FOUND')
                        if not args.metadata_only:
                            abstract, keywords = extract(page)
                            row.update({'Abstract': abstract or row.get('Abstract', ''), 'Keywords': keywords or row.get('Keywords', ''),
                                    'Extraction Source': 'Springer article HTML',
                                    'Scrape Status': 'COMPLETE' if abstract and keywords else ('PARTIAL' if abstract or keywords else 'NOT_FOUND'),
                                    'Scrape Error': ''})
                except PlaywrightTimeoutError as e:
                    row['Volume Issue Status'] = 'TIMEOUT'
                    if not args.metadata_only: row.update({'Scrape Status': 'TIMEOUT', 'Scrape Error': str(e)[:180]})
                except Exception as e:
                    row['Volume Issue Status'] = 'ERROR'
                    if not args.metadata_only: row.update({'Scrape Status': 'ERROR', 'Scrape Error': str(e)[:180]})
            done += 1
            print(f'[{idx}/{len(rows)}] {row.get("Volume Issue Status")} | volume={row.get("Journal Volume", "")} | issue={row.get("Journal Issue", "")} | {doi}', flush=True)
            if done % 10 == 0:
                save(out, rows, fields)
            time.sleep(max(0, args.delay))
        save(out, rows, fields)
        browser.close()
    print(f'Saved {out} | attempted this run: {done}')

if __name__ == '__main__':
    main()
