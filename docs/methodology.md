# Methodology

1. Collect literature records from EBSCO, Springer, Web of Science and JSTOR using authorized access.
2. Enrich missing bibliographic metadata with the source-specific scripts; use DOI resolution and publisher pages where appropriate.
3. Recover keyword candidates from record pages and accessible PDFs. Preserve available provenance and extraction statuses.
4. Manually consolidate exports, standardize columns and deduplicate publications.
5. Manually filter keyword records. Retain author-supplied keywords only; exclude Keywords Plus, database subjects and algorithmic keywords. Verify ambiguous publisher metadata against explicitly labeled author keywords or the article itself.
6. Apply the research eligibility criteria: peer-reviewed quantitative or mixed-methods studies. Metadata flags alone do not establish eligibility.

The scripts do not automate the manual steps. Exact search strings, screening counts and deduplication rules are not documented here because they were not supplied for this package.

## Packaging changes and outstanding limitations

Nine selected scripts were renamed and organized. Springer volume/issue output fields and blank-value preservation were corrected; retry mode now revisits previously attempted rows. WoS API enrichment no longer falls back to generic keyword metadata. JSTOR no longer adds OpenAlex machine keywords or Crossref subjects to new keyword results; existing resumed outputs still need review. Input/output protection was added to those two scripts. EBSCO permalink proxy settings are configurable. Other generic keyword heuristics and legacy encoding/login assumptions remain; validate on a small authorized sample before use. No live integration testing was performed.
