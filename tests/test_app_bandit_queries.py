"""App (aix) bandit clients, bandit query rendering and the app cohort / funnel dispatch.

Pure tests: no ClickHouse. Templates are rendered from the package's queries
directory; the cohort and funnel functions run with their ClickHouse calls
patched. Case ids (C*, E*) refer to the calc-bandit-clients test cases.
"""

import copy
import datetime
import re
import unittest
from unittest import mock

import pandas as pd

import ug_experiment_calculator.repository as repo
from ug_experiment_calculator.config import ExperimentCalculatorConfig


IOS = "UGT_IOS BANDIT"
ANDROID = "UGT_ANDROID BANDIT"
WEB = "UG_WEB BANDIT"
SOURCE_BY_CLIENT = {IOS: "UGT_IOS", ANDROID: "UGT_ANDROID", WEB: "UG_WEB"}
OTHER_PLATFORM = {IOS: "'UGT_ANDROID'", ANDROID: "'UGT_IOS'"}

ENTRY_EVENT = "Bandit Experiment User Participate"
AIX_SQL = "'ug_app_ios_sale_banner'"
START_TS = int(datetime.datetime(2026, 10, 16, tzinfo=datetime.timezone.utc).timestamp())
END_TS = int(datetime.datetime(2026, 11, 2, 23, 59, 59, tzinfo=datetime.timezone.utc).timestamp())
ARM_VARIATION_SQL = "multiIf(arm = 'control', 1, 2)"

QUERY_NAMES = (
    "bandit_experiment_window",
    "bandit_arm_discovery",
    "bandit_admin_wrapper_candidates",
    "exp_raw_data_bandit",
    "bandit_funnel_metrics",
)

RAW_DATA_COLUMNS = [
    "unified_id", "arm", "variation", "is_arm_switcher", "exp_start_dt", "rights", "user_id",
    "payment_account_id", "country", "auth", "app_unified_id", "has_app", "subscription_unified_ids",
    "os", "browser", "frontend_release_version", "backend_release_version", "web_version", "platform",
    "type", "is_new", "connection", "device_manufacturer",
]
FUNNEL_COLUMNS = [
    "dt", "variation", "participants", "banner_view_user_cnt", "banner_click_user_cnt",
    "banner_close_user_cnt", "plans_view_user_cnt", "checkout_view_user_cnt", "purchase_success_user_cnt",
]
WEB_FUNNEL_EVENTS = (
    "'Permanent Banner View'", "'Permanent Banner Click'", "'Permanent Banner Close'",
    "'Landing Plans View'", "'Landing Checkout View'", "'PURCHASE_SUCCESS'",
)
# Tokens no app render may contain (AC3, ruling R3: source columns, not bare output names).
APP_FORBIDDEN = (
    "ug_rt_events_web", "is_bot", "extractURLParameter", "`urea`.`url`", "`urea`.`browser`",
    "`urea`.`frontend_release_version`", "`urea`.`backend_release_version`", "`urew`",
    "'UG_IOS'", "'UG_ANDROID'", "'UG_WEB'",
)


def fixture_params(name: str, client: str) -> dict:
    """Fixture P: the params each existing web caller passes, per template."""
    window = {"exp_start_ts": START_TS, "exp_end_ts": END_TS}
    if name == "bandit_experiment_window":
        return {"events_start_date": "2026-10-01", "entry_event": ENTRY_EVENT, "aix_experiment_id_sql": AIX_SQL}
    if name in ("bandit_arm_discovery", "bandit_admin_wrapper_candidates"):
        return {"entry_event": ENTRY_EVENT, "aix_experiment_id_sql": AIX_SQL} | window
    if name == "exp_raw_data_bandit":
        return {
            "where_sql": "1",
            "having_sql": "1",
            "date_filter": "2026-10-16",
            "client": SOURCE_BY_CLIENT[client],
            "aix_experiment_id_sql": AIX_SQL,
            "arm_variation_sql": ARM_VARIATION_SQL,
        } | window
    if name == "bandit_funnel_metrics":
        return {
            "exp_users_table": "exp_users_ug_app_ios_sale_banner",
            "client_sql": f"'{client}'",
            "segment_sql": "'Total'",
            "segment_hash_sql": "''",
            "aix_experiment_id_sql": AIX_SQL,
            "arm_variation_sql": ARM_VARIATION_SQL,
        } | window
    raise AssertionError(name)


def render(name: str, client: str, params: dict | None = None) -> str:
    return repo.render_bandit_query(name, client, fixture_params(name, client) if params is None else params)


def select_columns(sql: str) -> list[str]:
    """Output column names of the top-level select of a raw-data template."""
    block = sql.split("\nselect\n", 1)[1].split("\nfrom (", 1)[0]
    first = block.strip().splitlines()[0].strip().rstrip(",")
    names = [first.split(".")[-1].strip("`")] if " as " not in first.lower() else []
    return names + re.findall(r"\b(?:as|AS) `(\w+)`", block)


def exp_info(slug: str, client: str) -> dict:
    return {
        "id": slug,
        "aix_experiment_id": slug,
        "base_id": 1000017,
        "output_exp_id": 1000017,
        "storage_id": slug,
        "exp_launch_id": slug,
        "experiment_event_start": ENTRY_EVENT,
        "is_bandit": True,
        "clients_list": [client],
        "segments": {"Total": {"pro_rights": "All"}},
        "date_start": START_TS,
        "date_end": END_TS,
    }


class AppBanditClientLabelTests(unittest.TestCase):
    def test_c1_labels_and_base_clients(self) -> None:
        self.assertEqual(
            [repo.base_client_for_calculation(c) for c in (IOS, ANDROID, WEB)],
            ["UGT_IOS", "UGT_ANDROID", "UG_WEB"],
        )
        self.assertEqual(
            [repo.is_bandit_client(c) for c in (IOS, ANDROID, WEB, "UGT_IOS")]
            + [repo.is_app_bandit_client(c) for c in (IOS, ANDROID, WEB)]
            + [repo.source_client_for_calculation(ANDROID)],
            [True, True, True, False, True, True, False, "UGT_ANDROID"],
        )
        self.assertEqual(repo.BANDIT_CLIENTS, frozenset({IOS, ANDROID, WEB}))
        self.assertEqual(repo.APP_BANDIT_BASE_CLIENTS, {IOS: "UGT_IOS", ANDROID: "UGT_ANDROID"})
        self.assertEqual(repo.UG_WEB_CALCULATION_CLIENTS, {"UG_WEB DESKTOP", "UG_WEB MOBWEB", WEB})

    def test_c2_raw_data_query_name(self) -> None:
        self.assertEqual(
            [
                repo.exp_raw_data_query_name(IOS, {}),
                repo.exp_raw_data_query_name(ANDROID, {}, insert=True),
                repo.exp_raw_data_query_name(WEB, {}),
                repo.exp_raw_data_query_name("UGT_IOS", {}),
            ],
            ["exp_raw_data_bandit_app", "exp_raw_data_bandit_app", "exp_raw_data_bandit", "exp_raw_data_app"],
        )

    def test_e5_near_miss_labels_are_not_bandit_clients(self) -> None:
        near_misses = (None, "ugt_ios bandit", "UGT_IOS BANDIT ", "UG_APP BANDIT")
        self.assertEqual(
            [repo.is_bandit_client(c) or repo.is_app_bandit_client(c) for c in near_misses],
            [False, False, False, False],
        )
        self.assertEqual(repo.base_client_for_calculation("UG_IOS"), "UG_IOS")


class RenderBanditQueryTests(unittest.TestCase):
    def test_c3_window_reads_own_platform_only(self) -> None:
        ios_sql = render("bandit_experiment_window", IOS)
        android_sql = render("bandit_experiment_window", ANDROID)
        self.assertIn("`default`.`ug_rt_events_app`", ios_sql)
        self.assertIn("`urea`.`source` = 'UGT_IOS'", ios_sql)
        self.assertIn("`urea`.`source` = 'UGT_ANDROID'", android_sql)
        self.assertEqual(
            [t for t in ("'UGT_ANDROID'", "'UG_IOS'", "'UG_ANDROID'", "'UG_WEB'", "ug_rt_events_web") if t in ios_sql]
            + [t for t in ("'UGT_IOS'", "ug_rt_events_web") if t in android_sql],
            [],
        )

    def test_c4_all_app_renders_read_app_table_without_web_columns(self) -> None:
        for client in (IOS, ANDROID):
            for name in QUERY_NAMES:
                with self.subTest(client=client, name=name):
                    sql = render(name, client)
                    problems = [t for t in APP_FORBIDDEN + (OTHER_PLATFORM[client],) if t in sql]
                    problems += ["no app table"] if "ug_rt_events_app" not in sql else []
                    problems += ["no own platform"] if f"'{SOURCE_BY_CLIENT[client]}'" not in sql else []
                    problems += re.findall(r"\{\w+\}", sql)
                    self.assertEqual(problems, [])

    def test_c5_web_renders_are_byte_identical(self) -> None:
        self.assertEqual(repo.BANDIT_QUERY_NAMES, QUERY_NAMES)
        for name in QUERY_NAMES:
            with self.subTest(name=name):
                params = fixture_params(name, WEB)
                self.assertEqual(repo.render_bandit_query(name, WEB, params), repo.get_query(name, params=params))

    def test_c6_app_cohort_has_web_exp_users_schema(self) -> None:
        app_sql = render("exp_raw_data_bandit", ANDROID)
        web_sql = render("exp_raw_data_bandit", WEB)
        self.assertIn("`urea`.`source` = 'UGT_ANDROID'", app_sql)
        self.assertEqual((select_columns(app_sql), select_columns(web_sql)), (RAW_DATA_COLUMNS, RAW_DATA_COLUMNS))
        self.assertTrue(
            re.search(r"where\s+\(1\)\s+\) as `urea`", app_sql)
            and re.search(r"having\s+\(1\)\s+and\s+`variation` > 0", app_sql)
            and re.search(r"group by\s+`unified_id`\s+having", app_sql)
        )

    def test_c7_app_funnel_counts_sale_banner_events(self) -> None:
        sql = render("bandit_funnel_metrics", IOS)
        web_sql = render("bandit_funnel_metrics", WEB)
        self.assertTrue(all(t in sql for t in ("'Sale Banner View'", "'Sale Banner Click'", "`urea`.`source` = 'UGT_IOS'", AIX_SQL)))
        final_select = sql.rsplit("\nselect\n", 1)[1].split("\nfrom\n", 1)[0]
        self.assertEqual(re.findall(r" as `(\w+)`", final_select), FUNNEL_COLUMNS)
        zero_steps = ("banner_close", "plans_view", "checkout_view", "purchase_success")
        self.assertEqual(
            [s for s in zero_steps if f"toUInt64(0) as `{s}_user_cnt_raw`" not in sql.split("`step_counts` as (", 1)[1].split("),", 1)[0]]
            + [e for e in WEB_FUNNEL_EVENTS if e in sql or e not in web_sql],
            [],
        )

    def test_c8_app_admin_candidates_match_web_shape(self) -> None:
        sql = render("bandit_admin_wrapper_candidates", IOS)
        web_sql = render("bandit_admin_wrapper_candidates", WEB)
        self.assertIn("`urea`.`experiments.id`", sql)
        self.assertIn("`urea`.`experiments.variation`", sql)
        final_select = sql.rsplit("\nselect\n", 1)[1]
        self.assertEqual(
            re.findall(r" as `(\w+)`", final_select.split("\nfrom\n", 1)[0]),
            ["admin_exp_id", "covered_users", "coverage_share", "holdout_share", "variations_cnt"],
        )
        # Ruling R18 supersedes "app having equals web having": the thresholds and the
        # ordering stay, but variations_cnt is counted on activations (see E13).
        having = "`variations_cnt` >= 2\nand\n    `coverage_share` >= 0.5\norder by\n    `holdout_share` asc"
        self.assertTrue(having in sql.split("\nhaving\n", 1)[1] and having in web_sql.split("\nhaving\n", 1)[1])

    def test_e13_wrapper_variations_counted_on_activations(self) -> None:
        # Ruling R18: per platform a clean holdout has no participants (iOS 8129: every
        # participant in variation 2), so a 2-variation wrapper must not be dropped by a
        # variation count taken among participants. variations_cnt comes from the admin
        # experiment's own 'App Experiment Start' events (item_id = admin id, same window
        # and source), restricted to admin ids seen on participants.
        sql = render("bandit_admin_wrapper_candidates", IOS)
        activation = sql.split("`activation_events` as (", 1)[1].split("\n    ),", 1)[0]
        final_select = sql.rsplit("\nselect\n", 1)[1].split("\nfrom\n", 1)[0]
        required = (
            "`urea`.`event` = 'App Experiment Start'",
            "`urea`.`source` = 'UGT_IOS'",
            "`urea`.`date` between toDate(`exp_window_start_dt`) and toDate(`exp_window_end_dt`)",
            "`urea`.`datetime` between `exp_window_start_dt` and `exp_window_end_dt`",
            "indexOf(arrayMap(x -> toUInt64(x), `urea`.`experiments.id`), toUInt64OrZero(toString(`urea`.`item_id`)))",
            "toUInt64OrZero(toString(`urea`.`item_id`)) in (",
            "`exploded` as `exd`",
        )
        self.assertEqual([r for r in required if r not in activation], [])
        self.assertIn("max(`avr`.`activation_variations_cnt`) as `variations_cnt`", final_select)
        self.assertNotIn("uniqExact(`exd`.`admin_variation`)", sql)

    def test_e1_unknown_query_name(self) -> None:
        for name in ("bandit_unknown", "exp_raw_data_app"):
            with self.subTest(name=name), mock.patch.object(repo, "get_query") as get_query:
                with self.assertRaisesRegex(ValueError, re.escape(f"Unknown bandit query {name!r}")):
                    repo.render_bandit_query(name, IOS, {})
                get_query.assert_not_called()

    def test_e2_non_bandit_client(self) -> None:
        params = fixture_params("bandit_experiment_window", IOS)
        for client in ("UGT_IOS", "", "UG_WEB"):
            with self.subTest(client=client):
                with self.assertRaisesRegex(ValueError, re.escape(f"{client!r} is not a bandit client")):
                    repo.render_bandit_query("bandit_experiment_window", client, params)

    def test_e3_missing_param_raises_key_error(self) -> None:
        params = fixture_params("bandit_experiment_window", ANDROID)
        del params["aix_experiment_id_sql"]
        with self.assertRaisesRegex(KeyError, "aix_experiment_id_sql"):
            repo.render_bandit_query("bandit_experiment_window", ANDROID, params)

    def test_e4_params_not_mutated_and_renders_independent(self) -> None:
        params = fixture_params("bandit_experiment_window", IOS)
        original = copy.deepcopy(params)
        first = repo.render_bandit_query("bandit_experiment_window", IOS, params)
        second = repo.render_bandit_query("bandit_experiment_window", IOS, params)
        android = repo.render_bandit_query("bandit_experiment_window", ANDROID, params)
        self.assertEqual((first, params), (second, original))
        self.assertTrue("'UGT_ANDROID'" in android and "'UGT_IOS'" not in android)

    def test_e9_caller_source_sql_is_overridden(self) -> None:
        # Ruling R10: source_sql always comes from the client; the caller's dict is untouched.
        params = fixture_params("bandit_experiment_window", IOS) | {"source_sql": "'UG_WEB'"}
        sql = repo.render_bandit_query("bandit_experiment_window", IOS, params)
        self.assertEqual(("`urea`.`source` = 'UGT_IOS'" in sql, params["source_sql"]), (True, "'UG_WEB'"))

    def test_e10_sale_banner_events_feed_their_own_columns(self) -> None:
        # Verifier finding: reconciliation needs banner_click_user_cnt to be the click count.
        sql = render("bandit_funnel_metrics", ANDROID)
        expected = (
            "uniqExactIf(`ust`.`step_unified_id`, `ust`.`event_name` = 'Sale Banner View') as `banner_view_user_cnt_raw`",
            "uniqExactIf(`ust`.`step_unified_id`, `ust`.`event_name` = 'Sale Banner Click') as `banner_click_user_cnt_raw`",
        )
        self.assertEqual([e for e in expected if e not in sql], [])

    def test_e11_app_templates_keep_web_date_bound(self) -> None:
        # Ruling R11: every app template bounds `date` exactly as its web twin does.
        missing = []
        for name in QUERY_NAMES:
            web_bounds = re.findall(r"`urew`\.`date` [^\n]+", render(name, WEB))
            app_sql = render(name, IOS)
            missing += [(name, "no web bound")] if not web_bounds else []
            missing += [(name, b) for b in web_bounds if b.replace("`urew`", "`urea`") not in app_sql]
        self.assertEqual(missing, [])

    def test_e12_payment_account_id_from_app_events(self) -> None:
        sql = render("exp_raw_data_bandit", IOS)
        self.assertIn("argMin(`urea`.`payment_account_id`, `urea`.`datetime`) AS `payment_account_id`", sql)

    def test_e6_app_cohort_constant_columns(self) -> None:
        sql = render("exp_raw_data_bandit", IOS)
        expected = (
            "toUInt8OrZero(toString(argMin(`urea`.`auth`, `urea`.`datetime`))) AS `auth`",
            "toInt64(0) AS `app_unified_id`",
            "toUInt8(1) AS `has_app`",
            "'' AS `browser`",
            "cast([], 'Array(UInt32)') AS `frontend_release_version`",
            "cast([], 'Array(UInt32)') AS `backend_release_version`",
        )
        self.assertEqual([e for e in expected if e not in sql], [])
        self.assertNotIn("argMin(`urea`.`auth`, `urea`.`datetime`) AS `auth`", sql)


class AppCohortAndFunnelDispatchTests(unittest.TestCase):
    """C9, C10, E7, E8: the existing cohort and funnel functions with ClickHouse patched."""

    def setUp(self) -> None:
        self.cfg = ExperimentCalculatorConfig()
        self.info = exp_info("ug_app_ios_sale_banner", IOS)
        self.table = self.cfg.full_table("exp_users_ug_app_ios_sale_banner")
        patches = {
            "execute_sql": mock.patch.object(repo, "execute_sql", return_value=pd.DataFrame([[0]])),
            "execute_sql_modify": mock.patch.object(repo, "execute_sql_modify"),
            "delete_segment": mock.patch.object(repo, "_delete_exp_users_segment"),
            "sync": mock.patch.object(repo, "_sync_table_replicas"),
            "ensure_arms": mock.patch(
                "ug_experiment_calculator.bandit.ensure_bandit_arms", return_value={"control": 1, "arm_b": 2}
            ),
        }
        self.mocks = {key: patcher.start() for key, patcher in patches.items()}
        for patcher in patches.values():
            self.addCleanup(patcher.stop)

    def _create(self) -> str:
        return repo._create_bandit_experiment_users_table(
            self.info, IOS, "Total", {"pro_rights": "All"}, config=self.cfg
        )

    def _modify_sql(self) -> list[str]:
        return [c.args[0] for c in self.mocks["execute_sql_modify"].call_args_list]

    def test_c9_app_cohort_reads_app_table(self) -> None:
        self.assertEqual(self._create(), self.table)
        self.mocks["ensure_arms"].assert_called_once_with(self.info, config=self.cfg)
        insert_sql = self._modify_sql()[-1]
        self.assertTrue(
            "ug_rt_events_app" in insert_sql
            and "`urea`.`source` = 'UGT_IOS'" in insert_sql
            and "ug_rt_events_web" not in insert_sql
        )

    def test_c10_app_funnel_query(self) -> None:
        info = exp_info("ug_app_android_sale_banner", ANDROID)
        frame = pd.DataFrame(
            {
                "dt": ["2026-10-20", "2026-10-20"],
                "variation": [1, 2],
                "participants": [100, 120],
                "banner_view_user_cnt": [40, 50],
                "banner_click_user_cnt": [5, 9],
                "banner_close_user_cnt": [0, 0],
                "plans_view_user_cnt": [0, 0],
                "checkout_view_user_cnt": [0, 0],
                "purchase_success_user_cnt": [0, 0],
            }
        )
        self.mocks["execute_sql"].return_value = frame
        with mock.patch(
            "ug_experiment_calculator.bandit.get_bandit_arm_variation_map", return_value={"control": 1, "arm_b": 2}
        ):
            result = repo.get_bandit_funnel_metrics(
                info, "exp_users_ug_app_android_sale_banner", ANDROID, "Total", config=self.cfg
            )
        sql = self.mocks["execute_sql"].call_args.args[0]
        self.assertTrue(all(t in sql for t in ("'Sale Banner Click'", "'UGT_ANDROID'", "ug_rt_events_app")))
        pd.testing.assert_frame_equal(result, frame)

    def test_e7_cohort_error_propagates(self) -> None:
        self.mocks["execute_sql"].return_value = pd.DataFrame([[1]])
        self.mocks["execute_sql_modify"].side_effect = RuntimeError("Code: 47. Unknown identifier")
        with self.assertRaisesRegex(RuntimeError, "Code: 47. Unknown identifier"):
            self._create()
        self.assertEqual(
            [c.args for c in self.mocks["delete_segment"].call_args_list], [(self.table, IOS, "Total")]
        )

    def test_e8_repeated_run_touches_only_own_partition(self) -> None:
        self.assertEqual((self._create(), self._create()), (self.table, self.table))
        self.assertEqual(
            [c.args for c in self.mocks["delete_segment"].call_args_list],
            [(self.table, IOS, "Total"), (self.table, IOS, "Total")],
        )
        self.assertEqual([s for s in self._modify_sql() if WEB in s or s.lstrip().lower().startswith(("delete", "alter"))], [])


if __name__ == "__main__":
    unittest.main()
