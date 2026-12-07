"""Deleting: bulk delete, admin powers over other people's classrooms, and the report card. Run: python tests/test_deletes.py"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import auth  # noqa: E402
import classes_db  # noqa: E402
import files_db  # noqa: E402
import prefs_db  # noqa: E402

_dir = tempfile.mkdtemp()
for _m in (auth, classes_db, files_db, prefs_db):
    _m.DB_PATH = os.path.join(_dir, "test.db")
auth.ADMIN_FILE = os.path.join(_dir, "admin_device")

from streamlit.testing.v1 import AppTest  # noqa: E402

import cleanup  # noqa: E402
import rooms_db  # noqa: E402


def _setup():
    for name, role in (("owner", "student"), ("tina", "teacher"), ("sam", "student")):
        if not any(u == name for u, _e in auth.list_members()):
            auth.create_member(f"{name}@gmail.com", name, "pw", role)
            classes_db.mark_onboarded(name)
    classes_db.add_classes("sam", ["Math"], "current")
    classes_db.set_final("sam", "Math", percent=80)
    classes_db.add_grade("sam", "Math", 8, 10)
    files_db.add_file("sam", "a.txt", b"hello")
    if not rooms_db.rooms_of_teacher("tina"):
        rooms_db.create_room("tina", "Biology")
    room = rooms_db.rooms_of_teacher("tina")[0]
    rooms_db.join("sam", room["code"])
    classes_db.add_classes("sam", ["Biology"], "current")
    classes_db.set_final("sam", "Biology", percent=70)
    return room["id"]


def _denied(fn, *args):
    try:
        fn(*args)
    except PermissionError:
        return True
    return False


def test_bulk_delete_only_removes_what_was_picked():
    _setup()
    assert cleanup.choices("sam") == ["grades", "classes", "files", "joined"]
    cleanup.delete("sam", ["grades"])
    assert not classes_db.get_finals("sam") and not classes_db.list_grades("sam")
    assert classes_db.list_classes("sam")["current"] and files_db.list_files("sam")
    cleanup.delete("sam", ["classes", "files", "joined"])
    assert not classes_db.list_classes("sam")["current"] and not files_db.list_files("sam")
    assert not rooms_db.rooms_of_student("sam")
    cleanup.delete("tina", ["teaching"])
    assert not rooms_db.rooms_of_teacher("tina")


def test_only_the_admin_can_delete_in_other_peoples_classrooms():
    rid = _setup()
    rooms_db.add_announcement("tina", rid, "hello")
    note = rooms_db.announcements("tina", rid)[0]["id"]
    for who in ("sam", "owner"):  # owner is not admin yet
        assert _denied(rooms_db.delete_announcement, who, rid, note)
        assert _denied(rooms_db.delete_room, who, rid)
    assert _denied(auth.clear_events, "sam")
    with open(auth.ADMIN_FILE, "w") as f:
        f.write("owner")
    rooms_db.delete_announcement("owner", rid, note)
    rooms_db.remove_student("owner", rid, "sam")
    assert not rooms_db.announcements("owner", rid) and not rooms_db.roster("owner", rid)
    assert _denied(rooms_db.delete_room, "sam", rid)
    auth.clear_events("owner")
    assert not auth.recent_events()
    at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
    at.session_state["user"] = "owner"
    at.run()
    at.selectbox(key="adm_target").select("sam").run()
    at.selectbox(key="adm_inside_room").select(rid).run()
    assert not at.exception, at.exception
    assert any(m.key == "adm_wipe_sam" for m in at.multiselect)
    os.remove(auth.ADMIN_FILE)


def test_report_card_can_be_deleted():
    _setup()
    at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
    at.session_state["user"] = "sam"
    at.run()
    next(t for t in at.text_input if t.label == "Student name").input("Sam")
    next(b for b in at.button if b.label == "Generate report card").click().run()
    assert not at.error, [e.value for e in at.error]
    at.button(key="del_report").click().run()
    assert not at.exception, at.exception
    assert not any(b.key == "del_report" for b in at.button)
    import helper
    out = helper.handle("sam", "delete my report card", {}, {})
    assert out["set_state"] == {"last_report": None}
    assert classes_db.get_finals("sam")  # grades are untouched


def test_class_card_names_the_teacher_only_for_joined_classes():
    _setup()
    classes_db.add_classes("sam", ["Art"], "current")
    at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
    at.session_state["user"] = "sam"
    at.run()
    cards = [m.value for m in at.markdown if "class='chip'" in m.value]
    assert any("Biology" in c and "Teacher: tina" in c for c in cards), cards
    assert any("Art" in c and "Teacher:" not in c for c in cards), cards


def test_joining_puts_the_class_on_the_report_card_at_once():
    auth.create_member("new@gmail.com", "nina", "pw")
    classes_db.mark_onboarded("nina")
    rooms_db.create_room("tina", "Physics")
    room = next(r for r in rooms_db.rooms_of_teacher("tina") if r["name"] == "Physics")

    def app():
        at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
        at.session_state["user"] = "nina"
        return at.run()

    def card(at):
        return next(d.value for d in at.dataframe if "Teacher" in d.value.columns), {m.label: m.value for m in at.metric}

    at = app()
    next(t for t in at.text_input if t.label == "Join code").input(room["code"])
    next(b for b in at.button if b.label == "Join classroom").click().run()
    assert classes_db.list_classes("nina")["current"] == ["Physics"]
    next(t for t in at.text_input if t.label == "Student name").input("Nina")
    next(b for b in at.button if b.label == "Generate report card").click().run()
    assert not at.exception and not at.error, [e.value for e in at.error]
    df, metrics = card(at)
    assert list(df["Subject"]) == ["Physics"] and list(df["Teacher"]) == ["tina"]
    assert list(df["Status"]) == ["Not graded yet"] and metrics["Result"] == "—"

    # a card generated earlier picks up the teacher's grade, and a classroom joined later
    rooms_db.add_assignment("tina", room["id"], "Lab", 20)
    rooms_db.set_scores("tina", room["id"], [(rooms_db.gradebook("tina", room["id"])["assignments"][0]["id"], "nina", 18)])
    rooms_db.create_room("tina", "Drama")
    drama = next(r for r in rooms_db.rooms_of_teacher("tina") if r["name"] == "Drama")
    rooms_db.join("nina", drama["code"])
    classes_db.add_classes("nina", ["Drama"], "current")
    at.run()
    df, metrics = card(at)
    assert not at.exception
    assert list(df["Subject"]) == ["Physics", "Drama"] and list(df["Marks"]) == ["90", "—"]
    assert metrics["Total"] == "90 / 100" and metrics["Result"] == "PASS"


def test_a_joined_class_is_on_every_screen_and_stays_while_enrolled():
    import helper
    import overview
    auth.create_member("ed@gmail.com", "eddie", "pw")
    classes_db.mark_onboarded("eddie")
    rooms_db.create_room("tina", "Geology")
    rooms_db.join("eddie", next(r for r in rooms_db.rooms_of_teacher("tina") if r["name"] == "Geology")["code"])
    at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
    at.session_state["user"] = "eddie"
    at.run()  # nothing added by hand: the app lists the class itself
    assert not at.exception, at.exception
    assert classes_db.list_classes("eddie")["current"] == ["Geology"]
    tables = [d.value for d in at.dataframe]  # My grades editor and summary, report card table, GPA table
    for column in ("Class", "Subject", "Course"):
        assert any(column in t.columns and "Geology" in list(t[column]) for t in tables), column
    assert any("Geology" in m.value and "Teacher: tina" in m.value for m in at.markdown)
    assert next(b for b in at.button if b.key == "rm_current_Geology").disabled
    for command in ("remove class geology", "rename geology to rocks"):
        assert "teacher's classroom" in helper.handle("eddie", command, {}, {})["text"]
    classes_db.set_status("eddie", "Geology", "previous")
    overview.sync_classrooms("eddie")
    assert classes_db.list_classes("eddie") == {"current": [], "previous": ["Geology"]}


def test_a_teacher_sees_the_classes_they_teach():
    auth.create_member("tom@gmail.com", "tom", "pw", "teacher")
    rooms_db.create_room("tom", "Astronomy")

    def cards(who):
        at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
        at.session_state["user"] = who
        at.run()
        assert not at.exception, at.exception
        return [m.value for m in at.markdown if "class='chip'" in m.value]

    assert any("Astronomy" in c and "You teach this · 0 students" in c for c in cards("tom"))
    _setup()
    assert not any("You teach this" in c for c in cards("sam"))
    rooms_db.delete_room("tom", rooms_db.rooms_of_teacher("tom")[0]["id"])
    assert not any("Astronomy" in c for c in cards("tom"))


def test_a_saved_score_gives_the_class_grade():
    auth.create_member("gina@gmail.com", "gina", "pw", "teacher")
    auth.create_member("hal@gmail.com", "hal", "pw")
    classes_db.mark_onboarded("hal")
    rooms_db.create_room("gina", "Latin")
    room = rooms_db.rooms_of_teacher("gina")[0]
    rooms_db.join("hal", room["code"])
    rooms_db.add_assignment("gina", room["id"], "Test", 100)

    def teacher():
        at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
        at.session_state["user"] = "gina"
        at.run()
        assert not at.exception, at.exception
        return at

    assert not any(m.label == "Class grade" for m in teacher().metric)  # nothing graded yet
    rooms_db.set_scores("gina", room["id"], [(rooms_db.gradebook("gina", room["id"])["assignments"][0]["id"], "hal", 95)])
    at = teacher()
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Class grade"] == "A+" and metrics["Class average"] == "95.0%" and metrics["Students graded"] == "1 of 1"
    book = next(d.value for d in at.dataframe if "Total %" in d.value.columns)
    assert list(book["Total %"]) == ["95%"] and list(book["Grade"]) == ["A+"]
    import overview
    row = next(r for r in overview.class_table("hal") if r["name"] == "Latin")
    assert row["percent"] == 95 and row["source"] == "teacher"


def test_teacher_sees_students_grades_under_each_class():
    auth.create_member("ivy@gmail.com", "ivy", "pw", "teacher")
    auth.create_member("jon@gmail.com", "jon", "pw")
    rooms_db.create_room("ivy", "Civics")
    room = rooms_db.rooms_of_teacher("ivy")[0]
    rooms_db.join("jon", room["code"])
    rooms_db.add_assignment("ivy", room["id"], "Essay", 50)
    rooms_db.set_scores("ivy", room["id"], [(rooms_db.gradebook("ivy", room["id"])["assignments"][0]["id"], "jon", 45)])
    at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
    at.session_state["user"] = "ivy"
    at.run()
    assert not at.exception, at.exception
    assert any("Civics" in m.value for m in at.markdown)
    t = next(d.value for d in at.dataframe if "Class grade" in d.value.columns)
    assert list(t["Student"]) == ["jon"] and list(t["Percent"]) == ["90%"] and list(t["Class grade"]) == ["A+"]
    assert not any(b.label == "Save grades" for b in at.button)


def test_teacher_report_card_follows_the_gradebook():
    auth.create_member("kim@gmail.com", "kim", "pw", "teacher")
    auth.create_member("lee@gmail.com", "lee", "pw")
    for name in ("Music", "Sport"):
        rooms_db.create_room("kim", name)
    rooms = {r["name"]: r for r in rooms_db.rooms_of_teacher("kim")}
    for r in rooms.values():
        rooms_db.join("lee", r["code"])
    rooms_db.add_assignment("kim", rooms["Music"]["id"], "Recital", 100)
    aid = rooms_db.gradebook("kim", rooms["Music"]["id"])["assignments"][0]["id"]

    def card():
        at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
        at.session_state["user"] = "kim"
        at.session_state["display_mode"] = "Both"
        at.run()
        assert not at.exception, at.exception
        table = next(d.value for d in at.dataframe if list(d.value.columns) == ["Class", "Percent", "Grade", "Status"])
        return dict(zip(table["Class"], table["Percent"])), {m.label: m.value for m in at.metric}

    for score in (80, 30):  # the card changes when the gradebook does
        rooms_db.set_scores("kim", rooms["Music"]["id"], [(aid, "lee", score)])
        table, metrics = card()
        assert table == {"Music": f"{score}%", "Sport": "—"}
        assert metrics["Result"] == ("PASS" if score == 80 else "FAIL")


def test_students_get_classes_only_by_joining():
    import helper
    auth.create_member("max@gmail.com", "max", "pw")
    rooms_db.create_room("tina", "Poetry")
    room = next(r for r in rooms_db.rooms_of_teacher("tina") if r["name"] == "Poetry")

    def app():
        at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
        at.session_state["user"] = "max"
        at.run()
        assert not at.exception, at.exception
        return at

    at = app()  # a new student goes straight to the app, with no class questions and no way to add one
    assert not at.text_area and not any(t.label == "Class name(s)" for t in at.text_input)
    assert any(b.label == "Calculate GPA" for b in at.button)
    for command in ("add classes physics", "my physics grade is A", "I got 4/5 in physics"):
        helper.handle("max", command, {}, {})
    assert classes_db.list_classes("max") == {"current": [], "previous": []}
    rooms_db.join("max", room["code"])
    app()
    assert classes_db.list_classes("max")["current"] == ["Poetry"]
    rooms_db.leave("max", room["id"])
    app()
    assert classes_db.list_classes("max")["current"] == []


def test_settings_offers_delete_things():
    _setup()
    at = AppTest.from_file(os.path.join(ROOT, "streamlit_app.py"), default_timeout=60)
    at.session_state["user"] = "sam"
    at.session_state["open_settings"] = True
    at.run()
    assert not at.exception, at.exception
    assert any(m.key == "s_wipe" for m in at.multiselect)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
