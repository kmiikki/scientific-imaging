#!/usr/bin/env python3
"""Build the editable Scientific Imaging manuals and matching public PDFs."""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.shared import Inches, Pt, RGBColor

DIRECTORY = Path(__file__).resolve().parent
REPO = DIRECTORY.parents[1]
UPSTREAM = "https://github.com/kmiikki/scientific-imaging/blob/main/"
RELEASE = "1.2.5"
MANUALS = {
    "user": ("user-guide.md", "User Guide", "User_Guide",
             "Camera setup, acquisition, verification, and analysis"),
    "color": ("color-calibration.md", "Color and White Balance Calibration Guide",
              "Color_Calibration_Guide", "Calibration methods, statistics, and verification"),
}
INLINE = re.compile(r"(`[^`]+`|\*\*[^*]+\*\*|(?<!\S)\*(?=\S)[^*\n]+\*(?![\w.-])|\[[^]]+\]\([^)]+\))")
FIGURE = re.compile(r"!\[(.+)\]\((.+)\)$")


def node(tag, **attributes):
    result = OxmlElement(f"w:{tag}")
    for key, value in attributes.items():
        result.set(qn(f"w:{key}"), str(value))
    return result


def hyperlink(paragraph, text, *, url=None, anchor=None):
    if url is not None:
        link = node("hyperlink")
        target = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        link.set(qn("r:id"), target)
    else:
        link = node("hyperlink", anchor=anchor)
    run = node("r")
    properties = node("rPr")
    properties.append(node("color", val="184D69"))
    if url is not None:
        properties.append(node("u", val="single"))
    run.append(properties)
    value = node("t")
    value.text = text
    run.append(value)
    link.append(run)
    paragraph._p.append(link)


def inline(paragraph, line):
    for item in INLINE.split(line):
        if not item:
            continue
        if item.startswith("`"):
            run = paragraph.add_run(item[1:-1])
            run.font.name = "Liberation Mono"
            run.font.size = Pt(9.5)
        elif item.startswith("**"):
            paragraph.add_run(item[2:-2]).bold = True
        elif item.startswith("*"):
            paragraph.add_run(item[1:-1]).italic = True
        elif item.startswith("[") and "](" in item and item.endswith(")"):
            label, url = item[1:-1].split("](", 1)
            if url.startswith("repo:"):
                url = UPSTREAM + url.removeprefix("repo:")
            hyperlink(paragraph, label, url=url)
        else:
            paragraph.add_run(item)


def bookmark(paragraph, index):
    paragraph._p.insert(1, node("bookmarkStart", id=index, name=f"chapter_{index}"))
    paragraph._p.append(node("bookmarkEnd", id=index))


def style(document, name, size, *, before=0, after=6, font="Times New Roman",
          color="181818", keep=False):
    if name not in document.styles:
        document.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
    current = document.styles[name]
    current.font.name = font
    current.font.size = Pt(size)
    current.font.color.rgb = RGBColor.from_string(color)
    current.font.bold = name.startswith("Heading")
    current.paragraph_format.space_before = Pt(before)
    current.paragraph_format.space_after = Pt(after)
    current.paragraph_format.line_spacing = 1.10
    current.paragraph_format.widow_control = True
    current.paragraph_format.keep_with_next = keep
    return current


def initialize(title, subtitle):
    document = Document()
    properties = document.core_properties
    properties.title = f"Scientific Imaging {RELEASE} {title}"
    properties.subject = subtitle
    properties.author = "Scientific Imaging project"
    properties.last_modified_by = "Scientific Imaging project"
    properties.comments = ""
    properties.keywords = "Scientific Imaging, laboratory imaging, user documentation"

    section = document.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = section.bottom_margin = Inches(0.9)
    section.left_margin = section.right_margin = Inches(1)
    section.header_distance = section.footer_distance = Inches(0.45)
    section.different_first_page_header_footer = True

    style(document, "Normal", 12)
    native_title = style(document, "Title", 19, after=12, keep=True)
    for border in native_title.element.xpath("./w:pPr/w:pBdr/w:bottom"):
        border.set(qn("w:val"), "nil")
    style(document, "Heading 1", 15, before=12, keep=True)
    style(document, "Heading 2", 13, before=9, keep=True)
    style(document, "Heading 3", 11.5, before=8, after=2, keep=True)
    style(document, "List Bullet", 11.5, after=5)
    style(document, "List Number", 11.5, after=5)
    style(document, "Command", 9.5, before=4, after=7, font="Liberation Mono")
    style(document, "Caption", 10, before=2, after=8)
    style(document, "Reference", 10.5, after=4)
    style(document, "Table Body", 10.5, after=0)
    style(document, "Contents Entry", 12, after=8)
    style(document, "Header", 9, after=0, color="394B56")
    style(document, "Footer", 9, after=0, color="394B56")
    header = section.header.paragraphs[0]
    header.text = f"SCIENTIFIC IMAGING {RELEASE}"
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = node("fldSimple", instr="PAGE")
    footer._p.append(field)

    brand = document.add_paragraph(f"SCIENTIFIC IMAGING {RELEASE}")
    brand.alignment = WD_ALIGN_PARAGRAPH.CENTER
    brand.paragraph_format.space_before = Pt(132)
    brand.paragraph_format.space_after = Pt(13)
    brand.runs[0].bold = True
    brand.runs[0].font.color.rgb = RGBColor.from_string("184D69")
    heading = document.add_paragraph(title, style="Title")
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub = document.add_paragraph(subtitle)
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub.paragraph_format.space_after = Pt(30)
    credit = document.add_paragraph(
        "Scientific Imaging project\nSoftware by Kim Miikki and contributors, including Alp Karakoc"
    )
    credit.alignment = WD_ALIGN_PARAGRAPH.CENTER
    rights = document.add_paragraph(
        "Copyright © 2020–2026 Kim Miikki. Existing component notices and license terms apply."
    )
    rights.alignment = WD_ALIGN_PARAGRAPH.CENTER
    spacer = document.add_paragraph()
    spacer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    hyperlink(spacer, "Scientific Imaging project repository",
              url="https://github.com/kmiikki/scientific-imaging")
    return document


def contents(document, chapters, page_numbers):
    document.add_page_break()
    title = document.add_paragraph("Contents", style="Title")
    title.paragraph_format.keep_with_next = True
    for index, chapter in enumerate(chapters, 1):
        p = document.add_paragraph(style="Contents Entry")
        p.paragraph_format.tab_stops.add_tab_stop(
            Inches(6.45), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS
        )
        hyperlink(p, chapter, anchor=f"chapter_{index}")
        if chapter in page_numbers:
            p.add_run(f"\t{page_numbers[chapter]}")
    document.add_page_break()


def cells(line):
    return [cell.strip() for cell in line.strip("|").split("|")]


def table(document, rows):
    values = [cells(rows[0]), *(cells(row) for row in rows[2:])]
    widths = {2: (1.63, 4.87), 3: (1.03, 2.58, 2.89)}.get(
        len(values[0]), (6.5 / len(values[0]),) * len(values[0])
    )
    doc_table = document.add_table(rows=len(values), cols=len(values[0]))
    doc_table.autofit = False
    doc_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    doc_table.style = "Table Grid"
    for column, width in zip(doc_table.columns, widths):
        column.width = Inches(width)
    for row_index, (row, entries) in enumerate(zip(doc_table.rows, values)):
        if len(entries) != len(widths):
            raise ValueError(f"Inconsistent table row: {entries}")
        attributes = row._tr.get_or_add_trPr()
        attributes.append(node("cantSplit"))
        if row_index == 0:
            attributes.append(node("tblHeader", val="true"))
        for cell, entry, width in zip(row.cells, entries, widths):
            cell.width = Inches(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            p = cell.paragraphs[0]
            p.style = "Table Body"
            p.paragraph_format.keep_with_next = row_index == 0
            inline(p, entry)
            if row_index == 0:
                cell._tc.get_or_add_tcPr().append(node("shd", fill="E7EFF3"))
                for run in p.runs:
                    run.bold = True
            props = cell._tc.get_or_add_tcPr()
            margins = node("tcMar")
            for edge in ("top", "start", "bottom", "end"):
                margins.append(node(edge, w=85, type="dxa"))
            props.append(margins)


def american_catalog_text(text):
    words = {"colour": "color", "normalised": "normalized", "normalise": "normalize",
             "centreline": "centerline", "centre": "center", "fibre": "fiber",
             "analyse": "analyze", "behaviour": "behavior", "analogue": "analog"}
    pattern = r"\b(" + "|".join(words) + r")\b"
    return re.sub(pattern, lambda match: words[match[0].lower()].capitalize()
                  if match[0][0].isupper() else words[match[0]], text, flags=re.IGNORECASE)


def catalog_reference(document):
    entries = json.loads((REPO / "scripts/install/app-catalog.json").read_text())
    windows = json.loads((REPO / "scripts/install/windows/windows-catalog.json").read_text())
    with (DIRECTORY / "applications.tsv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    if any(len(row) != 5 or any(not value.strip() for value in row) for row in rows):
        raise ValueError("Every reference row needs a command and four nonempty fields")
    authored = {row[0]: row[1:] for row in rows}
    command_names = {entry["name"] for entry in entries}
    if len(command_names) != len(entries) or len(authored) != len(rows) or authored.keys() != command_names:
        raise ValueError(f"Catalog/reference mismatch; missing {command_names - authored.keys()}, "
                         f"extra {authored.keys() - command_names}")
    for entry in sorted(entries, key=lambda value: value["name"].casefold()):
        name = entry["name"]
        platforms = [label for key, label in (("rpi", "Pi"), ("ubuntu", "Ubuntu"))
                     if key in entry["platforms"]]
        if name in windows:
            platforms.append("Windows")
        labels = ", ".join(platforms)
        if entry.get("optional"):
            labels += " (optional)"
        details = f"{labels}. Version {entry['version']}."
        purpose = american_catalog_text(entry["description"])
        document.add_heading(f"{name} — {american_catalog_text(entry['title'])}", level=3)
        p = document.add_paragraph(style="Reference")
        p.paragraph_format.keep_with_next = True
        inline(p, f"**{details}** {purpose}")
        labels = ("Input", "Controls", "Output", "Workflow and limits")
        for index, (label, value) in enumerate(zip(labels, authored[name])):
            p = document.add_paragraph(style="Reference")
            p.paragraph_format.keep_with_next = index < len(labels) - 1
            inline(p, f"**{label}.** {value}")


def body(document, source):
    chapter = 0
    position = 0
    lines = source.splitlines()
    while position < len(lines):
        line = lines[position].strip()
        position += 1
        if not line:
            continue
        if line.startswith("```"):
            block = []
            while position < len(lines) and not lines[position].startswith("```"):
                block.append(lines[position])
                position += 1
            if position == len(lines):
                raise ValueError("Unclosed code block")
            position += 1
            command = document.add_paragraph("\n".join(block), style="Command")
            command.paragraph_format.keep_together = True
        elif line.startswith("|"):
            rows = [line]
            while position < len(lines) and lines[position].strip().startswith("|"):
                rows.append(lines[position].strip())
                position += 1
            table(document, rows)
        elif line == "{{APPLICATION_REFERENCE}}":
            catalog_reference(document)
        elif line.startswith("# "):
            chapter += 1
            heading = document.add_heading(line[2:], level=1)
            bookmark(heading, chapter)
        elif line.startswith("## "):
            document.add_heading(line[3:], level=2)
        elif line.startswith("### "):
            document.add_heading(line[4:], level=3)
        elif line.startswith("- "):
            inline(document.add_paragraph(style="List Bullet"), line[2:])
        elif (ordered := re.match(r"[0-9]+\. (.+)", line)):
            p = document.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.18)
            p.paragraph_format.first_line_indent = Inches(-0.18)
            inline(p, line)
        elif figure := FIGURE.fullmatch(line):
            caption, path = figure.groups()
            picture = document.add_paragraph()
            picture.alignment = WD_ALIGN_PARAGRAPH.CENTER
            picture.paragraph_format.keep_with_next = True
            shape = picture.add_run().add_picture(str((DIRECTORY / path).resolve()), width=Inches(6.2))
            shape._inline.docPr.set("descr", caption)
            document.add_paragraph(caption, style="Caption")
        else:
            paragraph = [line]
            while position < len(lines):
                next_line = lines[position].strip()
                if not next_line or re.match(r"^(#|\||- |```|!\[|\{\{|[0-9]+\. )", next_line):
                    break
                paragraph.append(next_line)
                position += 1
            inline(document.add_paragraph(), " ".join(paragraph))


def make_docx(source, title, subtitle, path, page_numbers):
    chapters = re.findall(r"^# (.+)$", source, re.MULTILINE)
    if not chapters or len(chapters) != len(set(chapters)):
        raise ValueError("Provide unique top-level chapter headings")
    document = initialize(title, subtitle)
    contents(document, chapters, page_numbers)
    body(document, source)
    document.save(path)
    return chapters


def convert(docx_path, work, office, poppler):
    pdf_path = work / docx_path.with_suffix(".pdf").name
    pdf_path.unlink(missing_ok=True)
    subprocess.run([office, f"-env:UserInstallation={(work / 'office-profile').as_uri()}",
                   "--headless", "--convert-to", "pdf:writer_pdf_Export", "--outdir",
                   str(work), str(docx_path)], check=True)
    text = subprocess.run([poppler, "-layout", str(pdf_path), "-"], check=True,
                          capture_output=True, text=True).stdout
    return pdf_path, text.split("\f")


def locator(chapters, pages):
    positions = {}
    for chapter in chapters:
        for index, page in enumerate(pages[2:], 3):
            if chapter in [line.strip() for line in page.splitlines()]:
                positions[chapter] = index
                break
        if chapter not in positions:
            raise ValueError(f"Cannot locate heading in rendered PDF: {chapter}")
    return positions


def build(which, args):
    source_name, title, slug, subtitle = MANUALS[which]
    source = (DIRECTORY / source_name).read_text(encoding="utf-8")
    stem = f"Scientific_Imaging_{RELEASE}_{slug}"
    with TemporaryDirectory(prefix="spi-manual-") as directory:
        work = Path(directory)
        docx_path = work / f"{stem}.docx"
        chapters = make_docx(source, title, subtitle, docx_path, {})
        _, pages = convert(docx_path, work, args.office, args.pdftotext)
        locations = locator(chapters, pages)
        make_docx(source, title, subtitle, docx_path, locations)
        pdf_path, final_pages = convert(docx_path, work, args.office, args.pdftotext)
        if locator(chapters, final_pages) != locations:
            raise ValueError("Contents numbering changed after the final render")
        if which == "user":
            entries = json.loads((REPO / "scripts/install/app-catalog.json").read_text())
            missing = {entry["name"] for entry in entries if not any(
                line.lstrip().startswith(entry["name"] + " —")
                for page in final_pages for line in page.splitlines()
            )}
            if missing:
                raise ValueError(f"Missing PDF reference entries: {missing}")
        content = "\n".join(final_pages)
        if any(value in content for value in ("/home/kim/", "/mnt/nvme", "/tmp/spi", "Niobium")):
            raise ValueError("Private path or internal hostname in rendered manual")
        args.pdf_dir.mkdir(parents=True, exist_ok=True)
        args.editable_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pdf_path, args.pdf_dir / pdf_path.name)
        shutil.copyfile(docx_path, args.editable_dir / docx_path.name)
        print(f"{stem}: {sum(bool(page.strip()) for page in final_pages)} pages, "
              f"{len(chapters)} chapters, equivalent PDF and DOCX source")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manual", choices=MANUALS, action="append")
    parser.add_argument("--pdf-dir", type=Path, default=DIRECTORY)
    parser.add_argument("--editable-dir", type=Path, default=DIRECTORY / "editable")
    parser.add_argument("--office", default="soffice")
    parser.add_argument("--pdftotext", default="pdftotext")
    args = parser.parse_args()
    for which in args.manual or MANUALS:
        build(which, args)


if __name__ == "__main__":
    main()
