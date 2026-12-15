"""Creates dummy PDFs (no real personal data) in backend/test_files for manual testing."""
from pathlib import Path

import pymupdf

OUT = Path(__file__).resolve().parent.parent / "test_files"
OUT.mkdir(exist_ok=True)

RESUME = """Asha Raman
asha.raman@example.com | +91 98765 43210 | Chennai, India

SUMMARY
Junior AI engineer interested in NLP and backend development.

EDUCATION
B.E. Computer Science and Engineering
Anna University, Chennai    2019 - 2023

SKILLS
Python, FastAPI, SQL, scikit-learn, TensorFlow, NLP, Git, Docker, pytest

EXPERIENCE
Python Developer Intern
Acme Technologies    Jan 2023 - Jun 2023
- Built REST APIs with FastAPI and MySQL
- Wrote unit tests using pytest
Data Analyst Trainee
Beta Analytics    Jul 2022 - Dec 2022
- Cleaned data with pandas and numpy

PROJECTS
Resume Screener - NLP project using spaCy
""".splitlines()


def write_text_pdf(path: Path, lines: list[str]) -> None:
    doc = pymupdf.open()
    page, y = doc.new_page(), 60
    for line in lines:
        if y > 780:
            page, y = doc.new_page(), 60
        page.insert_text((60, y), line, fontsize=11)
        y += 16
    doc.save(path)


write_text_pdf(OUT / "sample_resume.pdf", RESUME)

doc = pymupdf.open(); doc.new_page(); doc.save(OUT / "blank.pdf")

doc = pymupdf.open(); page = doc.new_page()
pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200))
pix.clear_with(200)
page.insert_image(page.rect, pixmap=pix)
doc.save(OUT / "scanned.pdf")

write_text_pdf(OUT / "too_many_pages.pdf", ["Line of text for page filling purposes."] * 12 * 48)

doc = pymupdf.open(); doc.new_page().insert_text((60, 60), "Secret " * 20)
doc.save(OUT / "encrypted.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256,
         user_pw="pass123", owner_pw="pass123")

(OUT / "malformed.pdf").write_bytes(b"%PDF-1.4\nthis is not a real pdf body\n" * 20)
(OUT / "fake.pdf").write_text("This is just a text file renamed to .pdf")
(OUT / "big.pdf").write_bytes(b"%PDF-" + b"0" * 7_000_000)
print("Created files in", OUT)