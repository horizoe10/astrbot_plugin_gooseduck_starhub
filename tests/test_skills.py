import unittest
from collections import Counter

from ggd import gamedata as gd
from ggd.match import WIN_REASONS, _meeting
from ggd.skills import BADGES, skill_badge


class ReplayBadgesTest(unittest.TestCase):
    def test_event_coverage(self):
        other = {gd.EVENT_WON, gd.EVENT_LOST, gd.EVENT_KILLED, gd.EVENT_VOTED_OUT}
        events = set(map(int, gd._DATA["events"]))
        self.assertEqual(set(BADGES), events - gd.ENVIRONMENT_DEATHS - set(WIN_REASONS) - other)
        colors = {}
        for label, color in BADGES.values():
            self.assertTrue(label and "{" not in label)
            self.assertRegex(color, r"^#[0-9a-f]{6}$")
            self.assertEqual(colors.setdefault(label, color), color)
        self.assertEqual(len(colors), len(set(colors.values())))

    def test_identical_official_descriptions(self):
        self.assertEqual(skill_badge(1003)[0], "调查")
        self.assertEqual(skill_badge(1053)[0], "验尸")
        self.assertNotEqual(skill_badge(1019), skill_badge(1026))
        self.assertEqual(skill_badge(9999)[0], "事件9999")

    def test_shared_neutral_skills(self):
        self.assertEqual(skill_badge(6, {"role_id": 16, "faction": gd.NEUTRAL})[1], "#69ccff")
        self.assertEqual(skill_badge(6, {"role_id": 9, "faction": gd.DUCK}), BADGES[6])
        self.assertEqual(skill_badge(2, {"role_id": 24, "faction": gd.NEUTRAL})[1], "#77fafa")


class VoteTest(unittest.TestCase):
    def setUp(self):
        self.bank = Counter()

    def meeting(self, target, kind="Report", starter="c"):
        def ref(uid):
            return dict(uid=uid, role_id=101 if uid == "c" else 30, nickname=uid, role=uid)
        info = dict(type=kind, starter=starter, votes={"c": target}, result=target)
        return _meeting(info, ref, self.bank)

    def test_only_coroner_reports(self):
        self.assertEqual(self.meeting("a", "Emergency")["ejected_votes"], 1)
        self.assertEqual(self.meeting("a", starter="m")["ejected_votes"], 1)
        self.assertEqual(self.meeting("a")["ejected_votes"], 2)

    def test_saved_votes_spent_once(self):
        first = self.meeting("skip")
        self.assertEqual(first["votes"][0]["count"], 1)
        self.assertEqual(first["saved_votes"], 1)
        spent = self.meeting("a")
        self.assertEqual(spent["votes"][0]["voters"][0]["bonus"], 2)
        self.assertEqual(spent["ejected_votes"], 3)
        self.assertEqual(self.meeting("a", "Emergency")["ejected_votes"], 1)
