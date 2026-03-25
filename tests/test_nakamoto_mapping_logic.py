from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from analyze_nakamoto_cohort_influence import build_outcome_comparison, classify_proposals


class NakamotoMappingLogicTests(unittest.TestCase):
    def test_classification_includes_unmapped_authorship(self):
        proposals_df = pd.DataFrame(
            [
                {"proposal_number": 1, "title": "A", "status": "Final", "status_label_binary": "accepted", "type": "Core", "category": "Core"},
                {"proposal_number": 2, "title": "B", "status": "Final", "status_label_binary": "rejected", "type": "Core", "category": "Core"},
                {"proposal_number": 3, "title": "C", "status": "Final", "status_label_binary": "accepted", "type": "Core", "category": "Core"},
            ]
        )
        proposal_user_posts_df = pd.DataFrame(
            [
                {"proposal_number": 1, "user_pk": 10, "post_count": 5},
                {"proposal_number": 1, "user_pk": 11, "post_count": 5},
                {"proposal_number": 2, "user_pk": 10, "post_count": 8},
                {"proposal_number": 2, "user_pk": 12, "post_count": 2},
                {"proposal_number": 3, "user_pk": 13, "post_count": 4},
            ]
        )
        author_mapping_df = pd.DataFrame(
            [
                {
                    "proposal_number": 1,
                    "author_name_raw": "alice",
                    "author_name_norm": "alice",
                    "author_key": "author:alice",
                    "matched_user_pk": 10,
                    "matched_actor_label": "magicians:alice",
                    "matched_platform": "magicians",
                    "is_elite_match": 1,
                    "mapping_method": "identity_links",
                    "identity_id": 100,
                },
                {
                    "proposal_number": 2,
                    "author_name_raw": "bob",
                    "author_name_norm": "bob",
                    "author_key": "author:bob",
                    "matched_user_pk": 12,
                    "matched_actor_label": "magicians:bob",
                    "matched_platform": "magicians",
                    "is_elite_match": 0,
                    "mapping_method": "identity_links",
                    "identity_id": 101,
                },
            ]
        )
        classified_df = classify_proposals(
            proposals_df=proposals_df,
            proposal_user_posts_df=proposal_user_posts_df,
            author_mapping_df=author_mapping_df,
            cohort_user_ids={10},
            sponsor_threshold=0.5,
            min_elite_posts=3,
        )
        classes = dict(zip(classified_df["proposal_number"], classified_df["proposal_class"]))
        self.assertEqual(classes[1], "elite_authored")
        self.assertEqual(classes[2], "long_tail_authored_elite_sponsored")
        self.assertEqual(classes[3], "unmapped_authorship")

    def test_outcome_excludes_unmapped_when_requested(self):
        classified_df = pd.DataFrame(
            [
                {"proposal_number": 1, "proposal_class": "elite_authored", "status_label_binary": "accepted"},
                {"proposal_number": 2, "proposal_class": "long_tail_authored", "status_label_binary": "rejected"},
                {"proposal_number": 3, "proposal_class": "unmapped_authorship", "status_label_binary": "accepted"},
            ]
        )
        summary_df = build_outcome_comparison(classified_df, exclude_unmapped_from_outcome=True)
        unmapped_row = summary_df[summary_df["proposal_class"] == "unmapped_authorship"].iloc[0]
        self.assertEqual(int(unmapped_row["total_proposals"]), 1)
        self.assertEqual(int(unmapped_row["labeled_outcomes"]), 0)


if __name__ == "__main__":
    unittest.main()
