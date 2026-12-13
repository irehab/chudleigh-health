"""Tests for clinical_notes.py's plain logic (synthetic data only). Run: python tests/test_clinical_notes.py"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clinical_notes as cn  # noqa: E402

D = datetime.date
TODAY = D(2026, 12, 9)


def signed_note(**over):
    n = {"template": "follow_up", "consultation_date": "2026-12-08", "fields": {"s": "Better", "p": "STM lumbar"},
         "consent": True, "author": "John Evans", "status": "signed", "addenda": []}
    n.update(over)
    n["content_hash"] = cn.fingerprint(n)
    return n


def test_access():
    assert cn.can_see_notes("", set())                       # one user, shared password: allowed
    assert cn.can_see_notes("john@x.com", {"john@x.com"})
    assert cn.can_see_notes(" John@X.com ", {"john@x.com"})
    assert not cn.can_see_notes("steph@x.com", {"john@x.com"})
    assert not cn.can_see_notes("", {"john@x.com"})          # a list needs Google sign-in


def test_clean_fields_keeps_only_template_boxes():
    out = cn.clean_fields("follow_up", {"s": "  Better \r\n", "o": "", "hack": "x", "p": "a" * 9000})
    assert out == {"s": "Better", "p": "a" * cn.FIELD_MAX}


def test_note_problems():
    assert cn.note_problems("follow_up", D(2026, 12, 9), {"s": "x"}, TODAY) == []
    assert cn.note_problems("follow_up", D(2026, 12, 10), {"s": "x"}, TODAY) == ["The consultation date can't be in the future."]
    assert cn.note_problems("follow_up", None, {}, TODAY) == ["Add the date of the consultation.", "The note is empty."]
    assert cn.note_problems("nope", TODAY, {"s": "x"}, TODAY) == ["Choose a type of note."]


def test_fingerprint_detects_changes():
    n = signed_note()
    assert cn.is_intact(n)
    n["fields"]["p"] = "changed"
    assert not cn.is_intact(n)
    assert cn.is_intact({"status": "draft", "fields": {}})   # drafts have no fingerprint


def test_addenda_are_checked():
    n = signed_note()
    at = "2026-12-09T10:00:00+00:00"
    n["addenda"] = [{"text": "Phoned: better", "by": "John Evans", "at": at, "hash": cn.addendum_fingerprint("Phoned: better", "John Evans", at)}]
    assert cn.is_intact(n)
    n["addenda"][0]["text"] = "edited"
    assert not cn.is_intact(n)


def test_sorting_and_latest():
    notes = [{"consultation_date": "2026-11-01", "created_iso": "a"}, {"consultation_date": "2026-12-01", "created_iso": "b"},
             {"consultation_date": "2026-12-01", "created_iso": "c"}]
    assert [n["created_iso"] for n in cn.sort_notes(notes)] == ["c", "b", "a"]
    assert cn.latest_consultation(notes) == "2026-12-01"
    assert cn.latest_consultation([]) == ""


def test_children_kept_until_25():
    assert cn.protected_as_child("2010-05-01", TODAY)        # 16
    assert cn.protected_as_child("2002-01-01", TODAY)        # 24
    assert not cn.protected_as_child("2001-12-09", TODAY)    # 25 today
    assert not cn.protected_as_child("", TODAY)
    assert cn.add_years(D(2004, 2, 29), 25) == D(2029, 2, 28)


def test_details_cleaned():
    out = cn.clean_details({"dob": D(1980, 3, 2), "address": " 1 Fore St\r\nChudleigh ", "gp": "x" * 900, "junk": "y", "sex": "Female"})
    assert out["sex"] == "Female" and cn.clean_details({"sex": "nonsense"})["sex"] == ""
    assert out["dob"] == "1980-03-02" and out["address"] == "1 Fore St\nChudleigh" and len(out["gp"]) == cn.DETAIL_MAX
    assert "junk" not in out


def test_export_escapes_and_includes_everything():
    n = signed_note(fields={"s": "<script>alert(1)</script>", "p": "Mobs"})
    n["signed_by"], n["signed_iso"] = "John Evans", "2026-12-08T11:00:00+00:00"
    draft = {"template": "general", "consultation_date": "2026-12-09", "fields": {"text": "Phoned"}, "author": "John Evans", "status": "draft"}
    html = cn.build_record_html("Test Patient", {"email": "t@example.com"}, {"dob": "1980-03-02", "alerts": "Warfarin"},
                                [n, draft], "John Evans", datetime.datetime(2026, 12, 9, 12, 0))
    assert "<script>alert" not in html and "&lt;script&gt;" in html
    assert "Test Patient" in html and "t@example.com" in html and "Warfarin" in html
    assert "Signed by John Evans" in html and "DRAFT: not signed" in html
    assert html.index("Phoned") < html.index("Mobs")         # newest first


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def test_drawing_checked():
    assert cn.drawing_from_value({"png": "data:image/png;base64," + PNG}) == PNG
    for bad in (None, {}, {"png": "data:image/jpeg;base64," + PNG}, {"png": "data:image/png;base64,!!!"},
                {"png": "data:image/png;base64,aGVsbG8="}):
        try:
            cn.drawing_from_value(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_drawing_locked_by_signature_and_old_notes_still_match():
    old = signed_note()                                     # signed before drawings existed: no drawing field
    assert cn.is_intact(old)
    n = signed_note(drawing=PNG)
    assert cn.is_intact(n)
    n["drawing"] = PNG[:-4] + "AAAA"
    assert not cn.is_intact(n)


def test_export_shows_drawing():
    n = signed_note(drawing=PNG)
    html = cn.build_record_html("T", {}, {}, [n], "J", datetime.datetime(2026, 12, 9))
    assert "data:image/png;base64," + PNG in html


def test_uk_time_follows_british_summer_time():
    ts = lambda *a: datetime.datetime(*a, tzinfo=datetime.timezone.utc).timestamp()
    assert cn.uk_time(ts(2026, 12, 9, 16, 14)) == "16:14"        # winter: UK time is UTC
    assert cn.uk_time(ts(2026, 7, 1, 9, 30)) == "10:30"          # summer: an hour ahead
    assert cn.uk_time(ts(2026, 3, 29, 0, 59)) == "00:59"         # clocks go forward at 01:00 UTC on the last Sunday of March
    assert cn.uk_time(ts(2026, 3, 29, 1, 0)) == "02:00"
    assert cn.uk_time(ts(2026, 10, 25, 0, 59)) == "01:59"        # and back at 01:00 UTC on the last Sunday of October
    assert cn.uk_time(ts(2026, 10, 25, 1, 0)) == "01:00"


def test_note_state_spots_changes():
    a = cn.note_state("follow_up", D(2026, 12, 9), {"s": "x"}, True, "")
    assert a == cn.note_state("follow_up", "2026-12-09", {"s": "x"}, 1, None)
    assert a != cn.note_state("follow_up", D(2026, 12, 9), {"s": "x", "o": "y"}, True, "")
    assert a != cn.note_state("follow_up", D(2026, 12, 8), {"s": "x"}, True, "")


def test_ai_needs_clinical_detail_and_sends_no_identifiers():
    assert cn.can_suggest("follow_up", {"s": "better"})
    assert cn.can_suggest("initial", {"impression": "Facet irritation"})
    assert not cn.can_suggest("follow_up", {"short": "only a patient plan"})
    assert not cn.can_suggest("follow_up", {})
    assert not cn.can_suggest("general", {"text": "x"})
    history = cn.previous_visits([
        {"id": "a", "status": "signed", "consultation_date": "2026-11-01", "fields": {"impression": "Mechanical LBP", "plan": "Weekly x2"}},
        {"id": "b", "status": "draft", "consultation_date": "2026-11-20", "fields": {"impression": "draft only"}},
        {"id": "c", "status": "signed", "consultation_date": "2026-12-01", "fields": {"a": "50% better"}},
    ], exclude_id="c")
    assert history == ["2026-11-01: Impression: Mechanical LBP | Clinical plan: Weekly x2"]
    prompt = cn.ai_suggestion_prompt("follow_up", {"impression": "Mechanical LBP", "s": "Sitting worse"}, "On warfarin", 47, "Female",
                                     "Office worker", "Runs 10 km weekly", history)
    for bit in ("Mechanical LBP", "Age: 47 years", "Sex: Female", "Office worker", "Runs 10 km", "On warfarin", "2026-11-01",
                '"short_term"', '"long_term"', "maintenance", "number and frequency", '"to_improve"', '"from_clinician": true'):
        assert bit in prompt, bit
    assert "has not recorded a clinical impression" not in prompt
    none = cn.ai_suggestion_prompt("initial", {"pc": "Neck pain"}, sex="Prefer not to say")
    assert "has not recorded a clinical impression" in none and "Sex:" not in none and '"from_clinician": false' in none
    assert cn.age_years("1979-12-10", TODAY) == 46 and cn.age_years("1979-12-09", TODAY) == 47 and cn.age_years("", TODAY) is None


def test_ai_reply_checked():
    reply = """```json
{"treatment": ["STM lumbar paraspinals", 5, ""], "short_term": ["Stay active; 2 treatments, weekly"],
 "long_term": ["Maintenance treatment every 6 to 8 weeks"], "management": ["old key, ignored"], "exercises": [{"name": "Cat-camel", "dose": "2 x 10", "cue": "Slow"},
 {"name": ""}, "junk"], "cautions": ["Check anticoagulation before HVT"], "referral": "If saddle anaesthesia", "extra": "ignored"}
```"""
    out = cn.parse_suggestions(reply)
    assert out["treatment"] == ["STM lumbar paraspinals"] and out["exercises"] == [{"name": "Cat-camel", "dose": "2 x 10", "cue": "Slow"}]
    assert "extra" not in out and "management" not in out and out["referral"] == "If saddle anaesthesia"
    assert out["impression"] == {} and out["to_improve"] == []
    out2 = cn.parse_suggestions('{"impression": {"from_clinician": false, "most_likely": "Cervical facet irritation", "differentials": ["Cervical radiculopathy", 3],'
                                ' "reasoning": "Local pain, extension-rotation provocative"}, "treatment": ["STM"], "to_improve": ["Neuro screen"]}')
    assert out2["impression"]["most_likely"] == "Cervical facet irritation" and out2["impression"]["from_clinician"] is False
    assert out2["impression"]["differentials"] == ["Cervical radiculopathy"] and out2["to_improve"] == ["Neuro screen"]
    assert out["short_term"] == ["Stay active; 2 treatments, weekly"] and out["medium_term"] == []
    assert out["long_term"] == ["Maintenance treatment every 6 to 8 weeks"]
    assert cn.exercise_lines(out["exercises"]) == "- Cat-camel: 2 x 10 (Slow)"
    for bad in ("not json", "[]", '{"treatment": []}'):
        try:
            cn.parse_suggestions(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_export_says_when_ai_was_used():
    html = cn.build_record_html("T", {}, {}, [signed_note(ai_assisted=True)], "J", datetime.datetime(2026, 12, 9))
    assert "AI suggestions were used" in html
    assert "AI suggestions" not in cn.build_record_html("T", {}, {}, [signed_note()], "J", datetime.datetime(2026, 12, 9))


def test_care_plan_has_patient_boxes_only():
    n = signed_note(fields={"s": "private history", "a": "Mechanical LBP", "advice": "Walk daily", "short": "Ease back into sitting",
                            "long": "Return to running"}, author="John Evans, Osteopath (GOsC 6171)")
    plan = cn.care_plan_from_note(n)
    assert plan == {"advice": "Walk daily", "short": "Ease back into sitting", "long": "Return to running",
                    "consultation_date": "2026-12-08", "clinician": "John Evans, Osteopath (GOsC 6171)"}
    assert cn.care_plan_from_note(signed_note(fields={"s": "x", "a": "y"})) == {}
    for t in ("initial", "follow_up"):
        keys = [k for k, *_ in cn.TEMPLATES[t]["fields"]]
        assert all(k in keys for k, _ in cn.PATIENT_SECTIONS)
        assert set(cn.AI_TARGETS[t].values()) <= set(keys)


def test_plan_ready_message_has_no_health_details():
    import reminders
    msg = reminders.build_sms("careplan")
    assert len(msg) <= 160 and "http" not in msg


def test_ticked_suggestions_go_into_the_box_and_keep_own_writing():
    items = ["STM lumbar paraspinals", "Hip flexor stretch", "Thoracic mobilisation"]
    box = cn.merge_ticked("My own line", items, ["Hip flexor stretch"])
    assert box == "My own line\n- Hip flexor stretch"
    box = cn.merge_ticked(box, items, ["STM lumbar paraspinals", "Hip flexor stretch"])
    assert box == "My own line\n- STM lumbar paraspinals\n- Hip flexor stretch"
    assert cn.merge_ticked(box, items, []) == "My own line"
    dx = ["Lumbar facet irritation", "L5 spondylolysis"]
    imp = cn.merge_ticked("", dx, dx, bullet="", own="Nerve root irritation L5/S1")
    assert imp == "Lumbar facet irritation\nL5 spondylolysis\nNerve root irritation L5/S1"
    imp = cn.merge_ticked(imp, dx, ["L5 spondylolysis"], bullet="", own="NRI L5/S1 right", old_own="Nerve root irritation L5/S1")
    assert imp == "L5 spondylolysis\nNRI L5/S1 right"
    assert cn.exercise_item({"name": "Dead bug", "dose": "2 x 8", "cue": "Back down"}) == "Dead bug: 2 x 8 (Back down)"
    out = cn.parse_suggestions('{"treatment": ["STM"], "home_advice": ["Walk every 45 minutes"]}')
    assert out["home_advice"] == ["Walk every 45 minutes"]
    for t in ("initial", "follow_up"):
        keys = [k for k, *_ in cn.TEMPLATES[t]["fields"]]
        assert set(cn.AI_TARGETS[t].values()) <= set(keys)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"{len(tests)} tests passed")
