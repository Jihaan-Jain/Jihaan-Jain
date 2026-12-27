import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import update_leetcode as lc  # noqa: E402


def payload(all_=10, easy=5, medium=3, hard=2, badges=None, contest=None):
    return {
        "data": {
            "matchedUser": {
                "submitStats": {
                    "acSubmissionNum": [
                        {"difficulty": "All", "count": all_},
                        {"difficulty": "Easy", "count": easy},
                        {"difficulty": "Medium", "count": medium},
                        {"difficulty": "Hard", "count": hard},
                    ]
                },
                "badges": [{"displayName": n} for n in (badges or [])],
                "userCalendar": {"streak": 7, "totalActiveDays": 40},
            },
            "userContestRanking": contest,
        }
    }


README = (
    "<p>\n<!-- LEETCODE-BADGES:START -->\n  old badge\n  <!-- LEETCODE-BADGES:END -->\n"
    "  <img alt='GPA'>\n</p>\n"
    "Solved <!--lc:solved-->1<!--/lc--> problems, "
    "hard <!--lc:hard-->0<!--/lc-->, rating <!--lc:rating-->0<!--/lc-->\n"
)


class ParseStatsTest(unittest.TestCase):
    def test_parses_counts_contest_and_badges(self):
        stats = lc.parse_stats(
            "u",
            payload(
                badges=["100 Days Badge", "500 Days Badge", "Annual Badge 2026"],
                contest={
                    "rating": 1595.526,
                    "topPercentage": 25.32,
                    "attendedContestsCount": 10,
                },
            ),
        )
        self.assertEqual((stats.solved, stats.hard, stats.streak), (10, 2, 7))
        self.assertEqual(stats.contest_rating, 1596)
        self.assertEqual(stats.contest_top_percent, 25.3)
        self.assertEqual(stats.badge_count, 3)

    def test_rejects_unknown_user(self):
        with self.assertRaisesRegex(lc.StatsError, "not found"):
            lc.parse_stats("ghost", {"data": {"matchedUser": None}})

    def test_rejects_graphql_errors(self):
        with self.assertRaisesRegex(lc.StatsError, "returned errors"):
            lc.parse_stats("u", {"errors": [{"message": "rate limited"}]})

    def test_rejects_counts_that_do_not_add_up(self):
        with self.assertRaisesRegex(lc.StatsError, "Implausible"):
            lc.parse_stats("u", payload(all_=10, easy=1, medium=1, hard=1))

    def test_rejects_zero_solved(self):
        with self.assertRaisesRegex(lc.StatsError, "Implausible"):
            lc.parse_stats("u", payload(all_=0, easy=0, medium=0, hard=0))

    def test_no_contest_history_is_allowed(self):
        stats = lc.parse_stats("u", payload(contest=None))
        self.assertIsNone(stats.contest_rating)


class HighlightBadgesTest(unittest.TestCase):
    def test_picks_two_longest_streak_badges_and_newest_annual(self):
        names = [
            "50 Days Badge 2025",
            "100 Days Badge",
            "500 Days Badge",
            "365 Days Badge",
            "Annual Badge 2025",
            "Annual Badge 2026",
            "Nov LeetCoding Challenge",
        ]
        self.assertEqual(
            lc.pick_highlight_badges(names), ("500 Days", "365 Days", "Annual 2026")
        )

    def test_no_badges(self):
        self.assertEqual(lc.pick_highlight_badges([]), ())


class ShieldTest(unittest.TestCase):
    def test_escapes_dashes_underscores_and_spaces(self):
        url = lc.shield("Contest", "1596 · top 25.3%", "6C47FF")
        self.assertIn("1596%20%C2%B7%20top%2025.3%25", url)
        self.assertIn("a--b__c", lc.shield("a-b_c", "x", "fff"))


class UpdateReadmeTest(unittest.TestCase):
    def setUp(self):
        self.stats = lc.parse_stats(
            "u", payload(all_=1200, easy=600, medium=450, hard=150)
        )

    def test_replaces_badge_block_and_inline_values(self):
        out = lc.update_readme(README, self.stats)
        self.assertNotIn("old badge", out)
        self.assertIn("1%2C200%20solved", out)
        self.assertIn("<!--lc:solved-->1,200<!--/lc-->", out)
        self.assertIn("<!--lc:hard-->150<!--/lc-->", out)
        self.assertIn("<!--lc:rating-->–<!--/lc-->", out)
        self.assertIn("<img alt='GPA'>", out)

    def test_is_idempotent(self):
        once = lc.update_readme(README, self.stats)
        self.assertEqual(lc.update_readme(once, self.stats), once)

    def test_missing_markers_fail_loudly(self):
        with self.assertRaisesRegex(lc.StatsError, "missing"):
            lc.update_readme("no markers here", self.stats)

    def test_unknown_inline_key_fails_loudly(self):
        text = README + "<!--lc:typo-->x<!--/lc-->"
        with self.assertRaisesRegex(lc.StatsError, "Unknown"):
            lc.update_readme(text, self.stats)


class UpdateHeroTest(unittest.TestCase):
    def test_replaces_solved_count(self):
        stats = lc.parse_stats("u", payload())
        svg = "<text>JIhaan_Jain_3277 · 888 solved</text>"
        self.assertEqual(
            lc.update_hero(svg, stats), "<text>JIhaan_Jain_3277 · 10 solved</text>"
        )

    def test_requires_exactly_one_match(self):
        stats = lc.parse_stats("u", payload())
        with self.assertRaisesRegex(lc.StatsError, "found 0"):
            lc.update_hero("<text>nothing</text>", stats)


if __name__ == "__main__":
    unittest.main()
