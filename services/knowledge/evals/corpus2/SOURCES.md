# Corpus 2: SEC 10-K filings

Real public documents, used as an independent check of the knowledge engine (corpus 1 is
synthetic). All three are annual reports (Form 10-K) filed with the US Securities and Exchange
Commission. Filings on EDGAR are US government public records; licence status: public record,
free to redistribute.

EDGAR serves these filings as HTML, not PDF. Each PDF here was made by printing the filing's
main HTML document (fetched with a generic User-Agent) to PDF with headless Chrome
(`--print-to-pdf --no-pdf-header-footer`); no content was edited. Answer pages are the 1-based
physical page of these PDFs (not the printed page numbers), so a different rendering shifts them.

| File | Company | Form | Fiscal year | Accession no. | Source URL |
|---|---|---|---|---|---|
| `documents/wingstop_fy2025/wingstop_10k_fy2025.pdf` | Wingstop Inc. | 10-K | year ended 2025-12-27 | 0001636222-26-000008 | https://www.sec.gov/Archives/edgar/data/1636222/000163622226000008/wing-20251227.htm |
| `documents/crocs_fy2025/crocs_10k_fy2025.pdf` | Crocs, Inc. | 10-K | year ended 2025-12-31 | 0001334036-26-000006 | https://www.sec.gov/Archives/edgar/data/1334036/000133403626000006/crox-20251231.htm |
| `documents/duolingo_fy2025/duolingo_10k_fy2025.pdf` | Duolingo, Inc. | 10-K | year ended 2025-12-31 | 0001628280-26-012494 | https://www.sec.gov/Archives/edgar/data/1562088/000162828026012494/duol-20251231.htm |

Page counts: Wingstop 115, Crocs 167, Duolingo 165. Total size about 9 MB.

## Questions

`answers.jsonl` has 41 questions in corpus 1's row schema: 16 lookup, 10 table, 8 multihop,
7 unanswerable. `file` is the path relative to `documents/`. Every question names the company
and fiscal year. Each was written by reading the extracted page text and recording the page;
`tests/test_corpus2_3.py` re-checks every cited page contains the accept string and that each
unanswerable question's key term appears nowhere in the named company's filing.
