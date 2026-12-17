import unittest

from ggd import gamedata as gd
from ggd.match import WIN_REASONS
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
