"""New patient intake: one form for a patient's details, health and lifestyle, and consents, then a choice of what happens next.

Step 1 saves everything once, to the same patient record the rest of the app uses:
  - longevity_reports/{key}                     name, email, mobile, care and marketing consent (with the usual evidence)
  - longevity_reports/{key}/clinical/details    date of birth, sex, address, GP, emergency contact, occupation, activity,
                                                medical conditions, medication, allergies, alerts (the notes' Patient details)
  - longevity_reports/{key}/clinical/intake     reason for coming, privacy notice given, treatment explained (with evidence)
Step 2 ("What's next?") can then, for that patient:
  - start an Initial consultation note with the presenting complaint, medical history, medication and activity filled in
  - fill in the Longevity report screen (name, age, sex, email) and choose the right record there
  - set up a bespoke plan request (paid in clinic), or leave them to request and pay in their app
  - email them their app login
Nothing here is shown to the patient. The functions are plain Python (tested in tests/test_intake.py); app.py draws the screen.
"""
import datetime

from helpers import clean_email, clean_note, clean_uk_mobile

TEXT_MAX = 600
NAME_MAX = 120

ABOUT = [   # (key, label, kind, placeholder)
    ("dob", "Date of birth", "date", ""),
    ("sex", "Sex", "sex", ""),
    ("address", "Address", "area", ""),
    ("email", "Email (they sign in to their app with this)", "text", "name@example.com"),
    ("mobile", "Mobile", "text", "07…"),
    ("occupation", "Occupation", "text", ""),
    ("gp", "GP and surgery", "text", ""),
    ("emergency", "Emergency contact", "text", "Name, relationship, phone"),
]
HEALTH = [
    ("reason", "Main reason for coming", "area", "In their words: what's the problem, or what do they want to achieve?"),
    ("conditions", "Medical conditions and past surgery", "area", ""),
    ("medication", "Medication", "area", ""),
    ("allergies", "Allergies", "text", ""),
    ("activity", "Activity, sport and goals", "area", "Work, exercise, sport, and what they'd like to get back to"),
    ("alerts", "Alerts for the clinician", "area", "e.g. blood thinners, osteoporosis, pacemaker, pregnancy"),
]

PRIVACY_LABEL = "Given the privacy notice: how Chudleigh Health Hub uses and keeps their information"
TREATMENT_INFO_LABEL = ("Told what examination and treatment involve, and that they can ask questions or stop at any time "
                        "(consent to each treatment is still recorded in the clinical note)")

NEXT_STEPS = [
    ("case_history", "🗒️ Case history: osteopathy or physio"),
    ("longevity", "🔬 Longevity assessment"),
    ("plan", "🧭 Bespoke plan"),
    ("portal", "📲 Email them their app login"),
]
DISCIPLINES = ("Osteopathy", "Physiotherapy")
PAID_IN_CLINIC = "clinic"
PAY_IN_APP = "app"

# The intake boxes that also live in the notes' Patient details (clinical/details)
DETAIL_KEYS = ("dob", "sex", "address", "gp", "emergency", "occupation", "activity", "conditions", "medication", "allergies", "alerts")


def tidy_name(name) -> str:
    """A name with spaces tidied, so the record, the notes search and the report screen all match it."""
    return " ".join(str(name or "").split())[:NAME_MAX]


def as_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def clean_intake(raw: dict, sex_choices) -> dict:
    """The form's answers, tidied. email and mobile are None when they don't look right ("" when empty)."""
    raw = raw or {}
    d = as_date(raw.get("dob"))
    out = {"name": tidy_name(raw.get("name")), "dob": d.isoformat() if d else "",
           "sex": raw.get("sex") if raw.get("sex") in sex_choices else "",
           "email": clean_email(raw.get("email")), "mobile": clean_uk_mobile(raw.get("mobile"))}
    for key, _label, kind, _ph in ABOUT + HEALTH:
        if key in out:
            continue
        out[key] = clean_note(raw.get(key), limit=TEXT_MAX, single_line=(kind == "text"))
    return out


def intake_problems(clean: dict, care_ok: bool, marketing_ok: bool, current_email: str, today: datetime.date) -> list:
    """Reasons the intake can't be saved."""
    problems = []
    if len(clean.get("name", "").split()) < 2:
        problems.append("Add the patient's full name (first name and surname).")
    if clean.get("email") is None:
        problems.append("That email address doesn't look right.")
    elif current_email and not clean.get("email"):
        problems.append("Removing the email stops this patient signing in to their app. Change it under 'Patient portal for any patient' "
                        "if you mean to.")
    if clean.get("mobile") is None:
        problems.append("That mobile number isn't a UK mobile number (07…).")
    d = as_date(clean.get("dob"))
    if d and d > today:
        problems.append("The date of birth can't be in the future.")
    if (care_ok or marketing_ok) and not (clean.get("email") or clean.get("mobile")):
        problems.append("Add an email or mobile number for the messages they agreed to.")
    return problems


def details_from_intake(clean: dict) -> dict:
    """The part of the intake kept in the notes' Patient details."""
    return {k: clean.get(k) or "" for k in DETAIL_KEYS}


def note_prefill(clean: dict) -> dict:
    """The boxes of an Initial consultation note that the intake can fill in."""
    meds = clean.get("medication") or ""
    if clean.get("allergies"):
        meds = (meds + "\n" if meds else "") + f"Allergies: {clean['allergies']}"
    social = "\n".join(f"{label}: {clean[k]}" for k, label in (("occupation", "Occupation"), ("activity", "Activity, sport and goals"))
                       if clean.get(k))
    out = {"pc": clean.get("reason") or "", "pmh": clean.get("conditions") or "", "meds": meds, "social": social}
    return {k: v for k, v in out.items() if v}


def age_on(dob, today: datetime.date):
    d = as_date(dob)
    if not d:
        return None
    return today.year - d.year - ((today.month, today.day) < (d.month, d.day))


def report_prefill(clean: dict, today: datetime.date) -> dict:
    """What the Longevity report screen can be filled in with (its own widget keys)."""
    out = {"p_name": clean.get("name") or "", "p_sex": clean.get("sex") if clean.get("sex") in ("Male", "Female") else "Not stated"}
    age = age_on(clean.get("dob"), today)
    if age is not None and 0 <= age <= 120:
        out["p_age"] = age
    if clean.get("email"):
        out["p_email"] = clean["email"]
    return out


def services_after(current, steps, discipline: str) -> list:
    """The services the patient is seen for, once the chosen next steps are added (nothing is taken away)."""
    services = [s for s in (current or [])]
    add = []
    if "case_history" in steps and discipline in DISCIPLINES:
        add.append(discipline)
    if "longevity" in steps:
        add.append("Longevity")
    for s in add:
        if s not in services:
            services.append(s)
    return services


def step_problems(steps, clean: dict) -> list:
    """Reasons the chosen next steps can't go ahead."""
    problems = []
    if not steps:
        problems.append("Tick at least one next step.")
    if ("portal" in steps or "plan" in steps) and not clean.get("email"):
        problems.append("Add their email to the intake first: they sign in to their app with it.")
    return problems
