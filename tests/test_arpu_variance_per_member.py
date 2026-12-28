"""Acceptance tests: `arpu_var` is the variance over members of each member's net revenue.

Written from the specification before the implementation. No ClickHouse is used: the per-member CTE
and the final-select columns under test are taken from `monetization_metrics.sql` and executed in an
in-memory SQLite, with the few ClickHouse functions they need registered as Python functions.
"""
from __future__ import annotations

import math
import re
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(REPO_ROOT / "tests"), str(REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from test_expected_arpu_variance import (  # noqa: E402
    RENDER_PARAMS, _final_select_items, _final_select_tail, _strip_comments,
)
from ug_experiment_calculator.metrics import calc_cumulative_aggregates  # noqa: E402

SQL_PATH = REPO_ROOT / "ug_experiment_calculator" / "queries" / "monetization_metrics.sql"
MEMBER_CTE = "expected_revenue_per_user"
OUTPUTS = ("dt", "variation", "members", "revenue", "expected_arpu_user_var", "arpu_var")
JOINED_CTES = ("subscriptions_per_user", "intros_per_user", "plan_changes_per_user", "charges_per_user")

DAY = 86400
START = 20000 * DAY
WINDOW = RENDER_PARAMS["attribution_window_seconds"]
PURCHASE = {  # an instant purchase that counts, at the start of the member's window
    "subscription_id": 1, "product_id": 1, "user_id": 0, "exp_unified_id": 0, "subscribed_dt": START, "charge_dt": START,
    "first_charge_expected_dt": START, "refund_dt": 0, "revenue": 10.0, "refund_revenue": 0.0, "trial": 0,
    "is_trial2instant": 0, "is_web_plan_change": 0, "is_otp": 0, "is_access_intro": 0,
    "is_trial_outcome_pending": 0, "expected_trial_net_price": 0.0, "expected_trial_conversion": 0.0,
}


# --------------------------------------------------------------------------- ClickHouse stand-ins
class _SumIf:
    def __init__(self):
        self.values = []

    def step(self, value, condition):
        if condition and value is not None:
            self.values.append(value)

    def finalize(self):
        return math.fsum(self.values) if self.values else None  # NULL, as for a Nullable column


class _VarSamp:
    undefined = math.inf  # result for fewer than two values; SQLite cannot hold NaN

    def __init__(self):
        self.values = []

    def step(self, value):
        if value is not None:
            self.values.append(value)

    def finalize(self):
        return float(np.var(self.values, ddof=1)) if len(self.values) > 1 else self.undefined


class _UniqExact:
    def __init__(self):
        self.values = set()

    def step(self, value):
        self.values.add(value)

    def finalize(self):
        return len(self.values)


class _Any:
    def __init__(self):
        self.value = None

    def step(self, value):
        self.value = value if self.value is None else self.value

    def finalize(self):
        return self.value


def _cte(sql: str, name: str) -> str:
    match = re.search(rf"^    `{name}` as \(\n.*?^    \)", sql, re.MULTILINE | re.DOTALL)
    if match is None:
        raise AssertionError(f"no CTE `{name}`")
    return match.group(0)


def _create(connection, table: str, rows: list[dict], columns) -> None:
    connection.execute(f"create table {table} ({', '.join(columns)})")
    connection.executemany(
        f"insert into {table} values ({', '.join('?' * len(columns))})", [[row[name] for name in columns] for row in rows],
    )


def _run(members: list[dict], purchases: list[dict], *, client: str = "UG_WEB") -> pd.DataFrame:
    """Daily output rows. A member is {id, variation, start, payment_account_id}, a purchase
    {member, ...overrides of PURCHASE}; for UG_CRM the recipient of a purchase is chosen by the SQL."""
    sql = _strip_comments(SQL_PATH.read_text(encoding="utf-8")).format(**{**RENDER_PARAMS, "client_sql": f"'{client}'"})
    connection = sqlite3.connect(":memory:")
    for name, count, aggregate in (("sumIf", 2, _SumIf), ("varSamp", 1, _VarSamp), ("uniqExact", 1, _UniqExact), ("any", 1, _Any)):
        connection.create_aggregate(name, count, aggregate)
    connection.create_function("toDate", 1, lambda value: None if value is None else value // DAY)
    connection.create_function("toFloat64", 1, lambda value: None if value is None else float(value))
    connection.create_function("toInt64", 1, lambda value: value)
    connection.create_function("ifNotFinite", 2, lambda value, other: other if value is not None and math.isinf(value) else value)

    users = [{"unified_id": row["id"], "variation": row.get("variation", 1), "exp_start_dt": row.get("start", START),
              "payment_account_id": row.get("payment_account_id", 0)} for row in members]
    _create(connection, "exp_users", users, ("unified_id", "variation", "exp_start_dt", "payment_account_id"))
    rows = [{**PURCHASE, "subscription_id": index, "exp_unified_id": row["member"],
             **{key: value for key, value in row.items() if key != "member"}} for index, row in enumerate(purchases, 1)]
    _create(connection, "subscription_matches_all", rows, tuple(PURCHASE))
    for name in JOINED_CTES:
        connection.execute(f"create table {name} (dt, variation)")

    ctes = [_cte(sql, "exp_user_starts"), _cte(sql, "subscription_matches").replace("* except (`match_rank`)", "*"),
            "`subscription_matches_with_expected` as (select * from `subscription_matches`)", _cte(sql, MEMBER_CTE)]
    items = _final_select_items(sql)
    tail = _final_select_tail(sql)
    query = "with " + ",\n".join(ctes) + "\nselect " + ",\n".join(items[name] for name in OUTPUTS) + tail[tail.find("\nfrom\n"):]
    result = pd.DataFrame(connection.execute(query).fetchall(), columns=list(OUTPUTS))
    connection.close()
    return result


class _Case(unittest.TestCase):
    def check(self, members, purchases, amounts, **kwargs) -> pd.Series:
        """One day, one variation: `amounts` is the expected net revenue of every member."""
        result = _run(members, purchases, **kwargs)
        self.assertEqual(len(result), 1)
        row = result.iloc[0]
        self.assertEqual(row["members"], len(amounts))
        self.assertAlmostEqual(row["revenue"], sum(amounts), places=9, msg="revenue")
        self.assertAlmostEqual(row["arpu_var"], np.var(amounts, ddof=1), places=9, msg="arpu_var")
        return row


# --------------------------------------------------------------------------- changed behaviour
class PerMemberVarianceTest(_Case):
    def test_two_purchases_of_one_member_are_one_amount(self) -> None:
        row = self.check([{"id": 1}, {"id": 2}, {"id": 3}], [{"member": 1}, {"member": 1}], [20, 0, 0])
        self.assertAlmostEqual(row["arpu_var"], 133.33, places=2)
        self.assertAlmostEqual(row["arpu_var"], row["expected_arpu_user_var"], places=9)  # no pending trial

    def test_purchase_outside_the_window_adds_no_observation(self) -> None:
        self.check([{"id": 1}, {"id": 2}], [{"member": 1}, {"member": 1, "subscribed_dt": START - 1}], [10, 0])

    def test_one_time_purchase_and_its_refund_count(self) -> None:
        self.check([{"id": 1}, {"id": 2}, {"id": 3}], [
            {"member": 1, "is_otp": 1, "revenue": 30.0},
            {"member": 2, "is_otp": 1, "revenue": 8.0, "refund_dt": START + DAY, "refund_revenue": 8.0},
        ], [30, 0, 0])

    def test_member_with_several_rows_is_one_amount(self) -> None:  # F1
        self.check([{"id": 1, "payment_account_id": 7}, {"id": 1, "payment_account_id": 8}, {"id": 2}], [{"member": 1}], [20, 0])

    def test_refund_larger_than_the_charge_stays_negative(self) -> None:  # F2
        self.check([{"id": 1}, {"id": 2}], [
            {"member": 1, "refund_dt": START + DAY, "refund_revenue": 25.0}, {"member": 1, "revenue": 2.0}, {"member": 2, "revenue": 5.0},
        ], [-13, 5])

    def test_missing_amounts_count_as_zero(self) -> None:  # F3
        self.check([{"id": 1}, {"id": 2}, {"id": 3}], [
            {"member": 1, "revenue": None},
            {"member": 2, "refund_dt": START + DAY, "refund_revenue": None},
            {"member": 3, "revenue": 4.0}, {"member": 3, "revenue": None},
        ], [0, 10, 4])

    def test_crm_purchase_belongs_to_one_recipient(self) -> None:  # F5
        # CRM recipients have negative ids; subscription 5 matches both, user 12 is its own user.
        shared = {"subscription_id": 5, "user_id": 12}
        self.check([{"id": -11}, {"id": -12}, {"id": -13}], [
            {"member": -11, **shared}, {"member": -12, **shared}, {"member": -12, "user_id": 12, "revenue": 3.0},
        ], [0, 13, 0], client="UG_CRM")

    def test_pooled_daily_variances_equal_the_variance_over_all_members(self) -> None:  # criterion 6, F4
        # variation -> day -> revenue of every purchase of every member; variation 2 has no day 1
        plan = {1: {0: [[10, 10], [], []], 1: [[7]], 2: [[], [5, 1, 30], [2]]}, 2: {0: [[4]], 2: [[], [9, 9]]}}
        members, purchases = [], []
        for variation, days in plan.items():
            for day, baskets in days.items():
                for basket in baskets:
                    start = START + day * DAY
                    members.append({"id": len(members) + 1, "variation": variation, "start": start})
                    times = dict.fromkeys(("subscribed_dt", "charge_dt", "first_charge_expected_dt"), start)
                    purchases += [{"member": len(members), "revenue": float(revenue), **times} for revenue in basket]
        daily = _run(members, purchases)
        daily["dt"] = pd.to_datetime(daily["dt"], unit="D")
        pooled = calc_cumulative_aggregates(daily).set_index(["variation", "dt"])["arpu_var"]
        for variation, days in plan.items():
            for last in range(3):
                amounts = [sum(basket) for day, baskets in days.items() if day <= last for basket in baskets]
                expected = np.var(amounts, ddof=1) if len(amounts) > 1 else 0.0
                actual = pooled[(variation, f"{pd.Timestamp(START + last * DAY, unit='s'):%Y-%m-%d}")]
                self.assertAlmostEqual(actual, expected, places=9, msg=f"variation {variation}, day {last}")


# --------------------------------------------------------------------------- behaviour that must hold before and after
class UnchangedRulesTest(_Case):
    def test_window_boundaries(self) -> None:
        charge_limit = START + 5 * DAY + 86400
        late_expected = {"first_charge_expected_dt": START + 5 * DAY}
        refunded = {"refund_revenue": 4.0}
        cases = {
            "last second of attribution": ({"subscribed_dt": START + WINDOW, "charge_dt": START + WINDOW, "first_charge_expected_dt": START + WINDOW}, 10),
            "after attribution": ({"subscribed_dt": START + WINDOW + 1, "charge_dt": START + WINDOW + 1, "first_charge_expected_dt": START + WINDOW + 1}, 0),
            "last second of charge": ({**late_expected, "charge_dt": charge_limit}, 10),
            "late charge": ({**late_expected, "charge_dt": charge_limit + 1}, 0),
            "refund of a late charge": ({**late_expected, **refunded, "charge_dt": charge_limit + 1, "refund_dt": charge_limit + DAY}, 0),
            "refund without a charge": ({**refunded, "charge_dt": 0, "refund_dt": START + DAY}, 0),  # F2
            "refund on day 14": ({**refunded, "refund_dt": START + 14 * DAY}, 6),
            "refund after day 14": ({**refunded, "refund_dt": START + 14 * DAY + 1}, 10),  # F2
        }
        for name, (purchase, amount) in cases.items():
            with self.subTest(name):
                self.check([{"id": 1}, {"id": 2}], [{"member": 1, **purchase}], [amount, 0])

    def test_pending_trial_counts_by_fact_not_by_model(self) -> None:
        trial = {"trial": 7, "charge_dt": START + 3 * DAY, "first_charge_expected_dt": START + 7 * DAY, "is_trial_outcome_pending": 1,
                 "expected_trial_net_price": 40.0, "expected_trial_conversion": 0.5}
        row = self.check([{"id": 1}, {"id": 2}], [{"member": 1, **trial}], [10, 0])
        self.assertAlmostEqual(row["expected_arpu_user_var"], 200.0, places=9)

    def test_one_member_or_no_revenue_gives_zero(self) -> None:
        for undefined in (math.inf, None):
            with self.subTest(undefined=undefined), mock.patch.object(_VarSamp, "undefined", undefined):
                self.assertEqual(_run([{"id": 1}], [{"member": 1}])["arpu_var"].tolist(), [0.0])
        self.check([{"id": 1}, {"id": 2}], [], [0, 0])


if __name__ == "__main__":
    unittest.main()
