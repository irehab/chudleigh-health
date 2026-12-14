"""Clinical notes: the clinician's own treatment records, kept on the same patient record as the portal, reports and plans.

What it does
  - One record per patient. Notes sit under the patient's existing record (longevity_reports/{key}), so their name, email,
    mobile and services are the ones the rest of the app already uses for invitations, reminders and plans.
  - Templates: an initial consultation (case history), a follow-up (SOAP) and a general note (phone call, letter, admin).
  - Autosave: a note saves itself as a draft each time a box changes (when you move to the next box) and when a drawing is
    attached, so closing the page loses at most the box being typed. 'Save draft' saves straight away.
  - Draft, then sign. A draft can be edited or deleted. A signed note is locked: it can't be edited or deleted, only added to
    with a dated addendum carrying the author's name. A fingerprint (SHA-256) of the note is stored when it is signed, and the
    screen shows whether the note still matches it.
  - Every opening of a patient's notes, and every save, signature, addendum, deletion and export, goes in the audit log.
  - Drawings: each note can carry one drawing, on a body chart (front and back) or a blank page, drawn with a finger, mouse or
    stylus. It is kept with the note, shown with it, included in the export and locked by the signature like the typed boxes.
  - Export: the whole clinical record for one patient as a printable page (Print, then Save as PDF), for subject access
    requests or a transfer to another practitioner.
  - Patients never see their notes. They see only what the clinician chooses to share: the patient-facing boxes of a signed note
    (short-, medium- and long-term plan, and advice and exercises), shown in their patient portal as "Your plan from your
    clinician". From the same screen the clinician can email the patient their portal login, or tell them their plan is ready.
  - AI suggestions (clinician only, optional): once a note has an assessment, the clinician can ask the app's AI service for
    the most likely diagnosis when no clinical impression is recorded, treatment suggestions, a short-, medium- and long-term patient plan (with suggested numbers of treatments, and maintenance in
    the long term) and exercises. Only the clinical boxes, the alerts and the patient's age in years are sent:
    never their name, date of birth or contact details. Nothing goes into the note unless the clinician adds it, and a note
    that used a suggestion says so in the export. The exercise list is written so it can be built quickly in VALD's Program
    Builder (VALD has no way for other software to create programmes).

Who can see notes
  NOTES_USERS (Google accounts, separated by commas) limits notes to those people; it needs the Google sign-in (CLINICIAN_AUTH=iap),
  because only that tells the app who is signed in. Left empty, anyone signed in to the clinician dashboard can see notes, which
  is right while only one person uses it. With the shared password, notes are signed with NOTES_DEFAULT_AUTHOR.

Record keeping
  The patient's last consultation date is kept on their record (last_consultation), so the app's 8-year clean-up counts from it.
  A patient with a date of birth on file is never removed before their 25th birthday (Osteopathic Practice Standard D5).

Stored in Firestore:
  longevity_reports/{key}/clinical_notes/{note_id}   one document per note
  longevity_reports/{key}/clinical/details           date of birth, address, GP, emergency contact, occupation, alerts

The functions at the top are plain Python (tested in tests/test_clinical_notes.py); the screens below them need Streamlit.
"""
import base64
import binascii
import datetime
import hashlib
import json
import os
import re
import secrets
import time

from helpers import clean_email, clean_note, clean_uk_mobile, esc, friendly_date, strip_code_fences

NOTES = "clinical_notes"
CLINICAL = "clinical"
CARE_PLANS = "care_plans"   # what the patient sees: longevity_reports/{key}/care_plans/{note_id}
INTAKE_DOC = "intake"       # the new patient intake: longevity_reports/{key}/clinical/intake (see intake.py)
DETAILS_DOC = "details"
FIELD_MAX = 6000            # characters in one box of a note
DETAIL_MAX = 600
ADDENDUM_MAX = 3000
MAX_ADDENDA = 60            # keeps a note well under Firestore's 1 MB limit
CHILD_KEEP_UNTIL_AGE = 25
DRAWING_MAX_BYTES = 600_000  # one drawing as a PNG; a busy body chart is usually well under 150 KB

CONSENT_LABEL = "Valid consent to examination and treatment obtained"

# Each template: (field key, label, height of the box, placeholder)
TEMPLATES = {
    "initial": {
        "name": "Initial consultation",
        "fields": [
            ("pc", "Presenting complaint", 68, "What brings them in, in their words"),
            ("hpc", "History of presenting complaint", 120, "Onset, mechanism, duration, aggravating/easing, 24-hour pattern, previous episodes"),
            ("pmh", "Past medical history", 90, "Conditions, surgery, injuries, investigations"),
            ("meds", "Medication and allergies", 68, ""),
            ("social", "Family, social and occupational history", 90, "Work, activity, sport, sleep, stress"),
            ("red_flags", "Red flags / screening", 90, "What was asked and the answers"),
            ("exam", "Examination findings", 140, "Observation, active/passive movement, palpation, neuro, special tests"),
            ("impression", "Clinical impression (diagnosis)", 68, "Your working diagnosis. Leave it empty and the AI will suggest the most likely"),
            ("assessment", "Assessment / clinical reasoning", 90, "Differentials, contributing factors, irritability, stage"),
            ("treatment", "Treatment given", 90, "Techniques and areas"),
            ("advice", "Advice and exercises", 90, "Written for the patient: shown in their app if you share this note"),
            ("short", "Patient plan: short term (next 1–2 weeks)", 68, "Written for the patient: shown in their app if you share this note"),
            ("medium", "Patient plan: medium term (next 4–6 weeks)", 68, "Written for the patient: shown in their app if you share this note"),
            ("long", "Patient plan: long term (3 months and beyond)", 68, "Written for the patient: shown in their app if you share this note"),
            ("plan", "Clinical plan", 68, "Further treatment, referral, re-assessment (not shown to the patient)"),
        ],
        "consent": True,
    },
    "follow_up": {
        "name": "Follow-up (SOAP)",
        "fields": [
            ("s", "Subjective", 100, "Response to last treatment, changes, new symptoms"),
            ("o", "Objective", 100, "Findings today"),
            ("impression", "Clinical impression (diagnosis)", 68, "Your working diagnosis. Leave it empty and the AI will suggest the most likely"),
            ("a", "Assessment / progress", 80, "How it is responding, and any change in your thinking"),
            ("p", "Plan and treatment given", 100, ""),
            ("advice", "Advice and exercises", 80, "Written for the patient: shown in their app if you share this note"),
            ("short", "Patient plan: short term (next 1–2 weeks)", 68, "Written for the patient: shown in their app if you share this note"),
            ("medium", "Patient plan: medium term (next 4–6 weeks)", 68, "Written for the patient: shown in their app if you share this note"),
            ("long", "Patient plan: long term (3 months and beyond)", 68, "Written for the patient: shown in their app if you share this note"),
        ],
        "consent": True,
    },
    "general": {
        "name": "General note",
        "fields": [("text", "Note", 160, "Phone call, letter, email, cancellation, admin")],
        "consent": False,
    },
}

# The boxes a patient can see, in the order and with the headings their app shows
PATIENT_SECTIONS = [("short", "Next 1–2 weeks"), ("medium", "Next 4–6 weeks"), ("long", "3 months and beyond"),
                    ("advice", "Advice and exercises")]

SEX_CHOICES = ["", "Female", "Male", "Intersex", "Prefer not to say"]

DETAIL_FIELDS = [
    ("dob", "Date of birth"),
    ("address", "Address"),
    ("gp", "GP and surgery"),
    ("emergency", "Emergency contact"),
    ("sex", "Sex"),
    ("occupation", "Occupation"),
    ("activity", "Activity, sport and goals"),
    ("conditions", "Medical conditions and past surgery"),
    ("medication", "Medication"),
    ("allergies", "Allergies"),
    ("alerts", "Alerts (shown at the top of every note)"),
]

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


# --- Plain logic ---
def new_note_id() -> str:
    return "n-" + secrets.token_hex(8)


def as_date(value):
    """An ISO date text (or a date) as a date, or None."""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    s = str(value or "").strip()[:10]
    if _DATE_RE.fullmatch(s):
        try:
            return datetime.date.fromisoformat(s)
        except ValueError:
            return None
    return None


def can_see_notes(email: str, allowed: set) -> bool:
    """With no list, anyone signed in to the clinician dashboard. With a list, only those Google accounts."""
    if not allowed:
        return True
    return bool(email) and email.strip().lower() in allowed


def clean_fields(template: str, raw: dict) -> dict:
    """Keep only the template's boxes, tidied and cut to length. Empty boxes are dropped."""
    out = {}
    for key, _label, _h, _ph in TEMPLATES[template]["fields"]:
        text = clean_note((raw or {}).get(key), limit=FIELD_MAX)
        if text:
            out[key] = text
    return out


def note_problems(template: str, consultation_date, fields: dict, today: datetime.date) -> list:
    """Reasons a note can't be saved."""
    problems = []
    if template not in TEMPLATES:
        problems.append("Choose a type of note.")
        return problems
    d = as_date(consultation_date)
    if not d:
        problems.append("Add the date of the consultation.")
    elif d > today:
        problems.append("The consultation date can't be in the future.")
    if not fields:
        problems.append("The note is empty.")
    return problems


def fingerprint(note: dict) -> str:
    """SHA-256 of what was signed: type, consultation date, the boxes, consent and author. Addenda are fingerprinted separately."""
    payload = {
        "template": note.get("template"),
        "consultation_date": note.get("consultation_date"),
        "fields": note.get("fields") or {},
        "consent": bool(note.get("consent")),
        "author": note.get("author") or "",
    }
    if note.get("drawing"):          # only when there is one, so notes signed before drawings existed still match
        payload["drawing"] = hashlib.sha256(note["drawing"].encode("ascii")).hexdigest()
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def drawing_from_value(value) -> str:
    """The drawing pad's value as the base64 text of a PNG, ready to store. Raises ValueError if it isn't a PNG or is too big."""
    url = (value or {}).get("png") if isinstance(value, dict) else None
    prefix = "data:image/png;base64,"
    if not isinstance(url, str) or not url.startswith(prefix):
        raise ValueError("That drawing couldn't be read. Please press ✓ Attach to note again.")
    b64 = url[len(prefix):]
    try:
        raw = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("That drawing couldn't be read. Please press ✓ Attach to note again.")
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("That drawing couldn't be read. Please press ✓ Attach to note again.")
    if len(raw) > DRAWING_MAX_BYTES:
        raise ValueError("That drawing is too detailed to store. Clear some of it, or split it across two notes.")
    return b64


def addendum_fingerprint(text: str, by: str, at: str) -> str:
    return hashlib.sha256(json.dumps([text, by, at], ensure_ascii=False).encode("utf-8")).hexdigest()


def is_intact(note: dict) -> bool:
    """True when a signed note and its addenda still match the fingerprints taken when each was written."""
    if note.get("status") != "signed":
        return True
    if note.get("content_hash") != fingerprint(note):
        return False
    return all(a.get("hash") == addendum_fingerprint(a.get("text", ""), a.get("by", ""), a.get("at", "")) for a in note.get("addenda") or [])


def sort_notes(notes: list) -> list:
    """Newest consultation first; notes from the same day by when they were written."""
    def k(n):
        return (n.get("consultation_date") or "", str(n.get("created_iso") or ""))
    return sorted(notes, key=k, reverse=True)


def latest_consultation(notes: list) -> str:
    """The most recent consultation date among the notes, as ISO text, or ''."""
    dates = [n.get("consultation_date") for n in notes if as_date(n.get("consultation_date"))]
    return max(dates) if dates else ""


def add_years(d: datetime.date, years: int) -> datetime.date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:          # 29 February
        return d.replace(year=d.year + years, day=28)


def protected_as_child(dob, today: datetime.date) -> bool:
    """True while the patient is under 25: their records must be kept until their 25th birthday, whatever the last contact."""
    d = as_date(dob)
    return bool(d) and today < add_years(d, CHILD_KEEP_UNTIL_AGE)


def clean_details(raw: dict) -> dict:
    out = {}
    for key, _label in DETAIL_FIELDS:
        if key == "dob":
            d = as_date((raw or {}).get("dob"))
            out["dob"] = d.isoformat() if d else ""
        elif key == "sex":
            out["sex"] = (raw or {}).get("sex") if (raw or {}).get("sex") in SEX_CHOICES else ""
        else:
            out[key] = clean_note((raw or {}).get(key), limit=DETAIL_MAX)
    return out


IMPRESSION_FIELD = "impression"
PATIENT_KEYS = {k for k, _t in PATIENT_SECTIONS}
AI_LIST_MAX, AI_ITEM_MAX = 8, 300


def can_suggest(template: str, fields: dict) -> bool:
    """AI suggestions need some clinical detail: the impression, or enough history and findings to suggest one."""
    if template not in ("initial", "follow_up"):
        return False
    return any(v for k, v in (fields or {}).items() if k not in PATIENT_KEYS)


def previous_visits(notes: list, exclude_id: str = "", limit: int = 3) -> list:
    """The last few signed notes, newest first, as short summaries for the AI: date, impression, assessment and plan."""
    out = []
    for n in sort_notes([x for x in notes if x.get("status") == "signed" and x.get("id") != exclude_id])[:limit]:
        f = n.get("fields") or {}
        bits = [f"{label}: {f[k]}" for k, label in (("impression", "Impression"), ("assessment", "Assessment"), ("a", "Assessment"),
                                                     ("pc", "Presenting complaint"), ("s", "Subjective"), ("p", "Plan and treatment"),
                                                     ("treatment", "Treatment"), ("plan", "Clinical plan")) if f.get(k)]
        if bits:
            out.append(f"{n.get('consultation_date')}: " + " | ".join(b[:400] for b in bits))
    return out


def age_years(dob, today: datetime.date):
    d = as_date(dob)
    if not d:
        return None
    return today.year - d.year - ((today.month, today.day) < (d.month, d.day))


def ai_suggestion_prompt(template: str, fields: dict, alerts: str = "", age=None, sex: str = "", occupation: str = "",
                         activity: str = "", history: list = None, conditions: str = "", medication: str = "", allergies: str = "") -> str:
    """The request sent to the AI: the note's clinical boxes and non-identifying context (age in years, sex, occupation, activity,
    alerts, earlier visits). Never the patient's name, date of birth, address or contact details."""
    labels = {k: lab for k, lab, _h, _p in TEMPLATES[template]["fields"]}
    fields = fields or {}
    boxes = "\n".join(f"{labels.get(k, k)}: {v}" for k, v in fields.items() if k != IMPRESSION_FIELD)
    context = []
    if age is not None:
        context.append(f"Age: {age} years")
    if sex and sex != "Prefer not to say":
        context.append(f"Sex: {sex}")
    if occupation:
        context.append(f"Occupation: {occupation}")
    if activity:
        context.append(f"Activity, sport and goals: {activity}")
    if conditions:
        context.append(f"Medical conditions and past surgery: {conditions}")
    if medication:
        context.append(f"Medication: {medication}")
    if allergies:
        context.append(f"Allergies: {allergies}")
    if alerts:
        context.append(f"Clinical alerts: {alerts}")
    earlier = "\n".join(f"- {h}" for h in (history or []))
    impression = fields.get(IMPRESSION_FIELD, "")
    if impression:
        dx = (f"The clinician's clinical impression (diagnosis) is: {impression}\nBuild everything on this impression. If the rest of the note "
              "points strongly elsewhere, say so in \"impression.comment\", but do not replace it.")
    else:
        dx = ("The clinician has not recorded a clinical impression. From everything in the note, suggest the most likely diagnosis, "
              "2 to 4 differentials and the key findings for and against, and build the plan on the most likely one as a provisional "
              "impression for the clinician to confirm.")
    return f"""You are assisting a registered osteopath in a UK private musculoskeletal clinic. The clinician has written the note below
and wants suggestions they will review, edit and take responsibility for.

{dx}

Use all the detail given: age, sex, occupation, activity and goals, alerts, history, examination findings and any earlier visits
(how the problem has responded so far). Tailor everything to this person: the more detail there is, the more specific you should be.
List in "to_improve" the missing details that would most change or sharpen your suggestions (e.g. a specific test, sleep, aggravating load).

Base suggestions on current UK guidance and evidence (for example NICE guidance where it applies) and on what is within an
osteopath's scope of practice. Be specific and practical. Point out anything in the note that should be checked before treating
(possible red flags, contraindications or precautions from the alerts, e.g. anticoagulants or osteoporosis before high-velocity
techniques) and when onward referral would be appropriate. If the note is too thin to suggest safely, say so in "cautions".

Patient plan: write the short-, medium- and long-term plan in plain language for the patient (it may be shown in their app), as
2 to 4 short points each:
- short_term (next 1 to 2 weeks): settling symptoms, what to do and avoid, self-management, and the suggested number and frequency
  of treatments for this phase (e.g. "2 treatments, one a week").
- medium_term (next 4 to 6 weeks): rebuilding movement, strength and function, a realistic goal, the suggested number and
  frequency of treatments as they taper (e.g. "3 to 4 more treatments, every 2 weeks"), and when to re-assess.
- long_term (3 months and beyond): staying well and preventing recurrence, keeping up exercise and activity, and a suggested
  maintenance treatment frequency where it is appropriate (e.g. "a maintenance treatment every 6 to 8 weeks"), or say when it isn't needed.
Base treatment numbers on the presentation, its stage and the evidence; give a range rather than a fixed number.

Treatment and home advice: one specific item per line (one technique and area; one piece of advice), so each can be ticked on its own.
home_advice: practical self-management in plain language for the patient (activity changes, positions of ease, work set-up,
heat or ice, sleep, pacing), 3 to 6 items.

Exercises: name each one as it is commonly called (so it can be found in an exercise library such as VALD's Program Builder),
with a starting dose and one coaching cue. Keep to 3 to 6 exercises suited to the presentation and stage.

Patient:
{chr(10).join(context) or "No age, sex or other details recorded."}

Earlier visits (newest first):
{earlier or "None recorded."}

This visit:
{boxes or "Nothing else written."}

Reply with JSON only, in this form:
{{"impression": {{"from_clinician": {"true" if impression else "false"}, "most_likely": "the diagnosis the plan is built on",
   "differentials": ["..."], "reasoning": "key findings for and against, in one or two sentences", "comment": "only if the note points elsewhere"}},
 "treatment": ["one manual therapy technique and area per item, for this visit"],
 "home_advice": ["..."], "short_term": ["..."], "medium_term": ["..."], "long_term": ["..."],
 "exercises": [{{"name": "...", "dose": "e.g. 2 x 10, daily", "cue": "..."}}],
 "cautions": ["things to check or rule out"], "referral": "when to refer onward, or empty",
 "to_improve": ["details that would sharpen these suggestions"]}}"""


def parse_suggestions(text: str) -> dict:
    """The AI's reply, checked: only the expected keys, plain text, short lists. Raises ValueError if it can't be read."""
    try:
        data = json.loads(strip_code_fences(text))
    except (ValueError, TypeError):
        raise ValueError("The AI's reply couldn't be read. Please try again.")
    if not isinstance(data, dict):
        raise ValueError("The AI's reply couldn't be read. Please try again.")

    def items(key):
        out = []
        for v in (data.get(key) or [])[:AI_LIST_MAX] if isinstance(data.get(key), list) else []:
            t = clean_note(v, limit=AI_ITEM_MAX, single_line=True) if isinstance(v, str) else ""
            if t:
                out.append(t)
        return out
    exercises = []
    for e in (data.get("exercises") or [])[:AI_LIST_MAX] if isinstance(data.get("exercises"), list) else []:
        if isinstance(e, dict) and clean_note(e.get("name"), limit=120, single_line=True):
            exercises.append({k: clean_note(e.get(k), limit=lim, single_line=True) for k, lim in (("name", 120), ("dose", 80), ("cue", 200))})
    imp = data.get("impression") if isinstance(data.get("impression"), dict) else {}
    impression = {}
    if clean_note(imp.get("most_likely"), limit=AI_ITEM_MAX, single_line=True) if isinstance(imp.get("most_likely"), str) else "":
        impression = {"from_clinician": imp.get("from_clinician") is True,
                      "most_likely": clean_note(imp.get("most_likely"), limit=AI_ITEM_MAX, single_line=True),
                      "differentials": [clean_note(x, limit=200, single_line=True) for x in (imp.get("differentials") or [])[:5]
                                        if isinstance(x, str) and x.strip()] if isinstance(imp.get("differentials"), list) else [],
                      "reasoning": clean_note(imp.get("reasoning"), limit=600, single_line=True) if isinstance(imp.get("reasoning"), str) else "",
                      "comment": clean_note(imp.get("comment"), limit=400, single_line=True) if isinstance(imp.get("comment"), str) else ""}
    out = {"impression": impression, "treatment": items("treatment"), "home_advice": items("home_advice"), "short_term": items("short_term"), "medium_term": items("medium_term"),
           "long_term": items("long_term"), "exercises": exercises, "cautions": items("cautions"), "to_improve": items("to_improve"),
           "referral": clean_note(data.get("referral"), limit=AI_ITEM_MAX, single_line=True) if isinstance(data.get("referral"), str) else ""}
    if not any(out.values()):
        raise ValueError("The AI didn't suggest anything for this note. Add more detail and try again.")
    return out


def merge_ticked(current: str, all_items: list, ticked: list, bullet: str = "- ", own: str = "", old_own: str = "") -> str:
    """A box's text after ticking: lines the clinician wrote stay; suggestion lines are replaced by the ticked ones, in order;
    the clinician's own extra entry (e.g. their own working diagnosis) goes last."""
    suggested = {x.strip() for x in all_items} | {f"{bullet}{x}".strip() for x in all_items}
    if old_own:
        suggested.add(old_own.strip())
    kept = [ln for ln in (current or "").split("\n") if ln.strip() not in suggested]
    while kept and not kept[-1].strip():
        kept.pop()
    lines = kept + [f"{bullet}{x}" for x in ticked]
    if own.strip():
        lines.append(own.strip())
    return "\n".join(lines)[:FIELD_MAX]


def exercise_item(e: dict) -> str:
    return e["name"] + (f": {e['dose']}" if e.get("dose") else "") + (f" ({e['cue']})" if e.get("cue") else "")


def exercise_lines(exercises: list) -> str:
    """The exercise list as plain lines, to paste into a note or build in VALD."""
    return "\n".join(f"- {exercise_item(e)}" for e in exercises)


def care_plan_from_note(note: dict) -> dict:
    """What the patient sees from a note: the patient-facing boxes only, or {} if it has none."""
    fields = note.get("fields") or {}
    plan = {k: fields[k] for k, _t in PATIENT_SECTIONS if fields.get(k)}
    if not plan:
        return {}
    return {**plan, "consultation_date": note.get("consultation_date") or "", "clinician": note.get("author") or ""}


def _lines(text: str) -> str:
    return esc(text).replace("\n", "<br>")


def build_record_html(name: str, profile: dict, details: dict, notes: list, exported_by: str, now: datetime.datetime) -> str:
    """The whole clinical record for one patient as a self-contained page to print or save as PDF."""
    rows = [("Name", name), ("Email", profile.get("email") or ""), ("Mobile", profile.get("mobile") or "")]
    for key, label in DETAIL_FIELDS:
        value = (details or {}).get(key) or ""
        rows.append((label.split(" (")[0], friendly_date(value) if key == "dob" and value else value))
    detail_html = "".join(f"<tr><th>{esc(k)}</th><td>{_lines(v)}</td></tr>" for k, v in rows if v)
    parts = []
    for n in sort_notes(notes):
        t = TEMPLATES.get(n.get("template"), TEMPLATES["general"])
        labels = {k: lab for k, lab, _h, _p in t["fields"]}
        status = (f"Signed by {esc(n.get('signed_by') or n.get('author'))} on {esc(n.get('signed_iso', '')[:16].replace('T', ' '))}"
                  if n.get("status") == "signed" else "DRAFT: not signed")
        body = "".join(f"<h4>{esc(labels.get(k, k))}</h4><p>{_lines(v)}</p>" for k, v in (n.get("fields") or {}).items())
        if n.get("drawing"):
            body += f"<h4>Drawing</h4><p><img alt='Drawing' style='max-width:100%;border:1px solid #E2E4E3' src='data:image/png;base64,{esc(n['drawing'])}'></p>"
        if n.get("shared_iso"):
            body += f"<p class='meta'>Advice and plan shared with the patient in their portal on {esc(n['shared_iso'][:10])}.</p>"
        if n.get("ai_assisted"):
            body += "<p class='meta'>AI suggestions were used in preparing this note. The clinician reviewed and edited them.</p>"
        if t.get("consent"):
            body += f"<p><b>{esc(CONSENT_LABEL)}:</b> {'Yes' if n.get('consent') else 'Not recorded'}</p>"
        for a in n.get("addenda") or []:
            body += (f"<div class='add'><b>Addendum, {esc(a.get('at', '')[:16].replace('T', ' '))}, {esc(a.get('by'))}</b>"
                     f"<p>{_lines(a.get('text', ''))}</p></div>")
        parts.append(f"<section><h3>{esc(friendly_date(n.get('consultation_date')))} · {esc(t['name'])}</h3>"
                     f"<p class='meta'>Author: {esc(n.get('author'))} · {status}</p>{body}</section>")
    notes_html = "".join(parts) or "<p>No clinical notes.</p>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Clinical record: {esc(name)}</title>
<style>
body {{ font-family: Lato, Arial, sans-serif; color: #2F3130; max-width: 820px; margin: 24px auto; padding: 0 16px; line-height: 1.45; }}
h1 {{ font-family: Georgia, serif; font-weight: 600; margin-bottom: 4px; }} h3 {{ margin: 0 0 4px; color: #336E76; }}
h4 {{ margin: 12px 0 2px; font-size: 14px; }} p {{ margin: 2px 0 6px; }} .meta {{ color: #5E615F; font-size: 13px; }}
table {{ border-collapse: collapse; margin: 12px 0 20px; }} th {{ text-align: left; padding: 3px 14px 3px 0; vertical-align: top; color: #5E615F; font-weight: 400; }}
section {{ border-top: 1px solid #E2E4E3; padding: 14px 0; page-break-inside: avoid; }}
.add {{ background: #F4F4F2; border-left: 3px solid #3D7F88; padding: 6px 10px; margin-top: 8px; }}
.foot {{ color: #5E615F; font-size: 12px; margin-top: 24px; }}
</style></head><body>
<h1>Clinical record</h1>
<p class="meta">Chudleigh Health Hub · 90 Fore Street, Chudleigh TQ13 0HT · Confidential</p>
<table>{detail_html}</table>
{notes_html}
<p class="foot">Exported {esc(now.strftime('%d %b %Y %H:%M'))} UTC by {esc(exported_by)}.</p>
</body></html>"""


# --- Firestore ---
def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def load_notes(db, reports: str, key: str) -> list:
    return [{"id": d.id, **(d.to_dict() or {})} for d in db.collection(reports).document(key).collection(NOTES).stream()]


def load_details(db, reports: str, key: str) -> dict:
    snap = db.collection(reports).document(key).collection(CLINICAL).document(DETAILS_DOC).get()
    return (snap.to_dict() or {}) if snap.exists else {}


def _touch_profile(db, reports: str, key: str, notes: list):
    """Keep the patient's last consultation date on their record, so the record clean-up counts from it."""
    from google.cloud import firestore
    db.collection(reports).document(key).set(
        {"last_consultation": latest_consultation([n for n in notes if n.get("status") in ("draft", "signed")]),
         "updated_at": firestore.SERVER_TIMESTAMP}, merge=True)


def start_intake_note(db, reports: str, key: str, prefill: dict, who: str, today: datetime.date) -> str:
    """An Initial consultation draft with the intake's answers filled in. If one started from an intake is still unsigned, that one
    is used again (so saving the intake twice doesn't make two). Returns the note id."""
    for n in load_notes(db, reports, key):
        if n.get("from_intake") and n.get("status") != "signed":
            return n["id"]
    note_id = new_note_id()
    state = note_state("initial", today, clean_fields("initial", prefill), False, "", False, True)
    _write_note(db, reports, key, note_id, state, who, sign=False)
    db.collection(reports).document(key).collection(NOTES).document(note_id).set({"from_intake": True}, merge=True)
    _touch_profile(db, reports, key, [{**state, "status": "draft"}] + [n for n in load_notes(db, reports, key) if n.get("id") != note_id])
    return note_id


def load_shared(db, reports: str, key: str) -> dict:
    """The care plans shown in the patient's portal, by note id."""
    return {d.id: (d.to_dict() or {}) for d in db.collection(reports).document(key).collection(CARE_PLANS).stream()}


def share_note(db, reports: str, key: str, note_id: str, note: dict, who: str) -> bool:
    """Show a signed note's patient-facing boxes in the patient's portal. Returns False if it has nothing for the patient."""
    from google.cloud import firestore
    plan = care_plan_from_note(note)
    if not plan:
        return False
    ref = db.collection(reports).document(key)
    now = _now_iso()
    ref.collection(CARE_PLANS).document(note_id).set({**plan, "shared_iso": now, "shared_by": who, "shared_at": firestore.SERVER_TIMESTAMP})
    ref.collection(NOTES).document(note_id).set({"shared_iso": now, "shared_by": who}, merge=True)
    ref.set({"care_plan_updated": now}, merge=True)
    return True


def unshare_note(db, reports: str, key: str, note_id: str):
    ref = db.collection(reports).document(key)
    ref.collection(CARE_PLANS).document(note_id).delete()
    ref.collection(NOTES).document(note_id).set({"shared_iso": "", "unshared_iso": _now_iso()}, merge=True)


def delete_all(db, reports: str, key: str):
    """Remove a patient's notes and clinical details (used by the app's deletion and record clean-up)."""
    ref = db.collection(reports).document(key)
    for d in ref.collection(NOTES).stream():
        d.reference.delete()
    for d in ref.collection(CLINICAL).stream():
        d.reference.delete()
    for d in ref.collection(CARE_PLANS).stream():
        d.reference.delete()


def export_data(db, reports: str, key: str) -> dict:
    ref = db.collection(reports).document(key)
    intake = ref.collection(CLINICAL).document(INTAKE_DOC).get()
    return {"clinical_details": load_details(db, reports, key), "clinical_intake": (intake.to_dict() or {}) if intake.exists else {},
            "clinical_notes": sort_notes(load_notes(db, reports, key)),
            "care_plans_shared": [{"id": d.id, **(d.to_dict() or {})} for d in ref.collection(CARE_PLANS).stream()]}


# --- Screens ---
def _st():
    import streamlit as st
    return st


TAB_LABELS = ("Notes", "New note", "Patient details", "Export")


def tabs_key(key: str) -> str:
    """The session key of a patient's notes tabs: set it to a tab label to open that tab."""
    return f"cn_tabs::{key}"


def open_tab(key: str, tab: str):
    """Make this patient's notes panel open on a tab the next time it is drawn (safe to call from a button callback or another screen)."""
    if tab in TAB_LABELS:
        _st().session_state[f"cn_tab_next::{key}"] = tab


def open_note_for(key: str, note_id: str):
    """Make the notes panel open this patient's note in 'New note' the next time it is drawn (used by the intake)."""
    _st().session_state[f"cn_new_id::{key}"] = note_id
    open_tab(key, "New note")


_SKETCH = None


def _sketch_pad(key: str, initial: str = ""):
    """The drawing pad (sketch_component/index.html). Returns its value once ✓ Attach to note has been pressed, else None."""
    global _SKETCH
    if _SKETCH is None:
        import streamlit.components.v1 as components
        _SKETCH = components.declare_component("note_sketch", path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "sketch_component"))
    return _SKETCH(key=key, initial=f"data:image/png;base64,{initial}" if initial else "", default=None)


def _drawing_section(prefix: str, note_id: str, existing: str):
    """The 'Add a drawing' switch and pad above a note. Keeps the attached drawing in the session until the note is saved."""
    st = _st()
    held = f"cn_draw::{note_id}"
    on = st.toggle("✏️ Drawing / body chart", value=bool(existing), key=f"{prefix}::drawon",
                   help="Draw with a finger, mouse or stylus. Red for pain, blue for pins and needles or numbness.")
    if not on:
        if existing or st.session_state.get(held):
            st.caption("The drawing will be removed when you save this note. Switch this back on to keep it.")
        st.session_state[held] = ""
        return
    value = _sketch_pad(f"{prefix}::pad", existing)
    if value:
        try:
            st.session_state[held] = drawing_from_value(value)
        except ValueError as e:
            st.warning(str(e))
    elif held not in st.session_state or st.session_state[held] == "":
        st.session_state[held] = existing
    st.caption("✓ A drawing is attached and will be saved with the note." if st.session_state.get(held)
               else "Draw, then press ✓ Attach to note before saving.")


def _held_drawing(note_id: str, existing: str) -> str:
    return _st().session_state.get(f"cn_draw::{note_id}", existing) or ""


def _show_drawing(n):
    if n.get("drawing"):
        try:
            _st().image(base64.b64decode(n["drawing"]), caption="Drawing")
        except Exception:
            _st().caption("The drawing on this note couldn't be shown.")


def render_clinician(db, reports: str, who: str, fail, audit, pick_patient, allowed: bool, today=None, ai=None, ai_label: str = "",
                     ai_off_reason: str = "", invite=None, notify=None):
    """The clinical notes screen: choose a patient, see their details and notes, write, sign and add to notes, export.

    ai: optional callable(prompt, json_mode=bool) -> str (the app's generate()); without it there are no AI suggestions.
    invite(key, profile): emails the patient their portal login. notify(key, profile) -> str: tells them their plan is ready."""
    st = _st()
    today = as_date(today) or datetime.date.today()
    if not allowed:
        st.info("Clinical notes are limited to named clinicians, and you're not one of them. Ask the practice owner to add your Google account.")
        return
    key, profile = pick_patient()
    if not key:
        return
    seen_key = f"cn_opened::{key}"
    if not st.session_state.get(seen_key):
        audit("clinical_notes_opened", key)
        st.session_state[seen_key] = True
    try:
        notes, details, shared = load_notes(db, reports, key), load_details(db, reports, key), load_shared(db, reports, key)
    except Exception:
        fail("Couldn't load this patient's notes. Please try again.", "Clinical notes load failed")
        return
    name = profile.get("name") or key

    just = st.session_state.get(f"cn_just_shared::{key}")
    if just:
        st.success("🔒 Note signed, and the advice and patient plan are now in the patient's app.")
        if _app_login_controls(key, {"profile": profile, "invite": invite, "notify": notify}, f"just::{just}") or \
                st.button("OK", key=f"cn_just_ok::{just}"):
            st.session_state.pop(f"cn_just_shared::{key}", None)
    wanted = st.session_state.pop(f"cn_tab_next::{key}", None)
    if wanted in TAB_LABELS:
        st.session_state[tabs_key(key)] = wanted
    t_notes, t_new, t_details, t_export = st.tabs(list(TAB_LABELS), key=tabs_key(key), on_change="rerun")

    ctx = {"ai": ai, "ai_label": ai_label, "ai_off": ai_off_reason, "shared": shared, "profile": profile, "invite": invite, "notify": notify, "alerts": details.get("alerts") or "", "age": age_years(details.get("dob"), today),
           "sex": details.get("sex") or "", "occupation": details.get("occupation") or "", "activity": details.get("activity") or "", "notes": notes,
           "conditions": details.get("conditions") or "", "medication": details.get("medication") or "", "allergies": details.get("allergies") or ""}
    with t_notes:
        _render_notes(db, reports, key, notes, who, fail, audit, ctx)
    with t_new:
        _render_new_note(db, reports, key, notes, who, fail, audit, today, ctx)
    with t_details:
        _render_details(db, reports, key, profile, details, who, fail, audit, today)
    with t_export:
        st.caption("The patient's whole clinical record as a page you can print or save as a PDF. Use it for a subject access request "
                   "(answer within one month) or to send notes to another practitioner with the patient's consent.")
        if st.button("Prepare the record", key=f"cn_exp::{key}"):
            html = build_record_html(name, profile, details, notes, who, datetime.datetime.now(datetime.timezone.utc))
            audit("clinical_notes_exported", key, notes=len(notes))
            st.download_button("⬇️ Download the clinical record", data=html, file_name=f"clinical-record-{today.isoformat()}.html",
                               mime="text/html", key=f"cn_dl::{key}")
            st.caption("Open the file and choose Print, then Save as PDF. It holds health information: don't leave copies on shared computers.")


def _render_notes(db, reports, key, notes, who, fail, audit, ctx=None):
    st = _st()
    if not notes:
        st.info("No notes yet. Use 'New note'.")
        return
    drafts = [n for n in notes if n.get("status") != "signed"]
    if drafts:
        st.warning(f"{len(drafts)} note(s) not signed yet. Sign each note once it's complete.")
    writing = st.session_state.get(f"cn_new_id::{key}")
    for n in sort_notes(notes):
        if n.get("id") == writing and n.get("status") != "signed":
            st.caption(f"✏️ {friendly_date(n.get('consultation_date'))}: the note you're writing is open in 'New note'.")
            continue
        t = TEMPLATES.get(n.get("template"), TEMPLATES["general"])
        signed = n.get("status") == "signed"
        title = f"{friendly_date(n.get('consultation_date'))} · {t['name']} · " + ("🔒 signed" if signed else "✏️ draft")
        with st.expander(title, expanded=not signed):
            if signed:
                _render_signed(db, reports, key, n, t, who, fail, audit, ctx)
            else:
                _render_draft(db, reports, key, n, notes, who, fail, audit, ctx)


def _show_fields(n, t):
    st = _st()
    labels = {k: lab for k, lab, _h, _p in t["fields"]}
    for k, v in (n.get("fields") or {}).items():
        st.markdown(f"**{esc(labels.get(k, k))}**")
        st.text(v)
    _show_drawing(n)
    if t.get("consent"):
        st.caption(f"{CONSENT_LABEL}: {'yes' if n.get('consent') else 'not recorded'}")


def _render_signed(db, reports, key, n, t, who, fail, audit, ctx=None):
    st = _st()
    st.caption(f"Author: {n.get('author')} · signed by {n.get('signed_by')} on {str(n.get('signed_iso', ''))[:16].replace('T', ' ')} UTC"
               + (f" · written {str(n.get('created_iso', ''))[:10]}" if str(n.get("created_iso", ""))[:10] != n.get("consultation_date") else ""))
    if not is_intact(n):
        st.error("This note no longer matches the fingerprint taken when it was signed. It may have been changed outside the app.")
    _show_fields(n, t)
    for a in n.get("addenda") or []:
        st.info(f"**Addendum, {a.get('at', '')[:16].replace('T', ' ')} UTC, {a.get('by')}**\n\n{a.get('text', '')}")
    _share_controls(db, reports, key, n, who, fail, audit, ctx or {})
    if len(n.get("addenda") or []) >= MAX_ADDENDA:
        st.caption("This note has as many addenda as it can hold. Write a general note instead.")
        return
    with st.form(f"cn_add::{key}::{n['id']}", clear_on_submit=True):
        text = st.text_area("Add an addendum (signed notes can't be changed)", max_chars=ADDENDUM_MAX, height=80,
                            key=f"cn_add_text::{n['id']}")   # one per signed note: each needs its own name
        if st.form_submit_button("Add addendum"):
            text = clean_note(text, limit=ADDENDUM_MAX)
            if not text:
                st.warning("The addendum is empty.")
                return
            from google.cloud import firestore
            at = _now_iso()
            entry = {"text": text, "by": who, "at": at, "hash": addendum_fingerprint(text, who, at)}
            try:
                db.collection(reports).document(key).collection(NOTES).document(n["id"]).update({"addenda": firestore.ArrayUnion([entry])})
                audit("clinical_note_addendum", key, note=n["id"])
            except Exception:
                fail("The addendum couldn't be saved. Please try again.", "Clinical note addendum failed")
                return
            st.rerun()


def uk_time(ts: float) -> str:
    """A time as HH:MM in UK time (British Summer Time from the last Sunday of March to the last Sunday of October, 01:00 UTC)."""
    t = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)

    def last_sunday(month):
        d = datetime.datetime(t.year, month, 31, 1, tzinfo=datetime.timezone.utc)
        return d - datetime.timedelta(days=(d.weekday() + 1) % 7)
    if last_sunday(3) <= t < last_sunday(10):
        t += datetime.timedelta(hours=1)
    return t.strftime("%H:%M")


def note_state(template: str, consultation_date, fields: dict, consent: bool, drawing: str, ai_assisted: bool = False,
               share: bool = False) -> dict:
    """What a note holds, to tell whether it has changed since it was last saved."""
    d = as_date(consultation_date)
    return {"template": template, "consultation_date": d.isoformat() if d else "", "fields": dict(fields or {}),
            "consent": bool(consent), "drawing": drawing or "", "ai_assisted": bool(ai_assisted), "share": bool(share)}


def _write_note(db, reports, key, note_id, state: dict, who: str, sign: bool) -> bool:
    """Save a note as a draft, or sign it. Never touches a note that is already signed. Returns True if the note is new."""
    from google.cloud import firestore
    ref = db.collection(reports).document(key).collection(NOTES).document(note_id)
    now = _now_iso()

    @firestore.transactional
    def _go(transaction):
        snap = ref.get(transaction=transaction)
        current = (snap.to_dict() or {}) if snap.exists else {}
        if current.get("status") == "signed":
            raise PermissionError("already signed")
        doc = {**state, "author": current.get("author") or who, "status": "draft",
               "updated_at": firestore.SERVER_TIMESTAMP, "updated_by": who}
        if not snap.exists:
            doc.update({"created_at": firestore.SERVER_TIMESTAMP, "created_iso": now, "addenda": []})
        if sign:
            doc.update({"status": "signed", "signed_by": who, "signed_iso": now, "signed_at": firestore.SERVER_TIMESTAMP})
            doc["content_hash"] = fingerprint(doc)
        transaction.set(ref, doc, merge=True)
        return not snap.exists
    return _go(db.transaction())


def _forget(note_id: str):
    st = _st()
    for k in (f"cn_saved::{note_id}", f"cn_saved_at::{note_id}", f"cn_draw::{note_id}", f"cn_ai::{note_id}", f"cn_ai_used::{note_id}"):
        st.session_state.pop(k, None)


def _editor(db, reports, key, note_id, existing: dict, template: str, notes, who, fail, audit, today, is_new: bool, ctx=None):
    """A note being written. It saves itself as a draft whenever a box changes (when you move to the next box), and when the
    drawing is attached. 'Save draft' saves straight away; 'Sign and lock' signs it."""
    st = _st()
    t = TEMPLATES[template]
    prefix = f"cn_ed::{note_id}"
    _drawing_section(prefix, note_id, existing.get("drawing") or "")
    d = st.date_input("Consultation date", value=as_date(existing.get("consultation_date")) or today, max_value=today,
                      format="DD/MM/YYYY", key=f"{prefix}::date")
    raw = {}
    for k, label, h, ph in t["fields"]:
        wkey = f"{prefix}::{k}"
        if wkey not in st.session_state:          # set once, so an AI suggestion can be added to the box without a clash
            st.session_state[wkey] = (existing.get("fields") or {}).get(k, "")
        raw[k] = st.text_area(label, height=h, max_chars=FIELD_MAX, placeholder=ph, key=wkey)
    consent = st.checkbox(CONSENT_LABEL, value=bool(existing.get("consent")), key=f"{prefix}::consent") if t.get("consent") else False
    has_patient_boxes = any(k == p for k, *_ in t["fields"] for p, _t in PATIENT_SECTIONS)
    share = st.checkbox("📲 Show the advice and patient plan in the patient's app when I sign this note", value=existing.get("share", True),
                        key=f"{prefix}::share", help="Only the 'Advice and exercises' and 'Patient plan' boxes are shown. Clinical boxes never are."
                        ) if has_patient_boxes else False
    _ai_section(key, note_id, prefix, template, clean_fields(template, raw), ctx or {}, fail, audit)
    c1, c2 = st.columns(2)
    save_now = c1.button("💾 Save draft", key=f"{prefix}::save", use_container_width=True)
    sign = c2.button("🔒 Sign and lock", key=f"{prefix}::sign", type="primary", use_container_width=True,
                     help="Once signed, the note can't be changed or deleted. You can add a dated addendum.")

    state = note_state(template, d, clean_fields(template, raw), consent, _held_drawing(note_id, existing.get("drawing") or ""),
                       bool(existing.get("ai_assisted") or st.session_state.get(f"cn_ai_used::{note_id}")), share)
    saved_key, at_key = f"cn_saved::{note_id}", f"cn_saved_at::{note_id}"
    last = st.session_state.get(saved_key)
    if last is None and existing:
        last = note_state(existing.get("template"), existing.get("consultation_date"), existing.get("fields"), existing.get("consent"),
                          existing.get("drawing"), existing.get("ai_assisted"), existing.get("share", True))
    has_content = bool(state["fields"] or state["drawing"])

    if sign:
        problems = note_problems(template, d, state["fields"] or ({"drawing": True} if state["drawing"] else {}), today)
        if t.get("consent") and not consent:
            problems.append(f"Tick '{CONSENT_LABEL}' before signing, or record in the note why it wasn't obtained and save it as a general note.")
        if problems:
            for p in problems:
                st.warning(p)
        else:
            try:
                _write_note(db, reports, key, note_id, state, who, sign=True)
                _touch_profile(db, reports, key, [x for x in notes if x.get("id") != note_id] + [{**state, "status": "signed"}])
                audit("clinical_note_signed", key, note=note_id, template=template)
                if share and share_note(db, reports, key, note_id, {**state, "author": existing.get("author") or who}, who):
                    audit("care_plan_shared", key, note=note_id)
                    st.session_state[f"cn_just_shared::{key}"] = note_id
            except PermissionError:
                st.warning("This note has already been signed, so it can't be changed. Reload to see it.")
                return
            except Exception:
                fail("The note couldn't be signed. Your writing is still on screen: please try again.", "Clinical note sign failed")
                return
            _forget(note_id)
            if is_new:
                st.session_state.pop(f"cn_new_id::{key}", None)
            st.rerun()
    elif has_content and (save_now or state != last):
        try:
            created = _write_note(db, reports, key, note_id, state, who, sign=False)
            if created or not last or last.get("consultation_date") != state["consultation_date"]:
                _touch_profile(db, reports, key, [x for x in notes if x.get("id") != note_id] + [{**state, "status": "draft"}])
            if created or save_now:
                audit("clinical_note_saved", key, note=note_id, template=template)
            st.session_state[saved_key] = state
            st.session_state[at_key] = time.time()
        except PermissionError:
            st.warning("This note has already been signed, so it can't be changed. Reload to see it.")
            return
        except Exception:
            fail("The draft couldn't be saved just now. Your writing is still on screen: press Save draft to try again.", "Clinical note autosave failed")
    elif save_now:
        st.info("Nothing to save yet.")

    if st.session_state.get(at_key):
        st.caption(f"✓ Draft saved at {uk_time(st.session_state[at_key])}. It saves itself each time you move to the next box.")
    elif existing:
        st.caption("Draft saved. Changes save themselves each time you move to the next box.")
    else:
        st.caption("Your note saves itself as a draft each time you move to the next box.")

    if existing or st.session_state.get(at_key):
        _discard(db, reports, key, note_id, notes, fail, audit, is_new)


def _app_login_controls(key, ctx, where: str):
    """After sharing: help the patient get into their app (email their login, or tell them their plan is ready). True if sent."""
    st = _st()
    profile = ctx.get("profile") or {}
    if not profile.get("email"):
        st.caption("📧 Add the patient's email under 'Patient details' so they can sign in to their app and see this.")
        return False
    if not profile.get("invited_at"):
        if ctx.get("invite") and st.button("📩 Email them their app login", key=f"cn_invite::{where}"):
            ctx["invite"](key, profile)
            profile["invited_at"] = True
            return True
        return False
    if ctx.get("notify") and st.button("📩 Tell them their plan is ready", key=f"cn_notify::{where}",
                                       help="A short email or text with no health details, only if they agreed to care messages."):
        st.info(ctx["notify"](key, profile))
        return True
    return False


def _share_controls(db, reports, key, n, who, fail, audit, ctx):
    st = _st()
    plan = care_plan_from_note(n)
    shared = (ctx.get("shared") or {}).get(n["id"])
    if not plan and not shared:
        return
    if shared:
        st.success(f"📲 The advice and patient plan from this note are in the patient's app (shared {str(shared.get('shared_iso', ''))[:10]}).")
        if st.session_state.get(f"cn_just_shared::{key}") != n["id"]:     # just signed: the message at the top already offers this
            _app_login_controls(key, ctx, n["id"])
        if st.button("Remove from the patient's app", key=f"cn_unshare::{n['id']}"):
            try:
                unshare_note(db, reports, key, n["id"])
                audit("care_plan_unshared", key, note=n["id"])
            except Exception:
                fail("It couldn't be removed just now. Please try again.", "Care plan unshare failed")
                return
            st.rerun()
        return
    if st.button("📲 Show the advice and patient plan in the patient's app", key=f"cn_share::{n['id']}"):
        try:
            share_note(db, reports, key, n["id"], n, who)
            audit("care_plan_shared", key, note=n["id"])
        except Exception:
            fail("It couldn't be shared just now. Please try again.", "Care plan share failed")
            return
        st.rerun()


def render_patient(db, reports: str, key: str, fail):
    """Patient portal: 'Your plan from your clinician', from the notes the clinician shared. Never shows clinical boxes."""
    st = _st()
    try:
        plans = sorted(load_shared(db, reports, key).values(), key=lambda p: (p.get("consultation_date") or "", p.get("shared_iso") or ""), reverse=True)
    except Exception:
        fail("Your plan couldn't be shown just now. Please try again shortly.", "Care plan portal load failed")
        return
    if not plans:
        return
    st.subheader("🩺 Your plan from your clinician")

    def show(p):
        for k, title in PATIENT_SECTIONS:
            if p.get(k):
                st.markdown(f"**{title}**")
                st.markdown(esc(p[k]).replace("\n", "  \n"))
    latest = plans[0]
    st.caption(f"From your visit on {friendly_date(latest.get('consultation_date'))}" + (f" with {latest['clinician'].split(',')[0]}" if latest.get("clinician") else "")
               + ". If anything isn't clear, or your symptoms change, call the clinic.")
    with st.container(border=True):
        show(latest)
    if len(plans) > 1:
        with st.expander("Earlier plans"):
            for p in plans[1:]:
                st.markdown(f"##### {friendly_date(p.get('consultation_date'))}")
                show(p)


# Which box each kind of suggestion is added to
AI_TARGETS = {
    "initial": {"impression": IMPRESSION_FIELD, "treatment": "treatment", "home_advice": "advice", "short_term": "short",
                "medium_term": "medium", "long_term": "long", "exercises": "advice"},
    "follow_up": {"impression": IMPRESSION_FIELD, "treatment": "p", "home_advice": "advice", "short_term": "short",
                  "medium_term": "medium", "long_term": "long", "exercises": "advice"},
}


def _sync_ticks(box_key: str, items: list, tick_keys: list, note_id: str, bullet: str = "- ", own_key: str = ""):
    """Tick-box callback: rebuild a note box from the ticked suggestions (runs before the page redraws, so the box shows it)."""
    st = _st()
    ticked = [x for x, k in zip(items, tick_keys) if st.session_state.get(k)]
    own = st.session_state.get(own_key, "") if own_key else ""
    old_own = st.session_state.get(f"{own_key}::prev", "") if own_key else ""
    st.session_state[box_key] = merge_ticked(st.session_state.get(box_key, ""), items, ticked, bullet, own, old_own)
    if own_key:
        st.session_state[f"{own_key}::prev"] = own
    st.session_state[f"cn_ai_used::{note_id}"] = True


def _flag(name: str):
    """Button callback: remember that the button was pressed (runs before the page redraws)."""
    _st().session_state[name] = True


def _ai_section(key, note_id, prefix, template, fields, ctx, fail, audit):
    st = _st()
    ai = ctx.get("ai")
    if template not in AI_TARGETS:
        st.caption("✨ AI suggestions are on Initial consultation and Follow-up notes.")
        return
    held = f"cn_ai::{note_id}"
    with st.container(border=True):
        st.markdown("**✨ AI suggestions**")
        if not ai:
            st.warning("AI suggestions aren't available because " + (ctx.get("ai_off") or "no AI service is set up on the server."))
            return
        ready = can_suggest(template, fields)
        if ready and not fields.get(IMPRESSION_FIELD):
            st.caption("No clinical impression yet: the AI will suggest the most likely diagnosis and build the plan on it, for you to confirm.")
        missing = [lab for k, lab in (("age", "date of birth"), ("sex", "sex"), ("occupation", "occupation"), ("activity", "activity and goals"))
                   if not ctx.get(k) and ctx.get(k) != 0]
        if missing:
            st.caption("Better plans come from more detail: add " + ", ".join(missing) + " under 'Patient details'.")
        # Always pressable, and the press is caught by a callback, so a tap that also closes the keyboard or leaves a box still counts.
        asked = f"cn_ai_req::{note_id}"
        st.button("✨ Suggest treatment, plan and exercises", key=f"{prefix}::ai", type="primary", use_container_width=True,
                  on_click=_flag, args=(asked,))
        if st.session_state.pop(asked, False):
            if not ready:
                st.warning("Write some history, findings or your clinical impression first, then press the button again.")
            else:
                with st.status("Asking the AI… this usually takes 10 to 30 seconds.", expanded=False) as status:
                    try:
                        reply = ai(ai_suggestion_prompt(template, fields, ctx.get("alerts", ""), ctx.get("age"), ctx.get("sex", ""),
                                                        ctx.get("occupation", ""), ctx.get("activity", ""),
                                                        previous_visits(ctx.get("notes") or [], note_id), ctx.get("conditions", ""),
                                                        ctx.get("medication", ""), ctx.get("allergies", "")), json_mode=True)
                        st.session_state[held] = {**parse_suggestions(reply), "v": secrets.token_hex(3)}
                        audit("clinical_note_ai_suggest", key, note=note_id)
                        status.update(label="✓ Suggestions ready below", state="complete")
                    except ValueError as e:
                        status.update(label=str(e), state="error")
                    except Exception:
                        status.update(label="The AI didn't answer. The reason is shown below.", state="error")
                        fail("The AI couldn't make suggestions just now. Please try again.", "Clinical note AI suggestion failed", ai=True)
        if ctx.get("ai_label"):
            st.caption(f"AI service: {ctx['ai_label']}")
        sugg = st.session_state.get(held)
        if not sugg:
            st.caption("Sent: this note, earlier visits, alerts, age, sex, occupation, activity, medical history, medication and allergies. "
                       "Never the patient's name, date of birth, address or contact details.")
            return
        labels = {k: lab for k, lab, _h, _p in TEMPLATES[template]["fields"]}
        targets = AI_TARGETS[template]
        v = sugg.get("v", "0")

        def ticks(kind: str, items: list, item_labels: list = None, bullet: str = "- ", own_key: str = ""):
            """One tick box per suggestion; ticking puts it in the note box, unticking takes it out."""
            box_key = f"{prefix}::{targets[kind]}"
            keys = [f"{prefix}::tick::{v}::{kind}::{i}" for i in range(len(items))]
            current = st.session_state.get(box_key, "")
            for item, k, label in zip(items, keys, item_labels or items):
                if k not in st.session_state:           # ticked already if it is in the box (e.g. after reopening the note)
                    st.session_state[k] = any(ln.strip() in (item.strip(), f"{bullet}{item}".strip()) for ln in current.split("\n"))
                st.checkbox(label, key=k, on_change=_sync_ticks, args=(box_key, items, keys, note_id, bullet, own_key))
            return box_key, keys

        imp = sugg.get("impression") or {}
        if imp:
            st.markdown("**Diagnosis: tick your working diagnosis** (more than one if you like). It goes into 'Clinical impression'.")
            if imp.get("from_clinician") and imp.get("comment"):
                st.info(f"**Worth considering:** {imp['comment']}")
            dx = [imp["most_likely"]] + [d for d in imp.get("differentials") or [] if d != imp["most_likely"]]
            dx_labels = [f"{imp['most_likely']} · " + ("your impression" if imp.get("from_clinician") else "most likely")] + dx[1:]
            own_key = f"{prefix}::own_dx::{v}"
            box_key, keys = ticks("impression", dx, dx_labels, bullet="", own_key=own_key)
            st.text_input("Or write your own working diagnosis", key=own_key, placeholder="e.g. L5/S1 nerve root irritation, right",
                          on_change=_sync_ticks, args=(box_key, dx, keys, note_id, "", own_key))
            if imp.get("reasoning"):
                st.caption(imp["reasoning"])
        if sugg.get("cautions"):
            st.warning("**Check first**\n\n" + "\n".join(f"- {c}" for c in sugg["cautions"]))
        sections = [("treatment", "Treatment: tick what you did"), ("home_advice", "Home advice: tick what you gave"),
                    ("short_term", "Short term (next 1–2 weeks)"), ("medium_term", "Medium term (next 4–6 weeks)"),
                    ("long_term", "Long term and maintenance (3 months and beyond)")]
        for kind, title in sections:
            if sugg.get(kind):
                st.markdown(f"**{title}** · goes into '{labels[targets[kind]]}'")
                ticks(kind, sugg[kind])
        if sugg.get("exercises"):
            st.markdown(f"**Exercises: tick what you gave** · goes into '{labels[targets['exercises']]}'")
            ticks("exercises", [exercise_item(e) for e in sugg["exercises"]])
            st.caption("To give these in VALD: open Program Builder in VALD Hub, search each name, set the dose, assign it to the patient, "
                       "then paste the programme link into their portal record. Copy the list here:")
            st.code(exercise_lines(sugg["exercises"]), language=None)
        if sugg.get("referral"):
            st.info(f"**Referral:** {sugg['referral']}")
        if sugg.get("to_improve"):
            st.caption("**To sharpen these suggestions, add:** " + "; ".join(sugg["to_improve"]))
        st.caption(f"Suggestions from {ctx.get('ai_label') or 'the AI service'}. Check them against your own assessment: you're responsible "
                   "for what goes in the note. Nothing is added unless you tick it, and the note will say AI suggestions were used.")


def _discard(db, reports, key, note_id, notes, fail, audit, is_new):
    st = _st()
    ask = f"cn_del_ask::{note_id}"
    if st.button("🗑️ Delete this draft", key=f"cn_del::{note_id}"):
        st.session_state[ask] = True
    if not st.session_state.get(ask):
        return
    st.warning("Delete this draft for good?")
    c1, c2 = st.columns(2)
    if c1.button("Yes, delete it", key=f"cn_del_yes::{note_id}"):
        try:
            ref = db.collection(reports).document(key).collection(NOTES).document(note_id)
            snap = ref.get()
            if snap.exists and (snap.to_dict() or {}).get("status") != "signed":
                ref.delete()
                _touch_profile(db, reports, key, [x for x in notes if x.get("id") != note_id])
                audit("clinical_note_draft_deleted", key, note=note_id)
        except Exception:
            fail("The draft couldn't be deleted. Please try again.", "Clinical note draft delete failed")
            return
        st.session_state.pop(ask, None)
        _forget(note_id)
        if is_new:
            st.session_state.pop(f"cn_new_id::{key}", None)
        st.rerun()
    if c2.button("Keep it", key=f"cn_del_no::{note_id}"):
        st.session_state.pop(ask, None)
        st.rerun()


def _render_draft(db, reports, key, n, notes, who, fail, audit, ctx=None):
    template = n.get("template") if n.get("template") in TEMPLATES else "general"
    _editor(db, reports, key, n["id"], n, template, notes, who, fail, audit, datetime.date.today(), is_new=False, ctx=ctx)


def _render_new_note(db, reports, key, notes, who, fail, audit, today, ctx=None):
    st = _st()
    note_id = st.session_state.setdefault(f"cn_new_id::{key}", new_note_id())   # one id per new note, so it is saved to one place
    existing = next((n for n in notes if n.get("id") == note_id), {})
    started = bool(existing or st.session_state.get(f"cn_saved::{note_id}"))
    template = st.radio("Type of note", list(TEMPLATES), format_func=lambda k: TEMPLATES[k]["name"], horizontal=True,
                        index=list(TEMPLATES).index(existing["template"]) if existing.get("template") in TEMPLATES else (0 if not notes else 1),
                        key=f"cn_type::{note_id}", disabled=started,
                        help="Fixed once the note has been saved. Start another note for a different type.")
    signed = [n for n in sort_notes(notes) if n.get("status") == "signed"]
    if signed:
        last = signed[0]
        t = TEMPLATES.get(last.get("template"), TEMPLATES["general"])
        with st.expander(f"Last visit: {friendly_date(last.get('consultation_date'))} · {t['name']}", expanded=not started):
            _show_fields(last, t)
            for a in last.get("addenda") or []:
                st.caption(f"Addendum {a.get('at', '')[:10]}: {a.get('text', '')}")
    _editor(db, reports, key, note_id, existing, template, notes, who, fail, audit, today, is_new=True, ctx=ctx)
    if started and st.button("➕ Start another note", key=f"cn_another::{note_id}",
                             help="This one stays as a draft under Notes, so you can finish and sign it later."):
        st.session_state.pop(f"cn_new_id::{key}", None)
        _forget(note_id)
        st.rerun()


def _render_details(db, reports, key, profile, details, who, fail, audit, today):
    st = _st()
    st.caption("Email and mobile are the same ones the portal, reminders and invitations use: change them here or there. "
               "Messages still only go to patients who agreed to them (set on their App & exercises tab).")
    with st.form(f"cn_details::{key}"):
        c1, c2 = st.columns(2)
        email_in = c1.text_input("Email", value=profile.get("email") or "", max_chars=254)
        mobile_in = c2.text_input("Mobile", value=profile.get("mobile") or "", max_chars=20, placeholder="07…")
        dob_in = st.date_input("Date of birth", value=as_date(details.get("dob")), min_value=datetime.date(1900, 1, 1), max_value=today,
                               format="DD/MM/YYYY", help="Needed for children's records, which are kept until their 25th birthday.")
        raw = {"dob": dob_in}
        for k, label in DETAIL_FIELDS:
            if k == "dob":
                continue
            if k == "sex":
                raw[k] = st.selectbox(label, SEX_CHOICES, index=SEX_CHOICES.index(details.get("sex")) if details.get("sex") in SEX_CHOICES else 0,
                                      format_func=lambda x: x or "Not recorded")
                continue
            raw[k] = st.text_area(label, value=details.get(k) or "", max_chars=DETAIL_MAX,
                                  height=68 if k in ("address", "alerts", "activity", "conditions", "medication") else 40)
        saved = st.form_submit_button("💾 Save details", type="primary", use_container_width=True)
    if not saved:
        return
    email, mobile = clean_email(email_in), clean_uk_mobile(mobile_in)
    if email is None:
        st.warning("That email address doesn't look right.")
        return
    if mobile is None:
        st.warning("That mobile number isn't a UK mobile number (07…).")
        return
    if email != (profile.get("email") or "") and not email and profile.get("email"):
        st.warning("Removing the email stops this patient signing in to their portal. Change it on their App & exercises tab if you mean to.")
        return
    from google.cloud import firestore
    try:
        clean = clean_details(raw)
        ref = db.collection(reports).document(key)
        ref.collection(CLINICAL).document(DETAILS_DOC).set({**clean, "updated_at": firestore.SERVER_TIMESTAMP, "updated_by": who})
        ref.set({"email": email, "mobile": mobile, "updated_at": firestore.SERVER_TIMESTAMP}, merge=True)
        audit("clinical_details_saved", key)
    except Exception:
        fail("The details couldn't be saved. Please try again.", "Clinical details save failed")
        return
    st.rerun()
