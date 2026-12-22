"""Subjects come from a list, so a library groups instead of scattering into one subject per file."""
from reelsift import subjects
from reelsift.describe import clean


def test_listed_answer_is_kept():
    assert subjects.snap("Lawn Care") == "lawn-care"
    assert subjects.snap("birthday") == "birthday"


def test_inflections_and_shared_words_land_on_the_list():
    assert subjects.snap("lawn mowing") == "lawn-care"          # a distinctive word in common
    assert subjects.snap("snow shoveling") == "snow-clearing"
    assert subjects.snap("birthdays") == "birthday"              # an inflection
    assert subjects.snap("camping-trip") == "camping"


def test_shot_descriptions_do_not_carry_a_match():
    # "people" is in the list's vocabulary of shot words: it must not drag this onto any subject
    assert subjects.snap("people-interaction") == "other"
    assert subjects.snap("talking-head-young") == "other"
    assert subjects.snap("") == "other"


def test_prefix_needs_four_letters_and_a_real_inflection():
    assert not subjects.same_word("car", "cargo")
    assert not subjects.same_word("plan", "plant")
    assert subjects.same_word("mop", "mopping") is False   # too short to trust
    assert subjects.same_word("curler", "curlers")


def test_one_generic_word_is_not_a_magnet():
    assert subjects.similarity("vlog", "kitchen-vlog") == 0.0
    assert subjects.similarity("car-parked", "car-driving-down") > 0.3


def test_own_list_always_has_other_and_drops_blanks():
    assert subjects.allowed(["Hockey", " ", "hockey", "Lawn Care"]) == ["hockey", "lawn-care", "other"]
    assert subjects.snap("ice hockey game", ["hockey", "school"]) == "hockey"
    assert subjects.snap("dentist", ["hockey", "school"]) == "other"
    assert subjects.allowed([]) == list(subjects.STANDING)


def test_standing_list_has_no_two_subjects_competing():
    names = [s for s in subjects.STANDING if s != "other"]
    for i, a in enumerate(names):
        assert not subjects.classify(a)["shot_like"], a
        for b in names[i + 1:]:
            assert subjects.similarity(a, b) <= 0.5, (a, b)


def test_classify_says_which_words():
    c = subjects.classify("person-sitting-couch")
    assert c["shot_like"] and "sitting" in c["why"]
    assert subjects.classify("vlog")["weak"]
    assert not subjects.classify("lawn-care")["shot_like"]


def test_a_shoot_shares_its_most_common_subject():
    jobs = [dict(path="D:/cam/2024-07-14/a.mp4", day="2024-07-14", info={"subject": "camping"}),
            dict(path="D:/cam/2024-07-14/b.mp4", day="2024-07-14", info={"subject": "nature"}),
            dict(path="D:/cam/2024-07-14/c.mp4", day="2024-07-14", info={"subject": "camping"}),
            dict(path="D:/cam/2024-07-14/d.mp4", day="2024-07-14", info={"subject": "other"}),
            dict(path="D:/cam/2024-07-15/e.mp4", day="2024-07-15", info={"subject": "other"}),
            dict(path="D:/phone/f.jpg", day="2024-07-14", info={})]
    pick = subjects.per_shoot(jobs)
    assert pick[subjects.shoot_of(jobs[1])] == "camping"
    assert pick[subjects.shoot_of(jobs[4])] == "other"          # nothing better was found that day
    assert subjects.shoot_of(jobs[5]) not in pick               # not described: no vote, no subject


def test_model_answer_is_cleaned_and_snapped():
    out = clean({"subject": "Lawn Mowing", "what": "mowing the front yard", "objects": [], "mood": ""},
                subjects.allowed())
    assert out["subject"] == "lawn-care" and out["subject_said"] == "lawn-mowing"
    assert "objects" not in out and "mood" not in out
    assert "subject_said" not in clean({"subject": "family"}, subjects.allowed())
