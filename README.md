# Influencer–Brand Fit Research

Python toolkit for academic literature metadata extraction and enrichment across EBSCO, Springer, Web of Science and JSTOR. Developed to support influencer–brand fit research. Combines browser automation, REST APIs, HTML parsing and PDF text extraction.

## Setup (Windows PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

## Scripts

| Script (under `src/`) | Purpose |
|---|---|
| `ebsco/ebsco_metadata.py` | Record metadata via authenticated browser |
| `ebsco/ebsco_keywords.py` | Permalink keyword recovery and DOI checks |
| `ebsco/ebsco_pdf_extractor.py` | Keyword candidates from accessible PDFs |
| `springer/springer_api.py` | DOI-based Springer API enrichment |
| `springer/springer_metadata.py` | Article metadata, volume and issue |
| `web_of_science/wos_api_enrichment.py` | DOI and URL resolution, keyword enrichment |
| `web_of_science/wos_metadata.py` | Browser-based record extraction |
| `jstor/jstor_metadata.py` | HTML and API abstract/keyword enrichment |
| `publishers/publisher_keywords.py` | Cross-publisher keyword recovery |

## Running

Each script accepts a CSV input. Inspect its individual options with `--help`. Example small pilot:

```powershell
.\.venv\Scripts\python.exe src/jstor/jstor_metadata.py data/jstor.csv --output jstor_test.csv --limit 10
.\.venv\Scripts\python.exe src/web_of_science/wos_metadata.py data/wos.csv --output wos_test.csv --headed --limit 10
```

Use distinct input/output files and keep backups. CSV schemas vary by source; inspect the script before running. Springer API requires the `SPRINGER_API_KEY` environment variable. EBSCO permalink script accepts `EBSCO_PROXY_HOST` and `EBSCO_LOGIN_URL` for authorized institutional access. Some legacy login detection remains institution-specific. Use manual sign-in where required; never bypass access controls. Follow provider terms and rate limits.

## Research workflow

Metadata collection and enrichment were automated; consolidation, standardization, deduplication and final keyword filtering were performed manually. See [methodology](docs/methodology.md).

## Limitations and privacy

These are research utilities, not a fully automated end-to-end pipeline. Keyword candidates require manual author-provenance verification; generic publisher metadata is not proof of authorship. Research design and peer-review eligibility require separate screening. Scripts have been syntax-checked, not live-tested after packaging. No research datasets, credentials, browser sessions or article PDFs are included. Keep the repository private until institutional and supervisor permissions are confirmed.
