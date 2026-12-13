"""Tests for intake.py (synthetic data only). Run: python tests/test_intake.py"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clinical_notes as cn  # noqa: E402
import intake  # noqa: E402

TODAY = datetime.date(2026, 12, 13)
RAW = {"name": "  Sam   Test ", "dob": datetime.date(1993, 6, 1), "sex": "Male", "address": "1 Fore St\r\nChudleigh",
       "email": " Sam@Example.com ", "mobile": "07700 900123", "occupation": "Builder", "gp": "Chudleigh Surgery",
       "emergency": "Jo Test, partner, 07700 900456", "reason": "Low back pain for 3 weeks", "conditions": "Asthma",
       "medication": "Salbutamol inhaler", "allergies": "Penicillin", "activity": "Ex-rugby; gym 3x a week", "alerts": "None"}


def test_clean_intake():
    c = intake.clean_intake(RAW, cn.SEX_CHOICES)
    assert c["name"] == "Sam Test" and c["email"] == "sam@example.com" and c["mobile"] == "+447700900123"
    assert c["dob"] == "1993-06-01" and c["sex"] == "Male" and c["address"] == "1 Fore St\nChudleigh"
    bad = intake.clean_intake({**RAW, "email": "nope", "mobile": "123", "sex": "x"}, cn.SEX_CHOICES)
    assert bad["email"] is None and bad["mobile"] is None and bad["sex"] == ""


def test_problems():
    c = intake.clean_intake(RAW, cn.SEX_CHOICES)
    assert intake.intake_problems(c, True, False, "", TODAY) == []
    assert "full name" in intake.intake_problems({**c, "name": "Sam"}, False, False, "", TODAY)[0]
    assert intake.intake_problems({**c, "email": None}, False, False, "", TODAY) == ["That email address doesn't look right."]
    assert "Removing the email" in intake.intake_problems({**c, "email": ""}, False, False, "old@example.com", TODAY)[0]
    assert intake.intake_problems({**c, "dob": "2027-01-01"}, False, False, "", TODAY) == ["The date of birth can't be in the future."]
    assert intake.intake_problems({**c, "email": "", "mobile": ""}, True, False, "", TODAY) == [
        "Add an email or mobile number for the messages they agreed to."]


def test_details_and_note_prefill():
    c = intake.clean_intake(RAW, cn.SEX_CHOICES)
    d = intake.details_from_intake(c)
    assert set(d) == set(intake.DETAIL_KEYS) and "email" not in d and "reason" not in d
    assert {k for k, _l in cn.DETAIL_FIELDS} >= set(intake.DETAIL_KEYS)       # every intake detail shows in the notes' Patient details
    p = intake.note_prefill(c)
    assert p == {"pc": "Low back pain for 3 weeks", "pmh": "Asthma", "meds": "Salbutamol inhaler\nAllergies: Penicillin",
                 "social": "Occupation: Builder\nActivity, sport and goals: Ex-rugby; gym 3x a week"}
    assert set(p) <= {k for k, *_ in cn.TEMPLATES["initial"]["fields"]}       # they are real boxes of the initial consultation
    assert cn.clean_fields("initial", p) == p
    assert intake.note_prefill({"allergies": "Latex"}) == {"meds": "Allergies: Latex"}


def test_report_prefill():
    c = intake.clean_intake(RAW, cn.SEX_CHOICES)
    assert intake.report_prefill(c, TODAY) == {"p_name": "Sam Test", "p_sex": "Male", "p_age": 33, "p_email": "sam@example.com"}
    other = intake.report_prefill({**c, "sex": "Prefer not to say", "dob": "", "email": ""}, TODAY)
    assert other == {"p_name": "Sam Test", "p_sex": "Not stated"}


def test_next_steps():
    assert intake.services_after(["Longevity"], ["case_history", "longevity"], "Physiotherapy") == ["Longevity", "Physiotherapy"]
    assert intake.services_after(None, ["case_history"], "Osteopathy") == ["Osteopathy"]
    assert intake.services_after(["Osteopathy"], ["portal"], "") == ["Osteopathy"]
    assert intake.step_problems([], {"email": "a@b.co"}) == ["Tick at least one next step."]
    assert intake.step_problems(["portal"], {"email": ""})[0].startswith("Add their email")
    assert intake.step_problems(["case_history", "longevity"], {"email": ""}) == []


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"{len(tests)} tests passed")
