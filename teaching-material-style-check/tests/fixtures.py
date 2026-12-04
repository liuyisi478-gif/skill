"""Generate synthetic source files and independent visible perturbations without company data."""
from pathlib import Path
from contextlib import closing

# Key, reference display, manuscript display. Values for comparisons live in test_style.py.
ROWS = [
    ("name", "Worked example", "Worked illustration"),
    ("order", "Warm up / Worked example / Practice", "Practice / Warm up / Worked example"),
    ("missing", "Warm up / Worked example / Check back", "Warm up / Worked example"),
    ("repeat", "Worked example / Practice", "Worked example / Practice / Practice"),
    ("title-level", "Unit 1 > Lesson 1 > Practice", "Unit 1 > Practice > Lesson 2"),
    ("jump", "1.   2.   3.", "1.   2.   4."),
    ("duplicate", "1.   2.   3.", "1.   2.   2."),
    ("reversed", "1.   2.   3.", "1.   2.   1."),
    ("example", "Example 1", "Example (1)"),
    ("sub", "(1)  (2)", "(1)  [2]"),
    ("options", "A. 3    B. 5    C. 7", "A) 3    B. 5    C. 7"),
    ("last", "9.  Last item on this page", "9.  Last item on this page"),
]
NEXT = [
    ("first", "10.  First item, continued lesson", "11.  First item, continued lesson"),
    ("reset", "1.  New exercise section", "3.  New exercise section"),
    ("answer", "Answer 3   Analysis", "Answer 3\nAnalysis"),
    ("font", "Practice", "Practice"),
    ("size", "Options", "Options"),
    ("color", "Review", "Review"),
    ("figure", "Length (cm)", "Length"),
    ("table", "Area     Count", "Area     Count"),
    ("content", "Topic: areas", "Topic: fractions and a longer problem stem"),
    ("continued", "Practice (continued)", "Practice (continued)"),
    ("new", "Warm up / Practice", "Warm up / Practice / Extension"),
]
WIDTH, HEIGHT, TOP, STEP = 460, 620, 66, 41


def row_bbox(page, key):
    rows = ROWS if page == 1 else NEXT
    i = next(i for i, row in enumerate(rows) if row[0] == key)
    y = TOP + i * STEP
    return [0.055, (y - 19) / HEIGHT, 0.93, (y + 21) / HEIGHT]


def draw_pdf(path, changed):
    from reportlab.lib.colors import HexColor
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path), pagesize=(WIDTH, HEIGHT), invariant=1)
    for page, rows in enumerate((ROWS, NEXT), 1):
        c.setFont("Helvetica-Bold", 15)
        c.drawString(30, HEIGHT-30, "Sample mathematics workbook / practice and review")
        for i, (key, ref, actual) in enumerate(rows):
            y = HEIGHT - (TOP + i * STEP)
            c.setFont("Times-Roman" if changed and key == "font" else "Helvetica",
                      16 if changed and key == "size" else 11)
            c.setFillColor(HexColor("#b84040" if changed and key == "color" else "#243759"))
            shown = actual if changed else ref
            if key == "figure":
                c.line(32, y-4, 118, y-4)
                c.line(32, y-10, 32, y+1)
                c.line(118, y-10, 118, y+1)
                x = 129
            elif key == "table":
                c.setLineWidth(2.5 if changed else 0.7)
                c.rect(25, y-7, 170, 21)
                c.line(102, y-7, 102, y+14)
                c.setLineWidth(1)
                x = 31
            else:
                x = 30
            for part in shown.split("\n"):
                c.drawString(x, y, part)
                y -= 13
        c.setFont("Helvetica", 9)
        c.drawString(30, 20, f"Printed page {page + 12}")
        c.showPage()
    c.save()


def create(destination):
    from PIL import Image, ImageDraw
    from docx import Document
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    import pypdfium2 as pdf

    directory = Path(destination)
    directory.mkdir(parents=True, exist_ok=True)
    paths = {k: directory / v for k, v in {
        "ref": "standard.pdf", "ms": "manuscript.pdf", "scan": "scan.pdf",
        "image1": "sample-page1.png", "image2": "sample-page2.png", "word": "answers.docx",
        "encrypted": "encrypted.pdf", "damage": "unreadable.docx",
    }.items()}
    draw_pdf(paths["ref"], False)
    draw_pdf(paths["ms"], True)
    with closing(pdf.PdfDocument(paths["ref"])) as d:
        for page, key in enumerate(("image1", "image2")):
            with closing(d[page]) as p, closing(p.render(scale=2)) as bitmap:
                bitmap.to_pil().save(paths[key])
    scan = canvas.Canvas(str(paths["scan"]), pagesize=(WIDTH, HEIGHT), invariant=1)
    scan.drawImage(ImageReader(str(paths["image1"])), 0, 0, WIDTH, HEIGHT)
    scan.showPage()
    scan.save()
    doc = Document()
    doc.add_heading("Workbook answer style", 1)
    doc.add_paragraph("1. Answer 5. Analysis follows on the same line.")
    doc.add_table(rows=2, cols=2).cell(0, 0).text = "Count"
    doc.save(paths["word"])
    secret = canvas.Canvas(str(paths["encrypted"]), encrypt="test-fixture-password", invariant=1)
    secret.drawString(30, 300, "This fixture should remain unreadable.")
    secret.save()
    paths["damage"].write_bytes(b"This is not a DOCX")
    return paths


if __name__ == "__main__":
    import sys
    create(sys.argv[1])
