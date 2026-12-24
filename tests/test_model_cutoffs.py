"""Unit tests for the pure-leaf models.dev-aligned model_cutoffs schema and temporal decoupling."""
from __future__ import annotations

import unittest

from openrsi_space.common import OpenRSIError
from openrsi_space.contracts.model_cutoffs import (
    DEFAULT_DEV_EVAL_CAP,
    MAX_DEV_EVAL_CAP,
    check_model_cutoff,
    validate_cutoff_registry,
    validate_dev_eval_cap,
    validate_model_cutoff_entry,
)


class ModelCutoffsContractTests(unittest.TestCase):
    def test_validate_dev_eval_cap(self) -> None:
        self.assertEqual(DEFAULT_DEV_EVAL_CAP, 200)
        self.assertEqual(MAX_DEV_EVAL_CAP, 1000)
        self.assertEqual(validate_dev_eval_cap(0), 0)
        self.assertEqual(validate_dev_eval_cap(40), 40)
        self.assertEqual(validate_dev_eval_cap(1000), 1000)
        for bad in (-1, True, False, 1.5, "40", 1001, None):
            with self.subTest(bad=bad), self.assertRaises(OpenRSIError):
                validate_dev_eval_cap(bad)

    def test_schema_normalization_and_validation(self) -> None:
        # Open-weight defaults: model_kind="open_weights", snapshot_pinned=True when weights_last_commit_utc present.
        ow = validate_model_cutoff_entry({
            "id": "openrouter/z-ai/glm-5.1",
            "provider": "openrouter",
            "name": "GLM 5.1",
            "family": "glm",
            "open_weights": True,
            "release_date": "2026-04-07",
            "last_updated": "2026-04-08",
            "weights_last_commit_utc": "2026-04-07T14:12:00Z",
            "source_url": "https://models.dev/api.json",
        })
        self.assertEqual(ow["id"], "openrouter/z-ai/glm-5.1")
        self.assertEqual(ow["name"], "GLM 5.1")
        self.assertEqual(ow["family"], "glm")
        self.assertEqual(ow["model_kind"], "open_weights")
        self.assertTrue(ow["snapshot_pinned"])
        self.assertIsNone(ow["knowledge"])
        self.assertIsNone(ow["post_training_window_days"])
        self.assertEqual(ow["last_updated"], "2026-04-08")
        # Idempotent re-validation.
        self.assertEqual(validate_model_cutoff_entry(ow), ow)

        # Closed-API defaults: model_kind="closed_api", snapshot_pinned=False unless explicitly pinned.
        closed = validate_model_cutoff_entry({
            "id": "anthropic/claude-opus-4-8",
            "provider": "anthropic",
            "name": "Claude Opus 4.8",
            "family": "claude-opus",
            "open_weights": False,
            "knowledge": "2025-11",
            "release_date": "2026-02-05",
            "last_updated": "2026-02-05",
            "source_url": "https://models.dev/api.json",
            "extra_models_dev_field": "ignored",
        })
        self.assertEqual(closed["model_kind"], "closed_api")
        self.assertFalse(closed["snapshot_pinned"])
        self.assertEqual(closed["post_training_window_days"], 67)
        self.assertNotIn("extra_models_dev_field", closed)
        self.assertEqual(validate_model_cutoff_entry(closed), closed)

        # Explicit post_training_window_days overrides computed default, and fractional UTC Z timestamps work.
        custom = validate_model_cutoff_entry({
            "id": "openrouter/z-ai/glm-5.1-fp",
            "provider": "openrouter",
            "open_weights": True,
            "knowledge": "2026-03",
            "release_date": "2026-04-07",
            "post_training_window_days": 12,
            "weights_last_commit_utc": "2026-04-07T14:12:00.500Z",
        })
        self.assertEqual(custom["post_training_window_days"], 12)

        # model_kind must match open_weights when supplied.
        with self.assertRaises(OpenRSIError):
            validate_model_cutoff_entry({
                "id": "openai/gpt-6.3-astra",
                "provider": "openai",
                "open_weights": False,
                "model_kind": "open_weights",
            })
        with self.assertRaises(OpenRSIError):
            validate_model_cutoff_entry({
                "id": "openrouter/z-ai/glm-5.1",
                "provider": "openrouter",
                "open_weights": True,
                "model_kind": "closed_api",
            })

        # Non-dict or missing/invalid required and optional fields.
        with self.assertRaises(OpenRSIError):
            validate_model_cutoff_entry(["not", "a", "dict"])  # type: ignore[arg-type]

        for bad_patch in (
            {"id": ""},
            {"id": "   "},
            {"provider": ""},
            {"name": "   "},
            {"family": ""},
            {"open_weights": "false"},
            {"open_weights": 0},
            {"snapshot_pinned": "true"},
            {"snapshot_pinned": 1},
            {"post_training_window_days": -1},
            {"post_training_window_days": True},
            {"knowledge": "2026-13"},
            {"knowledge": "2026-00"},
            {"knowledge": "0000-02"},
            {"knowledge": "2025-02-29"},
            {"knowledge": "٢٠٢٦-٠٥"},
            {"knowledge": "٢٠٢٦-٠٥-١٨"},
            {"release_date": "2025-02-29"},
            {"release_date": "٢٠٢٦-٠٥-١٨"},
            {"release_date": "2026-03"},
            {"last_updated": "2026-02-30"},
            {"last_updated": "٢٠٢٦-٠٥-١٨"},
            {"weights_last_commit_utc": "2026-04-07T14:12:00+00:00"},
            {"weights_last_commit_utc": "2025-02-29T12:00:00Z"},
            {"weights_last_commit_utc": "٢٠٢٦-٠٤-٠٧T١٤:١٢:٠٠Z"},
            {"source_url": "ftp://example.com/model"},
            {"source_url": "https://"},
            {"source_url": "https://models.dev/api json"},
        ):
            with self.subTest(bad_patch=bad_patch), self.assertRaises(OpenRSIError):
                validate_model_cutoff_entry({
                    "id": "openai/test",
                    "provider": "openai",
                    "open_weights": False,
                    **bad_patch,
                })

    def test_post_training_window_days_leap_and_non_leap_february(self) -> None:
        # 2024 is a leap year: 2024-02 ends on 2024-02-29.
        leap_same = validate_model_cutoff_entry({
            "id": "m/leap-same", "provider": "openai", "open_weights": False,
            "knowledge": "2024-02", "release_date": "2024-02-29",
        })
        self.assertEqual(leap_same["post_training_window_days"], 0)
        leap_next = validate_model_cutoff_entry({
            "id": "m/leap-next", "provider": "openai", "open_weights": False,
            "knowledge": "2024-02", "release_date": "2024-03-01",
        })
        self.assertEqual(leap_next["post_training_window_days"], 1)

        # 2025 is non-leap: 2025-02 ends on 2025-02-28.
        non_leap = validate_model_cutoff_entry({
            "id": "m/non-leap", "provider": "openai", "open_weights": False,
            "knowledge": "2025-02", "release_date": "2025-03-01",
        })
        self.assertEqual(non_leap["post_training_window_days"], 1)
        non_leap_same = validate_model_cutoff_entry({
            "id": "m/non-leap-same", "provider": "openai", "open_weights": False,
            "knowledge": "2025-02", "release_date": "2025-02-28",
        })
        self.assertEqual(non_leap_same["post_training_window_days"], 0)

        # Exact YYYY-MM-DD knowledge date and clamping at 0 when release_date precedes knowledge.
        exact = validate_model_cutoff_entry({
            "id": "m/exact", "provider": "openai", "open_weights": False,
            "knowledge": "2026-05-18", "release_date": "2026-12-11",
        })
        self.assertEqual(exact["post_training_window_days"], 207)
        clamped = validate_model_cutoff_entry({
            "id": "m/clamped", "provider": "openai", "open_weights": False,
            "knowledge": "2026-06", "release_date": "2026-05-15",
        })
        self.assertEqual(clamped["post_training_window_days"], 0)

    def test_open_weight_pre_cutoff_and_post_cutoff(self) -> None:
        glm = {
            "id": "openrouter/z-ai/glm-5.1",
            "provider": "openrouter",
            "name": "GLM 5.1",
            "family": "glm",
            "open_weights": True,
            "knowledge": None,
            "release_date": "2026-04-07",
            "weights_last_commit_utc": "2026-04-07T14:12:00Z",
            "source_url": "https://huggingface.co/zai-org/GLM-5.1",
        }
        res = check_model_cutoff(glm, "2026-05-29")
        self.assertTrue(res["eligible"])
        self.assertEqual(res["status"], "pre_cutoff")
        self.assertEqual(res["id"], "openrouter/z-ai/glm-5.1")
        self.assertEqual(res["model_kind"], "open_weights")
        self.assertEqual(res["cutoff_date"], "2026-05-29")
        self.assertEqual(res["freeze_date"], "2026-04-07")
        self.assertEqual(res["freeze_source"], "weights_last_commit_utc")
        self.assertTrue(res["snapshot_pinned"])
        self.assertEqual(res["reasons"], [])
        self.assertEqual(res["warnings"], [])

        # Boundary: weights commit on exact cutoff date is post_cutoff.
        res_on = check_model_cutoff(glm, "2026-04-07")
        self.assertFalse(res_on["eligible"])
        self.assertEqual(res_on["status"], "post_cutoff")
        self.assertEqual(res_on["freeze_source"], "weights_last_commit_utc")
        self.assertTrue(any("weights_last_commit_utc" in r for r in res_on["reasons"]))

        # Weights commit strictly after cutoff is post_cutoff.
        res_after = check_model_cutoff(glm, "2026-03-01")
        self.assertFalse(res_after["eligible"])
        self.assertEqual(res_after["status"], "post_cutoff")

    def test_closed_api_pre_cutoff_and_floating_alias_warning(self) -> None:
        floating = {
            "id": "openai/gpt-5.4",
            "provider": "openai",
            "name": "GPT-5.4",
            "family": "gpt-5",
            "open_weights": False,
            "knowledge": "2026-02",
            "release_date": "2026-03-05",
            "last_updated": "2026-03-05",
            "source_url": "https://models.dev/api.json",
        }
        res = check_model_cutoff(floating, "2026-05-29")
        self.assertTrue(res["eligible"])
        self.assertEqual(res["status"], "pre_cutoff")
        self.assertEqual(res["model_kind"], "closed_api")
        self.assertEqual(res["freeze_date"], "2026-03-05")
        self.assertEqual(res["freeze_source"], "release_date")
        self.assertEqual(res["knowledge"], "2026-02")
        self.assertEqual(res["release_date"], "2026-03-05")
        self.assertEqual(res["post_training_window_days"], 5)
        self.assertFalse(res["snapshot_pinned"])
        self.assertEqual(res["reasons"], [])
        self.assertIn(
            "floating alias (snapshot_pinned=false): record provider model/fingerprint per run",
            res["warnings"],
        )

        # Pinned closed-API snapshot suppresses floating-alias warning.
        pinned = dict(floating, id="openai/gpt-5.4-2026-03-05", snapshot_pinned=True)
        res_pinned = check_model_cutoff(pinned, "2026-05-29")
        self.assertTrue(res_pinned["eligible"])
        self.assertEqual(res_pinned["status"], "pre_cutoff")
        self.assertEqual(res_pinned["freeze_source"], "release_date")
        self.assertTrue(res_pinned["snapshot_pinned"])
        self.assertEqual(res_pinned["warnings"], [])

    def test_closed_api_straddling_release_fail_closed(self) -> None:
        straddling = {
            "id": "openai/gpt-6.3-astra",
            "provider": "openai",
            "name": "GPT-6.3 Astra",
            "family": "gpt-6",
            "open_weights": False,
            "snapshot_pinned": True,
            "knowledge": "2026-05-18",
            "release_date": "2026-12-11",
            "last_updated": "2026-12-11",
            "source_url": "https://models.dev/api.json",
        }
        res = check_model_cutoff(straddling, "2026-05-29")
        self.assertFalse(res["eligible"])
        self.assertEqual(res["status"], "straddling_release")
        self.assertEqual(res["freeze_date"], "2026-12-11")
        self.assertEqual(res["freeze_source"], "release_date")
        self.assertEqual(res["post_training_window_days"], 207)
        self.assertEqual(
            res["reasons"],
            [
                "knowledge (2026-05-18) precedes cutoff 2026-05-29, but release_date (2026-12-11) "
                "is on or after cutoff (post-training SFT/RL window of 207 days straddles cutoff; "
                "treat as unverified or evaluate on a fresh breakthrough dated after 2026-12-11)"
            ],
        )
        self.assertEqual(res["warnings"], [])

        # Boundary: release_date == cutoff_date while end_of(knowledge) < cutoff -> straddling_release.
        month_straddle = {
            "id": "anthropic/claude-opus-4-8",
            "provider": "anthropic",
            "open_weights": False,
            "knowledge": "2026-05",
            "release_date": "2026-06-01",
        }
        res_boundary = check_model_cutoff(month_straddle, "2026-06-01")
        self.assertFalse(res_boundary["eligible"])
        self.assertEqual(res_boundary["status"], "straddling_release")
        self.assertEqual(res_boundary["post_training_window_days"], 1)
        self.assertIn(
            "floating alias (snapshot_pinned=false): record provider model/fingerprint per run",
            res_boundary["warnings"],
        )

    def test_closed_api_post_cutoff_and_unknown(self) -> None:
        # knowledge on or after cutoff_date -> post_cutoff.
        post_exact = {
            "id": "xai/grok-next",
            "provider": "xai",
            "open_weights": False,
            "snapshot_pinned": True,
            "knowledge": "2026-05-29",
            "release_date": "2026-07-01",
        }
        res_exact = check_model_cutoff(post_exact, "2026-05-29")
        self.assertFalse(res_exact["eligible"])
        self.assertEqual(res_exact["status"], "post_cutoff")
        self.assertEqual(res_exact["freeze_source"], "release_date")
        self.assertTrue(any("on or after cutoff" in r for r in res_exact["reasons"]))

        # YYYY-MM knowledge whose calendar month-end >= cutoff_date -> post_cutoff.
        post_month = dict(post_exact, knowledge="2026-05")
        res_month = check_model_cutoff(post_month, "2026-05-29")
        self.assertFalse(res_month["eligible"])
        self.assertEqual(res_month["status"], "post_cutoff")

        # Missing knowledge with release_date >= cutoff_date -> post_cutoff.
        missing_knowledge = {
            "id": "google/gemini-next",
            "provider": "google",
            "open_weights": False,
            "release_date": "2026-05-29",
        }
        res_no_k = check_model_cutoff(missing_knowledge, "2026-05-29")
        self.assertFalse(res_no_k["eligible"])
        self.assertEqual(res_no_k["status"], "post_cutoff")
        self.assertIsNone(res_no_k["knowledge"])
        self.assertIsNone(res_no_k["post_training_window_days"])

        # Neither weights_last_commit_utc nor release_date -> unknown.
        unknown = {
            "id": "mystery/model",
            "provider": "mystery",
            "open_weights": False,
            "knowledge": "2025-12",
        }
        res_unknown = check_model_cutoff(unknown, "2026-05-29")
        self.assertFalse(res_unknown["eligible"])
        self.assertEqual(res_unknown["status"], "unknown")
        self.assertIsNone(res_unknown["freeze_date"])
        self.assertIsNone(res_unknown["freeze_source"])
        self.assertTrue(any("missing" in r for r in res_unknown["reasons"]))

        # Invalid cutoff_date rejected (including non-ASCII Unicode digits).
        for bad_cutoff in ("2026-05", "٢٠٢٦-٠٥-٢٩"):
            with self.subTest(bad_cutoff=bad_cutoff), self.assertRaises(OpenRSIError):
                check_model_cutoff(unknown, bad_cutoff)

    def test_validate_cutoff_registry_deduplication(self) -> None:
        rows = [
            {
                "id": "openai/gpt-6.3-astra",
                "provider": "openai",
                "open_weights": False,
                "knowledge": "2026-05-18",
                "release_date": "2026-12-11",
            },
            {
                "id": "openrouter/z-ai/glm-5.1",
                "provider": "openrouter",
                "open_weights": True,
                "weights_last_commit_utc": "2026-04-07T14:12:00Z",
            },
        ]
        reg = validate_cutoff_registry({"schema_version": 1, "models": rows})
        self.assertEqual([m["id"] for m in reg["models"]], ["openai/gpt-6.3-astra", "openrouter/z-ai/glm-5.1"])
        self.assertEqual([m["model_kind"] for m in reg["models"]], ["closed_api", "open_weights"])

        # Duplicate id rejected.
        with self.assertRaises(OpenRSIError):
            validate_cutoff_registry({"schema_version": 1, "models": [rows[0], rows[0]]})

        # Invalid top-level schema_version or models rejected (including bool True == 1).
        for bad in (
            {"schema_version": True, "models": []},
            {"schema_version": 2, "models": []},
            {"schema_version": 1, "models": {}},
            [],
        ):
            with self.subTest(bad=bad), self.assertRaises(OpenRSIError):
                validate_cutoff_registry(bad)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
