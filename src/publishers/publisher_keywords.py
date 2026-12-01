import argparse, csv, re, time
from pathlib import Path
from urllib.parse import quote
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

COLUMNS = ['Title','author','abstract','keywords','publication year','journal','volume','Issue','DOI','url']

def extract_keywords(page):
    # Explicitly labelled author keywords only; never subject terms or Keywords Plus.
    return page.evaluate('''() => {
      const clean = s => (s || '').replace(/\\s+/g, ' ').trim();
      const unique = arr => [...new Set(arr.map(clean).filter(Boolean))];
      const found = [];
      const add = s => {
        s = clean(s).replace(/^[:;–-]\\s*/, '');
        if (!s || s.length > 1500) return;
        const parts = s.split(/\\s*;\\s*|\\s*\\|\\s*/).map(clean).filter(Boolean);
        found.push(...parts);
      };
      // Only explicitly author-labelled metadata, not generic citation_keywords.
      for (const m of document.querySelectorAll('meta[name],meta[property]')) {
        const name = (m.getAttribute('name') || m.getAttribute('property') || '').toLowerCase();
        if (/^(citation_author_keywords|author_keywords|dc\\.subject\\.author)$/.test(name)) add(m.content);
      }
      const headings = [...document.querySelectorAll('h2,h3,h4,h5,dt,strong,b')];
      for (const h of headings) {
        if (!/^(author[ -]?supplied keywords|author keywords|keywords)$/i.test(clean(h.textContent))) continue;
        // A plain Keywords heading on a publisher article page denotes its article keywords;
        // do not read sidebars, navigation, or unrelated sections.
        if (h.closest('nav,aside,footer,header')) continue;
        let next = h.nextElementSibling;
        if (!next && h.parentElement) next = h.parentElement.nextElementSibling;
        if (!next) continue;
        const items = [...next.querySelectorAll('li,a')].map(e => clean(e.textContent)).filter(Boolean);
        if (items.length && items.length <= 30) items.forEach(add);
        else add(next.textContent);
      }
      return unique(found).join('; ');
    }''')

def main():
    p = argparse.ArgumentParser(description='Publisher-page author keywords only')
    p.add_argument('input')
    p.add_argument('--output', default=None)
    p.add_argument('--limit', type=int, default=0)
    p.add_argument('--headed', action='store_true')
    p.add_argument('--delay', type=float, default=2.0)
    args = p.parse_args()
    inp = Path(args.input)
    out = Path(args.output or inp.with_name(inp.stem + '_author_keywords.csv'))
    if inp.resolve() == out.resolve(): p.error('Input and output must differ')
    with inp.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or any(c not in reader.fieldnames for c in COLUMNS):
            p.error('Input must contain the 10 standardized columns')
        rows = [{k:(r.get(k) or '') for k in COLUMNS} for r in reader]
    existing = {}
    if out.exists():
        with out.open(encoding='utf-8-sig',newline='') as f:
            for row in csv.DictReader(f):
                existing[(row.get('DOI',''),row.get('Title',''))] = row
    results = []
    total = min(len(rows),args.limit) if args.limit else len(rows)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed)
        page = browser.new_page(user_agent='Mozilla/5.0 (compatible; AcademicMetadataReview/1.0)')
        for i,row in enumerate(rows):
            key = (row['DOI'],row['Title'])
            if key in existing and existing[key].get("Keyword status") != "not processed":
                prior = existing[key]
                row['keywords'] = prior.get('keywords','') or row['keywords']
                status = prior.get('Keyword status','previously processed')
            elif i >= total:
                status = 'not processed'
            elif row['keywords'].strip():
                status = 'already present'
            elif not row['DOI'].strip():
                status = 'missing DOI - manual review'
            else:
                doi = re.sub(r'^https?://(?:dx\\.)?doi\\.org/', '',row['DOI'].strip(),flags=re.I)
                try:
                    response = page.goto('https://doi.org/'+quote(doi,safe='/'), wait_until='domcontentloaded',timeout=35000)
                    page.wait_for_timeout(1200)
                    if response and response.status >= 400:
                        status = f'HTTP {response.status}'
                    else:
                        words = extract_keywords(page)
                        if words:
                            row['keywords'] = words
                            status = 'found - verify sample'
                        else:
                            status = 'not found - manual review'
                except (PlaywrightTimeoutError,Exception) as exc:
                    status = 'error: '+str(exc)[:100]
                time.sleep(max(args.delay,0))
            row['Keyword status'] = status
            results.append(row)
            if i < total: print(f'[{i+1}/{total}] {status} | {row["DOI"]}',flush=True)
            # Atomic checkpoint to preserve previous progress.
            if (i+1)%10 == 0 or i+1 == len(rows):
                temp = out.with_suffix('.tmp')
                with temp.open('w',encoding='utf-8-sig',newline='') as f:
                    writer=csv.DictWriter(f,fieldnames=COLUMNS+['Keyword status'])
                    writer.writeheader();writer.writerows(results+[{**r,'Keyword status':'not processed'} for r in rows[i+1:]])
                temp.replace(out)
        browser.close()
    print('Saved:',out)

if __name__ == '__main__': main()
