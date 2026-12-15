import pytest

from app.core.exceptions import AppError
from app.services.resume_parser import extract_email, extract_phone, extract_skills, parse_resume
from app.tools.pdf_extractor import extract_pdf_text

SAMPLE = """Asha Raman
asha.raman@example.com | +91 98765 43210

EDUCATION
B.E. Computer Science
Anna University, Chennai  2019 - 2023

SKILLS
Python, FastAPI, SQL, C++, scikit-learn

EXPERIENCE
Python Developer Intern
Acme Technologies  Jan 2023 - Jun 2023
- Built APIs
"""


def test_contact_details():
    assert extract_email("Mail: Asha@Example.com") == "asha@example.com"
    assert extract_phone("Call +91 98765 43210 now") == "+91 98765 43210"
    assert extract_phone("Studied 2019 - 2023") is None  # years are not phones


def test_skills_use_word_boundaries():
    found = extract_skills("Used MySQL and JavaScript, plus C++ and sklearn")
    assert {"mysql", "javascript", "c++", "scikit-learn"} <= set(found)
    assert "sql" not in found and "java" not in found


def test_full_parse():
    parsed = parse_resume(SAMPLE)
    assert parsed.name == "Asha Raman"
    assert parsed.education[0].years == [2019, 2023]
    assert "Anna University" in parsed.education[0].institution_line
    assert parsed.experience[0].start == "Jan 2023"
    assert "Python Developer Intern" in parsed.experience[0].lines[0]


def test_missing_data_is_not_invented():
    parsed = parse_resume("Some random text without any contact details at all, "
                          "just a sentence that is long enough to pass.")
    assert parsed.name is None and parsed.email is None and parsed.skills == []
    assert any("email" in w for w in parsed.warnings)


@pytest.mark.parametrize("data,code", [(b"%PDF-1.4 garbage", "malformed_pdf")])
def test_malformed_pdf(data, code):
    with pytest.raises(AppError) as error:
        extract_pdf_text(data)
    assert error.value.code == code