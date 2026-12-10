# el_gamal: the spec exists and is waiting on you to run it

`jobs/elgamal-jobs.json` is complete and in the right place. Nothing else has to be written.

- job id: `elgamal-01`
- source: `archive` (requires runner2 at a27deab or later, which added the archive source)
- item: `AAskZad-0178753`, 300 pages, image-only PDF (no text layer at all)
- pages: 1-300
- persona: `el_gamal`, type `book`, jur `eg`, dest `incoming`, prefix `elgamal-p1`
- title: نظرية الضرورة في القانون الدستوري
- source_url: https://archive.org/download/AAskZad-0178753/Book%20%D9%86%D8%B8%D8%B1%D9%8A%D8%A9%20%D8%A7%D9%84%D8%B6%D8%B1%D9%88%D8%B1%D8%A9%20%D9%81%D9%8A%20%D8%A7%D9%84%D9%82%D8%A7%D9%86%D9%88%D9%86%20%D8%A7%D9%84%D8%AF%D8%B3%D8%AA%D9%88%D8%B1%D9%8A%20%5B0178753%5D%20---%20%D9%8A%D8%AD%D9%8A%D9%89%20%D8%B9%D8%A8%D8%AF%D8%A7%D9%84%D8%B9%D8%B2%D9%8A%D8%B2%20%D8%A7%D9%84%D8%AC%D9%85%D9%84%20%28%D9%85%D8%A4%D9%84%D9%81%29.pdf

Its own note puts it at the back of the queue, behind memoranda-29..49 and the attia set.

The corpus side is ready for it: the loader picks up anything under `incoming/`, and persona rows are gated on the book-tier floor. The 300-page PDF was verified as image-only (pdftotext returns 300 empty pages), so this needs Nuqta OCR, not a text extraction.

This file is a marker, not a spec. It is not JSON and it is not read by runner2.
