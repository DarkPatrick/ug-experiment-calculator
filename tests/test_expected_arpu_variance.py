"""Acceptance tests: `expected arpu, $` own per-user variance, pending-trial outcome variance,
fact for matured trials.

Written from the specification before the implementation. No ClickHouse is used: the tests cover
the Python numerics of `calc_cumulative_aggregates` (against a brute-force per-user computation),
the stats rows, the packaged yaml config and the text of `monetization_metrics.sql`.
"""
from __future__ import annotations

import importlib
import math
import re
import string
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
import scipy.stats as scipy_stats
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PACKAGE_NAME = "ug_experiment_calculator"

METRIC = "expected arpu, $"
ARPU_METRIC = "arpu, $"
USER_VAR = "expected_arpu_user_var"
PENDING_SUM = "expected_pending_trial_var_sum"
TOTAL_VAR = "expected_arpu_var"
NEW_COLUMNS = (USER_VAR, PENDING_SUM, TOTAL_VAR)
CUSHION = "trial_maturity_cushion_seconds"
WEB_CUSHION = "web_trial_maturity_cushion_seconds"
SOURCES = ["UG_WEB", "UG_IOS", "UG_ANDROID", "UGT_ANDROID", "UGT_IOS", "UG_CRM"]
PLACEHOLDERS = {
    "exp_users_table",
    "subscription_table",
    "client_sql",
    "segment_sql",
    "segment_hash_sql",
    "trial_conversion_model_table",
    "attribution_window_seconds",
}
RENDER_PARAMS = {
    "exp_users_table": "sandbox.exp_users_1",
    "subscription_table": "sandbox.subscriptions_1",
    "client_sql": "'UG_WEB'",
    "segment_sql": "'Total'",
    "segment_hash_sql": "'hash'",
    "trial_conversion_model_table": "sandbox.trial_conversion_model",
    "attribution_window_seconds": 259200,
}
FINAL_SELECT_MARKER = "\nselect\n"


# --------------------------------------------------------------------------- subject under test
def _package_dir() -> Path:
    return REPO_ROOT / PACKAGE_NAME


def _metrics():
    return importlib.import_module(f"{PACKAGE_NAME}.metrics")


def _metrics_yaml() -> Path:
    return _package_dir() / "metrics.yaml"


def _load_config(path: Path) -> dict[str, dict]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    merged = {}
    for name, items in raw.items():
        config = {}
        for item in items:
            config.update(item)
        merged[name] = config
    return merged


def _sql() -> str:
    return (_package_dir() / "queries" / "monetization_metrics.sql").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- numeric fixtures
DAYS = ["2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05"]

# variation -> day -> (per-user expected revenue, per-user fact revenue, pending trials (price, p)).
# A day that is not listed has no row at all for that variation; an empty tuple of users is a
# row with members = 0.
USERS = {
    1: {
        "2026-03-01": ((0, 0, 0, 12.5, 0, 7.0), (0, 0, 0, 0, 0, 7.0), ((50.0, 0.25),)),
        "2026-03-02": ((0, 30.0), (0, 30.0), ()),
        "2026-03-03": ((), (), ()),
        "2026-03-04": ((5.0,), (0.0,), ((20.0, 0.25),)),
        "2026-03-05": ((0, 0, 9.99, 0, 49.99, 3.5), (0, 0, 9.99, 0, 49.99, 0), ((35.0, 0.1),)),
    },
    2: {
        "2026-03-01": ((0, 0, 20.0), (0, 0, 0), ((40.0, 0.5),)),
        "2026-03-03": ((1.0, 0, 0, 0, 60.0), (0, 0, 0, 0, 60.0), ((10.0, 0.1), (99.0, 0.0), (15.0, 1.0))),
        "2026-03-04": ((0, 0), (0, 0), ()),
        "2026-03-05": ((14.0,), (14.0,), ()),
    },
    3: {
        "2026-03-01": ((8.0,), (8.0,), ()),
        "2026-03-02": ((), (), ()),
        "2026-03-04": ((0, 16.0, 0), (0, 0, 0), ((64.0, 0.25),)),
    },
    4: {
        "2026-03-03": ((), (), ()),
        "2026-03-04": ((0, 3.0), (0, 3.0), ()),
    },
}


def _sample_variance(values) -> float:
    values = [float(value) for value in values]
    return float(np.var(values, ddof=1)) if len(values) >= 2 else 0.0


def _pending_variance(trials) -> float:
    return float(sum(price * price * prob * (1 - prob) for price, prob in trials))


def _daily_frame(users=USERS, *, pending_scale: float = 1.0) -> pd.DataFrame:
    rows = []
    for variation, days in users.items():
        for day, (expected, revenue, trials) in days.items():
            rows.append({
                "dt": day,
                "variation": variation,
                "members": len(expected),
                "subscriber_cnt": sum(1 for value in expected if value > 0),
                "revenue": float(sum(revenue)),
                "expected_revenue": float(sum(expected)),
                "arpu_var": _sample_variance(revenue),
                USER_VAR: _sample_variance(expected),
                PENDING_SUM: _pending_variance(trials) * pending_scale,
            })
    return pd.DataFrame(rows)


def _to_date(users, variation: int, day: str):
    """All per-user values and pending trials of a variation up to and including `day`."""
    expected, revenue, trials = [], [], []
    for current_day, (day_expected, day_revenue, day_trials) in users.get(variation, {}).items():
        if current_day <= day:
            expected.extend(day_expected)
            revenue.extend(day_revenue)
            trials.extend(day_trials)
    return expected, revenue, trials


def _pooled_reference(counts, sums, variances) -> list[float]:
    """The documented day-by-day pooling of two sample variances (spec, Existing behaviour)."""
    result = []
    prev_count, prev_sum, prev_var = 0.0, 0.0, 0.0
    for count, total, variance in zip(counts, sums, variances):
        total_count, total_sum = prev_count + count, prev_sum + total
        if total_count <= 1:
            current = 0.0
        elif prev_count == 0:
            current = variance
        else:
            prev_mean = prev_sum / prev_count
            mean = total / count if count else 0.0
            total_mean = total_sum / total_count
            current = (
                (prev_count - 1) * prev_var + (count - 1) * variance
                + prev_count * (prev_mean - total_mean) ** 2 + count * (mean - total_mean) ** 2
            ) / (total_count - 1)
        result.append(current)
        prev_count, prev_sum, prev_var = total_count, total_sum, current
    return result


def _row(frame: pd.DataFrame, day: str, variation: int) -> pd.Series:
    rows = frame[(frame["dt"].astype(str) == day) & (frame["variation"] == variation)]
    if len(rows) != 1:
        raise AssertionError(f"expected exactly one row for {day} / variation {variation}, got {len(rows)}")
    return rows.iloc[0]


def _cumulative_frame() -> pd.DataFrame:
    """A hand-made cumulative frame: the input of the stats step."""
    return pd.DataFrame([
        {"dt": "2026-03-01", "variation": 1, "members": 1000, "revenue": 900.0, "expected_revenue": 1500.0, "arpu_var": 40.0, TOTAL_VAR: 55.0},
        {"dt": "2026-03-01", "variation": 2, "members": 990, "revenue": 1000.0, "expected_revenue": 1700.0, "arpu_var": 44.0, TOTAL_VAR: 71.0},
        {"dt": "2026-03-01", "variation": 3, "members": 1010, "revenue": 880.0, "expected_revenue": 1400.0, "arpu_var": 38.0, TOTAL_VAR: 49.5},
        {"dt": "2026-03-02", "variation": 1, "members": 2100, "revenue": 2000.0, "expected_revenue": 3300.0, "arpu_var": 41.0, TOTAL_VAR: 58.0},
        {"dt": "2026-03-02", "variation": 2, "members": 2050, "revenue": 2300.0, "expected_revenue": 3900.0, "arpu_var": 47.0, TOTAL_VAR: 77.0},
        {"dt": "2026-03-02", "variation": 3, "members": 2080, "revenue": 1900.0, "expected_revenue": 3100.0, "arpu_var": 39.0, TOTAL_VAR: 52.0},
    ])


def _close(test: unittest.TestCase, actual, expected, rel_tol: float, message: str) -> None:
    actual, expected = float(actual), float(expected)
    test.assertTrue(
        math.isclose(actual, expected, rel_tol=rel_tol, abs_tol=1e-12),
        f"{message}: got {actual!r}, expected {expected!r}",
    )


class _NumericCase(unittest.TestCase):
    def _cumulate(self, frame: pd.DataFrame) -> pd.DataFrame:
        return _metrics().calc_cumulative_aggregates(frame)

    def _with_total(self, frame: pd.DataFrame) -> pd.DataFrame:
        result = self._cumulate(frame)
        self.assertIn(TOTAL_VAR, result.columns, "calc_cumulative_aggregates must derive expected_arpu_var")
        return result


# --------------------------------------------------------------------------- criterion 1
class MetricConfigTest(unittest.TestCase):
    def test_expected_arpu_points_at_its_own_variance(self) -> None:
        config = _load_config(_metrics_yaml())[METRIC]
        self.assertEqual(config.get("variance"), TOTAL_VAR)

    def test_other_fields_of_expected_arpu_are_unchanged(self) -> None:
        config = _load_config(_metrics_yaml())[METRIC]
        self.assertEqual(config.get("numerator"), "expected_revenue")
        self.assertEqual(config.get("denominator"), "members")
        self.assertIs(config.get("percentage"), False)
        self.assertEqual(config.get("sources"), SOURCES)
        self.assertEqual(config.get("platforms"), ["all"])
        self.assertEqual(config.get("table_position"), 1)
        self.assertIs(config.get("include_in_summary"), False)
        self.assertNotIn("distribution", config)

    def test_arpu_and_lifetime_arpu_keep_their_variance(self) -> None:
        configs = _load_config(_metrics_yaml())
        self.assertEqual(configs[ARPU_METRIC].get("variance"), "arpu_var")
        self.assertEqual(configs[ARPU_METRIC].get("numerator"), "revenue")
        lifetime = [
            cfg for cfg in configs.values()
            if cfg.get("numerator") == "lifetime_revenue" and cfg.get("denominator") == "members"
        ]
        self.assertEqual(len(lifetime), 1)
        self.assertEqual(lifetime[0].get("variance"), "lifetime_arpu_var")

    def test_no_other_metric_names_a_new_column(self) -> None:
        for name, config in _load_config(_metrics_yaml()).items():
            used = {config.get("numerator"), config.get("denominator"), config.get("variance")}
            if name == METRIC:
                self.assertFalse(used & {USER_VAR, PENDING_SUM}, name)
            else:
                self.assertFalse(used & set(NEW_COLUMNS), name)

    def test_new_columns_are_not_stats(self) -> None:
        stats = _load_config(_package_dir() / "stats.yaml")
        self.assertFalse(set(stats) & set(NEW_COLUMNS))
        self.assertIn("expected_revenue", stats)


# --------------------------------------------------------------------------- criterion 2
class CumulativeUserVarianceTest(_NumericCase):
    def test_pooled_user_variance_equals_the_variance_of_all_users_to_date(self) -> None:
        result = self._cumulate(_daily_frame())
        for variation in USERS:
            for day in DAYS:
                expected, _, _ = _to_date(USERS, variation, day)
                _close(
                    self, _row(result, day, variation)[USER_VAR], _sample_variance(expected), 1e-9,
                    f"cumulative {USER_VAR}, variation {variation}, {day}",
                )

    def test_group_means_come_from_expected_revenue_not_revenue(self) -> None:
        frame = _daily_frame()
        result = self._cumulate(frame)
        variation, day = 1, DAYS[-1]
        counts, revenue_sums, variances = [], [], []
        for current_day in DAYS:
            expected, revenue, _ = USERS[variation][current_day]
            counts.append(len(expected))
            revenue_sums.append(float(sum(revenue)))
            variances.append(_sample_variance(expected))
        with_revenue_means = _pooled_reference(counts, revenue_sums, variances)[-1]
        truth = _sample_variance(_to_date(USERS, variation, day)[0])
        # fixture self-check: the two candidate results are far apart
        self.assertGreater(abs(with_revenue_means - truth), 1e-3)
        actual = float(_row(result, day, variation)[USER_VAR])
        _close(self, actual, truth, 1e-9, f"cumulative {USER_VAR}")
        self.assertGreater(abs(actual - with_revenue_means), 1e-3)

    def test_inputs_of_the_derivation_are_cumulative_sums(self) -> None:
        result = self._cumulate(_daily_frame())
        for variation in USERS:
            for day in DAYS:
                expected, revenue, trials = _to_date(USERS, variation, day)
                row = _row(result, day, variation)
                self.assertEqual(float(row["members"]), float(len(expected)))
                _close(self, row["expected_revenue"], sum(expected), 1e-12, "expected_revenue")
                _close(self, row["revenue"], sum(revenue), 1e-12, "revenue")
                _close(self, row[PENDING_SUM], _pending_variance(trials), 1e-12, PENDING_SUM)


# --------------------------------------------------------------------------- criterion 3
class DerivedVarianceTest(_NumericCase):
    def test_total_is_user_variance_plus_pending_sum_over_members(self) -> None:
        result = self._with_total(_daily_frame())
        for _, row in result.iterrows():
            members = float(row["members"])
            expected = float(row[USER_VAR]) + (float(row[PENDING_SUM]) / members if members > 0 else 0.0)
            _close(self, row[TOTAL_VAR], expected, 1e-12, f"{TOTAL_VAR}, variation {row['variation']}, {row['dt']}")

    def test_total_matches_the_brute_force_per_user_computation(self) -> None:
        result = self._with_total(_daily_frame())
        checked_positive_pending = 0
        for variation in USERS:
            for day in DAYS:
                expected, _, trials = _to_date(USERS, variation, day)
                pending = _pending_variance(trials) / len(expected) if expected else 0.0
                checked_positive_pending += pending > 0
                _close(
                    self, _row(result, day, variation)[TOTAL_VAR], _sample_variance(expected) + pending, 1e-9,
                    f"{TOTAL_VAR}, variation {variation}, {day}",
                )
        self.assertGreater(checked_positive_pending, 5)

    def test_total_equals_user_variance_when_nothing_is_pending(self) -> None:
        result = self._with_total(_daily_frame(pending_scale=0.0))
        self.assertTrue((result[PENDING_SUM] == 0).all())
        for _, row in result.iterrows():
            _close(self, row[TOTAL_VAR], row[USER_VAR], 1e-12, f"variation {row['variation']}, {row['dt']}")
        self.assertGreater(float(result[TOTAL_VAR].max()), 0.0)

    def test_total_is_zero_and_finite_without_members(self) -> None:
        result = self._with_total(_daily_frame())
        self.assertTrue(np.isfinite(result[TOTAL_VAR].astype(float)).all(), "NaN or infinity in expected_arpu_var")
        no_members = result[result["members"] == 0]
        self.assertEqual(len(no_members), 3)  # variation 4 on days 1-3
        self.assertTrue((no_members[TOTAL_VAR].astype(float) == 0.0).all())


# --------------------------------------------------------------------------- criterion 4
class MissingInputsTest(_NumericCase):
    def test_no_total_when_any_input_column_is_missing(self) -> None:
        full = _daily_frame()
        for missing in ([USER_VAR], [PENDING_SUM], ["expected_revenue"], ["members"], [USER_VAR, PENDING_SUM]):
            with self.subTest(missing=missing):
                result = self._cumulate(full.drop(columns=missing))
                self.assertNotIn(TOTAL_VAR, result.columns)
                self.assertEqual(len(result), len(DAYS) * len(USERS))

    def test_metric_is_skipped_when_the_variance_inputs_are_missing(self) -> None:
        frame = _daily_frame().drop(columns=[USER_VAR, PENDING_SUM])
        cumulative = self._cumulate(frame)
        for suppress in (False, True):
            with self.subTest(suppress_significance=suppress):
                stats = _metrics().calc_metrics_stats_by_variation_pairs(
                    cumulative, _metrics_yaml(), control_variation=1, client="UG_WEB", suppress_significance=suppress,
                )
                metrics = set(stats["metric"]) if not stats.empty else set()
                self.assertIn(ARPU_METRIC, metrics)
                self.assertNotIn(METRIC, metrics)

    def test_metric_is_skipped_for_a_hand_made_frame_without_the_total(self) -> None:
        cumulative = _cumulative_frame().drop(columns=[TOTAL_VAR])
        stats = _metrics().calc_metrics_stats_by_variation_pairs(cumulative, _metrics_yaml(), client="UG_IOS")
        self.assertEqual(int((stats["metric"] == ARPU_METRIC).sum()), 4)
        self.assertEqual(int((stats["metric"] == METRIC).sum()), 0)


# --------------------------------------------------------------------------- criterion 5
def _without_new(frame: pd.DataFrame) -> pd.DataFrame:
    return frame[[column for column in frame.columns if column not in NEW_COLUMNS]].reset_index(drop=True)


class UnchangedOutputsTest(_NumericCase):
    def test_other_columns_do_not_depend_on_the_new_inputs(self) -> None:
        full = _daily_frame()
        with_new = self._cumulate(full)
        without_new = self._cumulate(full.drop(columns=[USER_VAR, PENDING_SUM]))
        pd.testing.assert_frame_equal(_without_new(with_new), _without_new(without_new), check_exact=True)

    def test_arpu_var_is_still_pooled_with_revenue_means(self) -> None:
        result = self._cumulate(_daily_frame())
        for variation in USERS:
            for day in DAYS:
                _, revenue, _ = _to_date(USERS, variation, day)
                _close(
                    self, _row(result, day, variation)["arpu_var"], _sample_variance(revenue), 1e-9,
                    f"arpu_var, variation {variation}, {day}",
                )

    def test_ordinary_columns_are_cumulative_sums(self) -> None:
        result = self._cumulate(_daily_frame())
        for variation in USERS:
            for day in DAYS:
                expected, _, _ = _to_date(USERS, variation, day)
                row = _row(result, day, variation)
                self.assertEqual(float(row["subscriber_cnt"]), float(sum(1 for value in expected if value > 0)))
                self.assertEqual(float(row["members"]), float(len(expected)))

    def test_arpu_rows_do_not_depend_on_the_new_columns(self) -> None:
        metrics = _metrics()
        base = _daily_frame()
        other = base.copy()
        other[USER_VAR] = other[USER_VAR] * 7 + 3
        other[PENDING_SUM] = other[PENDING_SUM] * 11 + 5
        frames = [base, other, base.drop(columns=[USER_VAR, PENDING_SUM])]
        arpu_rows = []
        for frame in frames:
            stats = metrics.calc_metrics_stats_by_variation_pairs(
                metrics.calc_cumulative_aggregates(frame), _metrics_yaml(), control_variation=1, client="UG_WEB",
            )
            rows = stats[stats["metric"] == ARPU_METRIC].reset_index(drop=True)
            self.assertGreater(len(rows), 0)
            self.assertEqual(set(rows["variance"]), {"arpu_var"})
            arpu_rows.append(rows)
        pd.testing.assert_frame_equal(arpu_rows[0], arpu_rows[1], check_exact=True)
        pd.testing.assert_frame_equal(arpu_rows[0], arpu_rows[2], check_exact=True)


# --------------------------------------------------------------------------- criterion 6
class StatsRowsTest(_NumericCase):
    def _rows(self, cumulative: pd.DataFrame, **kwargs) -> pd.DataFrame:
        stats = _metrics().calc_metrics_stats_by_variation_pairs(cumulative, _metrics_yaml(), **kwargs)
        self.assertFalse(stats.empty)
        rows = stats[stats["metric"] == METRIC].reset_index(drop=True)
        self.assertGreater(len(rows), 0, "no `expected arpu, $` rows")
        self.assertEqual(set(rows["variance"]), {TOTAL_VAR})
        return rows

    def test_rows_use_expected_arpu_var_and_members(self) -> None:
        cumulative = _cumulative_frame()
        rows = self._rows(cumulative, control_variation=1, client="UG_WEB")
        self.assertEqual(len(rows), 4)
        calc_stats = _metrics().calc_stats
        z_value = scipy_stats.norm.ppf(0.975)
        for _, row in rows.iterrows():
            control = _row(cumulative, row["dt"], 1)
            test = _row(cumulative, row["dt"], int(row["test_variation"]))
            mean_0 = control["expected_revenue"] / control["members"]
            mean_1 = test["expected_revenue"] / test["members"]
            _close(self, row["mean_0"], mean_0, 1e-12, "mean_0")
            _close(self, row["mean_1"], mean_1, 1e-12, "mean_1")
            _close(self, row["mean_diff"], mean_1 - mean_0, 1e-12, "mean_diff")
            self.assertEqual(row["numerator"], "expected_revenue")
            self.assertEqual(row["denominator"], "members")
            reference = calc_stats(
                mean_0=mean_0, mean_1=mean_1, var_0=control[TOTAL_VAR], var_1=test[TOTAL_VAR],
                len_0=control["members"], len_1=test["members"],
            )
            _close(self, row["pvalue"], reference["pvalue"], 1e-12, "pvalue")
            _close(self, row["ci_low"], reference["ci"][0][0], 1e-12, "ci_low")
            _close(self, row["ci_high"], reference["ci"][0][1], 1e-12, "ci_high")
            # independent of calc_stats: normal interval around the difference
            error = math.sqrt(control[TOTAL_VAR] / control["members"] + test[TOTAL_VAR] / test["members"])
            _close(self, row["ci_low"], (mean_1 - mean_0) - z_value * error, 1e-9, "ci_low (direct)")
            _close(self, row["ci_high"], (mean_1 - mean_0) + z_value * error, 1e-9, "ci_high (direct)")
            # and not the variance of `arpu, $`
            borrowed = calc_stats(
                mean_0=mean_0, mean_1=mean_1, var_0=control["arpu_var"], var_1=test["arpu_var"],
                len_0=control["members"], len_1=test["members"],
            )
            self.assertGreater(abs(float(row["ci_low"]) - float(borrowed["ci"][0][0])), 1e-6)

    def test_bandit_rows_have_no_significance(self) -> None:
        rows = self._rows(_cumulative_frame(), control_variation=1, client="UG_WEB", suppress_significance=True)
        self.assertEqual(len(rows), 4)
        for _, row in rows.iterrows():
            self.assertTrue(math.isnan(row["pvalue"]))
            self.assertTrue(math.isnan(row["ci_low"]))
            self.assertTrue(math.isnan(row["ci_high"]))
            self.assertTrue(math.isfinite(row["mean_0"]) and math.isfinite(row["mean_1"]))

    def test_daily_rows_to_stats_end_to_end(self) -> None:
        cumulative = self._cumulate(_daily_frame())
        rows = self._rows(cumulative, control_variation=1, client="UG_IOS")
        day = DAYS[-1]
        row = rows[(rows["dt"] == day) & (rows["test_variation"] == 2)]
        self.assertEqual(len(row), 1)
        row = row.iloc[0]
        values = {}
        for variation in (1, 2):
            expected, _, trials = _to_date(USERS, variation, day)
            values[variation] = (
                sum(expected) / len(expected),
                _sample_variance(expected) + _pending_variance(trials) / len(expected),
                len(expected),
            )
        reference = _metrics().calc_stats(
            mean_0=values[1][0], mean_1=values[2][0], var_0=values[1][1], var_1=values[2][1],
            len_0=values[1][2], len_1=values[2][2],
        )
        _close(self, row["mean_0"], values[1][0], 1e-9, "mean_0")
        _close(self, row["mean_1"], values[2][0], 1e-9, "mean_1")
        _close(self, row["pvalue"], reference["pvalue"], 1e-9, "pvalue")
        _close(self, row["ci_low"], reference["ci"][0][0], 1e-9, "ci_low")
        _close(self, row["ci_high"], reference["ci"][0][1], 1e-9, "ci_high")


# --------------------------------------------------------------------------- edge cases
class EdgeCasesTest(_NumericCase):
    def test_empty_frame(self) -> None:
        result = self._cumulate(_daily_frame().iloc[0:0])
        self.assertTrue(result.empty)

    def test_single_member_with_a_pending_trial(self) -> None:
        frame = pd.DataFrame([{
            "dt": "2026-03-01", "variation": 1, "members": 1, "revenue": 0.0, "expected_revenue": 2.0,
            "arpu_var": 0.0, USER_VAR: 0.0, PENDING_SUM: 4.0,
        }])
        result = self._with_total(frame)
        self.assertEqual(float(result[USER_VAR].iloc[0]), 0.0)
        _close(self, result[TOTAL_VAR].iloc[0], 4.0, 1e-12, TOTAL_VAR)

    def test_no_members_anywhere(self) -> None:
        frame = pd.DataFrame([
            {"dt": day, "variation": variation, "members": 0, "revenue": 0.0, "expected_revenue": 0.0,
             "arpu_var": 0.0, USER_VAR: 0.0, PENDING_SUM: 0.0}
            for day in DAYS[:2] for variation in (1, 2)
        ])
        result = self._with_total(frame)
        self.assertEqual(len(result), 4)
        self.assertTrue(np.isfinite(result[TOTAL_VAR].astype(float)).all())
        self.assertTrue((result[TOTAL_VAR].astype(float) == 0.0).all())

    def test_unsigned_integer_members_with_a_leading_empty_day(self) -> None:
        frame = pd.DataFrame({
            "dt": ["2026-03-01", "2026-03-02", "2026-03-01", "2026-03-02"],
            "variation": [1, 1, 2, 2],
            "members": np.array([0, 4, 3, 0], dtype=np.uint64),
            "revenue": [0.0, 10.0, 6.0, 0.0],
            "expected_revenue": [0.0, 12.0, 9.0, 0.0],
            "arpu_var": [0.0, 25.0, 12.0, 0.0],
            USER_VAR: [0.0, 36.0, 27.0, 0.0],
            PENDING_SUM: [0.0, 8.0, 6.0, 0.0],
        })
        result = self._with_total(frame)
        self.assertTrue(np.isfinite(result[TOTAL_VAR].astype(float)).all())
        self.assertEqual(float(_row(result, "2026-03-01", 1)[TOTAL_VAR]), 0.0)
        _close(self, _row(result, "2026-03-02", 1)[TOTAL_VAR], 36.0 + 8.0 / 4, 1e-12, "variation 1")
        _close(self, _row(result, "2026-03-01", 2)[TOTAL_VAR], 27.0 + 6.0 / 3, 1e-12, "variation 2, day 1")
        _close(self, _row(result, "2026-03-02", 2)[TOTAL_VAR], 27.0 + 6.0 / 3, 1e-12, "variation 2, day 2")

    def test_missing_user_variance_value_counts_as_zero(self) -> None:
        frame = _daily_frame()
        single = frame["members"] == 1
        self.assertGreater(int(single.sum()), 0)
        frame.loc[single, USER_VAR] = np.nan
        result = self._with_total(frame)
        for variation in USERS:
            for day in DAYS:
                expected, _, trials = _to_date(USERS, variation, day)
                pending = _pending_variance(trials) / len(expected) if expected else 0.0
                _close(self, _row(result, day, variation)[TOTAL_VAR], _sample_variance(expected) + pending, 1e-9, f"{variation} {day}")

    def test_repeated_call_and_untouched_input(self) -> None:
        frame = _daily_frame()
        snapshot = frame.copy(deep=True)
        first = self._with_total(frame)
        second = self._with_total(frame)
        pd.testing.assert_frame_equal(frame, snapshot, check_exact=True)
        pd.testing.assert_frame_equal(first, second, check_exact=True)

    def test_row_order_and_date_type_do_not_matter(self) -> None:
        frame = _daily_frame()
        shuffled = frame.iloc[::-1].reset_index(drop=True)
        shuffled["dt"] = pd.to_datetime(shuffled["dt"])
        first = self._with_total(frame)
        second = self._with_total(shuffled)
        pd.testing.assert_frame_equal(first, second[first.columns], check_exact=True)

    def test_missing_variance_value_in_the_stats_frame_counts_as_zero(self) -> None:
        cumulative = _cumulative_frame()
        cumulative.loc[(cumulative["variation"] == 1) & (cumulative["dt"] == "2026-03-01"), TOTAL_VAR] = np.nan
        stats = _metrics().calc_metrics_stats_by_variation_pairs(cumulative, _metrics_yaml(), client="UG_WEB")
        rows = stats[(stats["metric"] == METRIC) & (stats["dt"] == "2026-03-01") & (stats["test_variation"] == 2)]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.iloc[0]["variance"], TOTAL_VAR)
        reference = _metrics().calc_stats(
            mean_0=1500.0 / 1000, mean_1=1700.0 / 990, var_0=0, var_1=71.0, len_0=1000, len_1=990,
        )
        _close(self, rows.iloc[0]["pvalue"], reference["pvalue"], 1e-12, "pvalue")

    def test_variation_without_members_gets_no_row_and_no_error(self) -> None:
        cumulative = _cumulative_frame()
        cumulative.loc[cumulative["variation"] == 3, ["members", "revenue", "expected_revenue", "arpu_var", TOTAL_VAR]] = 0
        stats = _metrics().calc_metrics_stats_by_variation_pairs(cumulative, _metrics_yaml(), client="UG_WEB")
        rows = stats[stats["metric"] == METRIC]
        self.assertEqual(set(rows["variance"]), {TOTAL_VAR})
        self.assertEqual(set(rows["test_variation"]), {2})

    def test_missing_config_file_still_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            _metrics().calc_metrics_stats_by_variation_pairs(
                _cumulative_frame(), _package_dir() / "no_such_metrics.yaml", client="UG_WEB",
            )


# --------------------------------------------------------------------------- SQL text helpers
def _strip_comments(sql: str) -> str:
    return "\n".join(line.split("--", 1)[0].rstrip() for line in sql.split("\n"))


def _final_select_tail(sql: str) -> str:
    cut = sql.rfind(FINAL_SELECT_MARKER)
    if cut < 0:
        raise AssertionError("no column-0 `select` line in the template")
    return sql[cut + len(FINAL_SELECT_MARKER):]


def _split_top_level(text: str) -> list[str]:
    items, depth, quote, start = [], 0, False, 0
    for index, char in enumerate(text):
        if char == "'":
            quote = not quote
        elif quote:
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            items.append(text[start:index])
            start = index + 1
    items.append(text[start:])
    return [item.strip() for item in items if item.strip()]


def _final_select_items(sql: str) -> dict[str, str]:
    """Output alias -> full text of the output expression of the final select."""
    tail = _final_select_tail(_strip_comments(sql))
    cut = tail.find("\nfrom\n")
    if cut < 0:
        raise AssertionError("no column-0 `from` line after the final select")
    items = {}
    for item in _split_top_level(tail[:cut]):
        match = re.search(r"\bas\s+`([A-Za-z0-9_]+)`$", item)
        if match is None:
            raise AssertionError(f"final select item without a backticked alias: {item[:80]!r}")
        if match.group(1) in items:
            raise AssertionError(f"duplicate output alias {match.group(1)!r}")
        items[match.group(1)] = item
    return items


def _placeholders(sql: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(sql) if name}


def _name_pattern(name: str) -> str:
    return rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])"


def _numeric_definitions(sql: str, name: str) -> list[int]:
    """Values of every `<integer product> as name` in the template, comments ignored."""
    text = _strip_comments(sql)
    values = []
    for match in re.finditer(rf"\bas\s+`?{_name_pattern(name)}`?", text):
        expression = re.split(r",|\bwith\b|\bselect\b", text[:match.start()])[-1]
        expression = re.sub(r"\s+", "", expression)
        wrapped = re.fullmatch(r"to[A-Za-z0-9]+\((.+)\)", expression)
        if wrapped:
            expression = wrapped.group(1)
        expression = expression.strip("()")
        if re.fullmatch(r"[0-9]+(\*[0-9]+)*", expression):
            values.append(math.prod(int(part) for part in expression.split("*")))
    return values


# --------------------------------------------------------------------------- criterion 7 (kept)
class SqlBaselineIntactTest(unittest.TestCase):
    def test_forbidden_text(self) -> None:
        sql = _sql()
        self.assertNotIn(";", sql)
        self.assertNotIn("604800", sql)
        self.assertNotIn("decimal", sql.lower())
        self.assertNotRegex(sql, r"\buniq(If)?\(")


# --------------------------------------------------------------------------- criteria 7 (new), 8
class SqlNewColumnsTest(unittest.TestCase):
    def test_final_select_outputs_the_new_columns(self) -> None:
        items = _final_select_items(_sql())
        self.assertIn("expected_revenue", items)
        self.assertIn(USER_VAR, items)
        self.assertIn(PENDING_SUM, items)
        self.assertNotIn(TOTAL_VAR, items)  # derived in Python after cumulation

    def test_each_cushion_is_defined_once_with_its_value(self) -> None:
        sql = _sql()
        self.assertEqual(_numeric_definitions(sql, CUSHION), [86400])
        self.assertEqual(_numeric_definitions(sql, WEB_CUSHION), [777600])

    def test_cushions_are_used_by_name(self) -> None:
        text = _strip_comments(_sql())
        for name in (CUSHION, WEB_CUSHION):
            with self.subTest(name=name):
                self.assertGreaterEqual(len(re.findall(_name_pattern(name), text)), 2, "defined but never referenced")
        # the 9-day value is written only where it is named
        self.assertLessEqual(len(re.findall(r"777600|\b9\s*\*\s*86400\b|\b86400\s*\*\s*9\b", text)), 1)
        self.assertRegex(text, r"like\s+'%web%'")
        self.assertIn("toUnixTimestamp(now())", text)

    def test_cushions_are_not_placeholders(self) -> None:
        placeholders = _placeholders(_sql())
        self.assertNotIn(CUSHION, placeholders)
        self.assertNotIn(WEB_CUSHION, placeholders)
        self.assertEqual(placeholders, PLACEHOLDERS)
        rendered = _sql().format(**RENDER_PARAMS)
        self.assertIn(CUSHION, rendered)


# --------------------------------------------------------------------------- criterion 8 (shape)
class CrmShapeTest(unittest.TestCase):
    def test_rendered_template_keeps_the_shape_the_crm_query_needs(self) -> None:
        rendered = _sql().format(**RENDER_PARAMS)
        cut = rendered.rfind(FINAL_SELECT_MARKER)
        self.assertGreater(cut, 0)
        prefix = rendered[:cut].rstrip()
        self.assertTrue(prefix.endswith(")"))
        self.assertTrue(prefix.lstrip().startswith("with"))
        self.assertIn("`subscription_matches_with_expected` as (", prefix)
        self.assertIn("`exp_users` as (", prefix)
        self.assertNotIn("{", rendered.replace("{}", ""))
        # the last column-0 select is the one that outputs the metric columns
        self.assertIn("as `members`", rendered[cut:])
        self.assertIn("as `expected_revenue`", rendered[cut:])

    def test_crm_member_query_still_renders(self) -> None:
        from ug_experiment_calculator import crm_metrics
        from ug_experiment_calculator.config import ExperimentCalculatorConfig

        exp_info = {
            "id": 8018,
            "is_crm": True,
            "provider_experiment_id": "6aa3c93262586c743c3dca16",
            "date_start": 1789139767,
            "date_end": 1789139800,
            "attribution_window_seconds": 259200,
            "segments": {"CRM purchases": {"pro_rights": "All", "swf": "1"}},
        }
        ctx = {
            "exp_info": exp_info,
            "segment_name": "CRM purchases",
            "segment": exp_info["segments"]["CRM purchases"],
            "segment_hash": "hash",
            "users_table": "sandbox.exp_users_8018",
            "date_start": pd.Timestamp("2026-09-11", tz="UTC").to_pydatetime(),
            "date_end": pd.Timestamp("2026-09-11", tz="UTC").to_pydatetime(),
        }
        sql = crm_metrics.render_member_ctes_sql(ctx, ExperimentCalculatorConfig(table_prefix="ug_monetization_sloperator_"))
        self.assertTrue(sql.lstrip().startswith("with"))
        self.assertIn("`member_outcomes` as (", sql)
        self.assertIn("`subscription_matches_with_expected` as (", sql)
        self.assertNotIn(";", sql)
        self.assertNotIn("as `members`", sql)  # the final select of the metrics query is cut off


# --------------------------------------------------------------------------- criterion 12
def _section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\s*$", text, re.MULTILINE)
    if match is None:
        raise AssertionError(f"no `## {heading}` section")
    rest = text[match.end():]
    following = re.search(r"^## ", rest, re.MULTILINE)
    return rest[:following.start()] if following else rest


class VersionAndDocsTest(unittest.TestCase):
    def test_package_version(self) -> None:
        text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        versions = re.findall(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
        self.assertEqual(versions, ["0.25.1"])

    def test_agents_monetization_contracts_names_the_rule_and_the_columns(self) -> None:
        section = _section((REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8"), "Monetization Contracts")
        for name in NEW_COLUMNS:
            self.assertIn(name, section)
        self.assertRegex(section.lower(), r"matur")
        self.assertRegex(section.lower(), r"pending")


# --------------------------------------------------------------------------- ruling R3 (F4)
# The split of `expected_revenue` into fact and model, read from the template text. Expectations
# come from the spec: fact for everything except pending clean trials, the model for pending
# clean trials, the same rule per member and in the final select.
ATTRIBUTION_WINDOW = "`sta`.`subscribed_dt` between `eut`.`exp_start_dt` and `eut`.`exp_start_dt` + {attribution_window_seconds}"
CHARGE_WINDOW = "`sta`.`charge_dt` between `sta`.`subscribed_dt` and `sta`.`first_charge_expected_dt` + 86400"
REFUND_WINDOW = "`sta`.`refund_dt` between `sta`.`charge_dt` and `sta`.`charge_dt` + 1209600"
CLEAN_TRIAL = (
    "`sta`.`trial` > 0 and not (toDate(`sta`.`charge_dt`) = toDate(`sta`.`subscribed_dt`))"
    " and `sta`.`is_trial2instant` = 0 and `sta`.`is_web_plan_change` = 0"
    " and `sta`.`is_otp` = 0 and `sta`.`is_access_intro` = 0"
)
PENDING_FLAG = r"(?:`sta`\.)?`is_trial_outcome_pending`"
PENDING_IS_ONE = PENDING_FLAG + r" = 1(?![0-9])"
FACT_PREDICATE = re.escape("not (" + CLEAN_TRIAL + " and ") + PENDING_IS_ONE + r"\)"
MODEL_PREDICATE = r"(?<!not \()" + re.escape(CLEAN_TRIAL + " and ") + PENDING_IS_ONE


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _sum_terms(expression: str) -> list[tuple[str, str]]:
    """(summed value, condition) of every `sumIf(value, condition)` in a normalised expression."""
    terms = []
    for match in re.finditer(r"\bsumIf\(", expression):
        depth, index = 1, match.end()
        while index < len(expression) and depth:
            depth += {"(": 1, ")": -1}.get(expression[index], 0)
            index += 1
        arguments = _split_top_level(expression[match.end():index - 1])
        if len(arguments) == 2:
            terms.append((arguments[0], arguments[1]))
    return terms


def _condition_problems(label: str, condition: str, *, modelled: bool, windows: tuple[str, ...]) -> list[str]:
    problems = []
    for window in windows:
        if window not in condition:
            problems.append(f"{label}: condition lacks `{window}`")
    if len(re.findall(PENDING_FLAG, condition)) != 1:
        problems.append(f"{label}: the pending flag must be tested exactly once")
    if modelled:
        if not re.search(MODEL_PREDICATE, condition) or "not (`sta`.`trial`" in condition:
            problems.append(f"{label}: must be restricted to `<clean trial> and pending = 1`")
    elif not re.search(FACT_PREDICATE, condition):
        problems.append(f"{label}: must exclude `not (<clean trial> and pending = 1)`")
    return problems


def _split_problems(sql: str) -> list[str]:
    """Every way the template breaks the fact / model split of ruling R3; empty when it holds."""
    text = _strip_comments(sql)
    try:
        items = _final_select_items(text)
    except AssertionError as error:
        return [f"final select cannot be read: {error}"]
    problems = []
    for alias in ("expected_revenue", PENDING_SUM):
        if alias not in items:
            problems.append(f"final select has no `{alias}`")
    if problems:
        return problems

    expression = _normalise(items["expected_revenue"])
    expression = expression[: -len(" as `expected_revenue`")]
    cte_block = _normalise(text[: text.rfind(FINAL_SELECT_MARKER)])
    if expression not in cte_block:
        problems.append("(i) the per-member CTE does not contain the final `expected_revenue` expression")

    fact_revenue, fact_refund, modelled, other = [], [], [], []
    for value, condition in _sum_terms(expression):
        if value == "`sta`.`revenue`":
            fact_revenue.append(condition)
        elif value == "`sta`.`refund_revenue`":
            fact_refund.append(condition)
        elif "expected_trial_net_price" in value and "expected_trial_conversion" in value:
            modelled.append(condition)
        else:
            other.append(value)
    if [len(fact_revenue), len(fact_refund), len(modelled), len(other)] != [1, 1, 1, 0]:
        problems.append(
            "(ii) `expected_revenue` must be one fact revenue term, one fact refund term and one modelled term; "
            f"got {len(fact_revenue)}, {len(fact_refund)}, {len(modelled)} and {len(other)} other"
        )
    for condition in fact_revenue:
        problems += _condition_problems(
            "(ii) fact revenue term", condition, modelled=False, windows=(ATTRIBUTION_WINDOW, CHARGE_WINDOW),
        )
    for condition in fact_refund:
        problems += _condition_problems(
            "(ii) fact refund term", condition, modelled=False, windows=(ATTRIBUTION_WINDOW, CHARGE_WINDOW, REFUND_WINDOW),
        )
    for condition in modelled:
        problems += _condition_problems("(ii) modelled term", condition, modelled=True, windows=(ATTRIBUTION_WINDOW,))

    variance_terms = _sum_terms(_normalise(items[PENDING_SUM]))
    if len(variance_terms) != 1:
        problems.append(f"(ii) `{PENDING_SUM}` must be one conditional sum, got {len(variance_terms)}")
    for value, condition in variance_terms:
        if "expected_trial_net_price" not in value or "expected_trial_conversion" not in value:
            problems.append(f"(ii) `{PENDING_SUM}` does not sum price and conversion")
        problems += _condition_problems(f"(ii) `{PENDING_SUM}`", condition, modelled=True, windows=(ATTRIBUTION_WINDOW,))
    return problems


def _pending_tests(text: str) -> list[re.Match]:
    return list(re.finditer(PENDING_IS_ONE, text))


class SqlSplitTest(unittest.TestCase):
    def test_per_member_expression_equals_the_final_expected_revenue(self) -> None:
        problems = [problem for problem in _split_problems(_sql()) if not problem.startswith("(ii)")]
        self.assertEqual(problems, [])

    def test_pending_predicate_polarity_in_every_term(self) -> None:
        problems = [problem for problem in _split_problems(_sql()) if not problem.startswith("(i) ")]
        self.assertEqual(problems, [])

    def test_the_split_is_written_seven_times(self) -> None:
        # three terms per member, three in the final select, one in the pending variance sum
        self.assertGreaterEqual(len(_pending_tests(_strip_comments(_sql()))), 7)
