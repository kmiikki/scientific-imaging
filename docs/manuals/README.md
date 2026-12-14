# Scientific Imaging manuals

The public release ships the two PDFs in this directory. The editable Word
files are generated into the Git-ignored `editable/` directory for local editing.
Use the Markdown sources for lasting changes. Both formats are built from the
same document structure, text, figures, and catalog data.

## Rebuild

Install Python 3, python-docx, LibreOffice Writer, Poppler (`pdftotext`), and
Times New Roman or its metric-compatible Liberation Serif substitute. Then
run from the repository root:

```sh
python3 docs/manuals/build.py
```

Use `--manual user` or `--manual color` for one document. Use `--office` to
select the LibreOffice executable. The build renders twice to fill the
linked table of contents with checked page numbers. Review final pages
after changes, including tables, screenshots, and long code examples.

- `user-guide.md` and `color-calibration.md` contain the English manuscripts.
- `applications.tsv` supplies reference material where the authoritative
  installer catalog cannot supply it. Each row has the command, input,
  controls, output, and workflow position/limitations, with no header.
  The builder rejects duplicate, missing, and unknown entries. Platforms,
  names, versions, and descriptions come from the installer catalogs.
- `../cam-imgcheck/live-sharpness.png` is the actual application running
  with synthetic chart frames. The figure caption states the input and settings.
- `build.py` accepts numbered Markdown headings, paragraphs, lists,
  native tables, fenced code, inline links/code/emphasis, and images.
  `repo:PATH` links point to the public repository.
