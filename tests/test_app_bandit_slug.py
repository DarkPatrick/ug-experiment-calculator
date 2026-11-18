"""Slug -> bandit client routing in bandit.py and the report getter client.

Pure tests: no ClickHouse. Every ClickHouse call is patched inside
`ug_experiment_calculator.bandit` / `bandit_report`. Case ids (C*, E*) refer to
the calc-bandit-slug test cases.
"""

import unittest
from unittest import mock

import pandas as pd

import ug_experiment_calculator.bandit as bandit
import ug_experiment_calculator.bandit_report as bandit_report
import ug_experiment_calculator.repository as repo
from ug_experiment_calculator.config import ExperimentCalculatorConfig


IOS = "UGT_IOS BANDIT"
ANDROID = "UGT_ANDROID BANDIT"
WEB = "UG_WEB BANDIT"
OUTPUT_EXP_ID = -999_999_001
ENTRY_EVENT = "Bandit Experiment User Participate"


def window_frame(arms_cnt: int, users_cnt: int) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "first_event_dt": pd.Timestamp("2026-10-16 00:05:00"),
                "last_event_dt": pd.Timestamp("2026-11-02 23:50:00"),
                "arms_cnt": arms_cnt,
                "users_cnt": users_cnt,
            }
        ]
    )


def arm_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "arm": "control",
                "first_seen_dt": pd.Timestamp("2026-10-19 13:00:00"),
                "last_seen_dt": pd.Timestamp("2026-10-28 09:00:00"),
                "participants_cnt": 70000,
                "arm_switchers_cnt": 0,
            },
            {
                "arm": "arm_a",
                "first_seen_dt": pd.Timestamp("2026-10-19 13:05:00"),
                "last_seen_dt": pd.Timestamp("2026-10-28 09:05:00"),
                "participants_cnt": 63032,
                "arm_switchers_cnt": 0,
            },
        ]
    )


def window_exp_info(slug: str, client: str) -> dict:
    return {
        "id": slug,
        "is_bandit": True,
        "aix_experiment_id": slug,
        "base_id": OUTPUT_EXP_ID,
        "output_exp_id": OUTPUT_EXP_ID,
        "date_start": int(pd.Timestamp("2026-10-16 00:05:00").timestamp()),
        "date_end": int(pd.Timestamp("2026-11-02 23:50:00").timestamp()),
        "clients_list": [client],
    }


class GetBanditExperimentBase(unittest.TestCase):
    """Patches the three ClickHouse touch points of get_bandit_experiment."""

    def setUp(self) -> None:
        self.cfg = ExperimentCalculatorConfig()
        self.execute_sql = mock.Mock(return_value=window_frame(17, 75928))
        self.status = mock.Mock(return_value="closed")
        self.ensure_output = mock.Mock(return_value=OUTPUT_EXP_ID)
        for name, value in (
            ("execute_sql", self.execute_sql),
            ("_get_lifecycle_experiment_status", self.status),
            ("ensure_bandit_output_exp_id", self.ensure_output),
        ):
            patcher = mock.patch.object(bandit, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def window_sql(self) -> str:
        self.assertEqual(self.execute_sql.call_count, 1)
        return self.execute_sql.call_args.args[0]


class BanditClientForSlugTests(unittest.TestCase):
    def test_c1_ios_slugs_route_to_ios_client(self) -> None:
        self.assertEqual(bandit.bandit_client_for_slug("ug_app_ios_sale_banner"), IOS)
        self.assertEqual(bandit.bandit_client_for_slug("ug_app_ios_tour_paywall_stand"), IOS)

    def test_c2_android_slugs_route_to_android_client(self) -> None:
        self.assertEqual(bandit.bandit_client_for_slug("ug_app_android_sale_banner"), ANDROID)
        self.assertEqual(bandit.bandit_client_for_slug("ug_app_android_tour_paywall_stand"), ANDROID)
        self.assertNotIn(ANDROID, {IOS, WEB})

    def test_c3_web_and_mobweb_slugs_stay_web(self) -> None:
        for slug in ("ug_mobweb_bss_ios", "ug_mobweb_bss_android", "ug_seasons_sale_banner_iter_4"):
            with self.subTest(slug=slug):
                self.assertEqual(bandit.bandit_client_for_slug(slug), WEB)

    def test_e1_unknown_app_platform_raises(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            bandit.bandit_client_for_slug("ug_app_web_banner")
        message = str(ctx.exception)
        for part in ("'ug_app_web_banner'", "ug_app_ios_", "ug_app_android_"):
            self.assertIn(part, message)

    def test_e2_prefix_without_trailing_underscore_raises(self) -> None:
        for slug in ("ug_app_ios", "ug_app_"):
            with self.subTest(slug=slug):
                with self.assertRaises(ValueError) as ctx:
                    bandit.bandit_client_for_slug(slug)
                self.assertIn(repr(slug), str(ctx.exception))

    def test_e4_whitespace_stripped_and_prefix_case_sensitive(self) -> None:
        self.assertEqual(bandit.bandit_client_for_slug("  ug_app_ios_sale_banner\n"), IOS)
        self.assertEqual(bandit.bandit_client_for_slug("UG_APP_IOS_sale_banner"), WEB)

    def test_e5_empty_slug_is_web(self) -> None:
        self.assertEqual(bandit.bandit_client_for_slug(""), WEB)

    def test_e9_non_text_slug_raises_naming_it(self) -> None:
        # Added case, ruling R9.
        for value in (None, 8129):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as ctx:
                    bandit.bandit_client_for_slug(value)
                self.assertIn(repr(value), str(ctx.exception))


class GetBanditExperimentTests(GetBanditExperimentBase):
    def test_c4_ios_slug_exp_info_and_window_sql(self) -> None:
        exp_info = bandit.get_bandit_experiment("ug_app_ios_sale_banner", config=self.cfg)
        self.assertEqual(exp_info["clients_list"], [IOS])
        self.assertIs(exp_info["is_bandit"], True)
        self.assertEqual(exp_info["segments"], {"Total": {"pro_rights": "All"}})
        sql = self.window_sql()
        for part in ("ug_rt_events_app", "'UGT_IOS'"):
            self.assertIn(part, sql)
        for part in ("ug_rt_events_web", "'UGT_ANDROID'", "is_bot"):
            self.assertNotIn(part, sql)

    def test_c5_android_slug_exp_info_and_window_sql(self) -> None:
        self.execute_sql.return_value = window_frame(19, 133032)
        exp_info = bandit.get_bandit_experiment("ug_app_android_sale_banner", config=self.cfg)
        self.assertEqual(exp_info["clients_list"], [ANDROID])
        sql = self.window_sql()
        for part in ("ug_rt_events_app", "'UGT_ANDROID'"):
            self.assertIn(part, sql)
        for part in ("'UGT_IOS'", "'UG_ANDROID'", "'UG_IOS'"):
            self.assertNotIn(part, sql)

    def test_c6_web_slug_window_sql_unchanged(self) -> None:
        self.execute_sql.return_value = window_frame(4, 50000)
        exp_info = bandit.get_bandit_experiment("ug_mobweb_bss_ios", config=self.cfg)
        self.assertEqual(exp_info["clients_list"], [WEB])
        expected = repo.get_query(
            "bandit_experiment_window",
            params={
                "events_start_date": self.cfg.bandit_events_start_date.strftime("%Y-%m-%d"),
                "entry_event": ENTRY_EVENT,
                "aix_experiment_id_sql": "'ug_mobweb_bss_ios'",
            },
            config=self.cfg,
        )
        self.assertEqual(self.window_sql(), expected)

    def test_e3_unknown_app_platform_runs_nothing(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            bandit.get_bandit_experiment("ug_app_web_banner", config=self.cfg)
        self.assertIn("'ug_app_web_banner'", str(ctx.exception))
        self.execute_sql.assert_not_called()
        self.status.assert_not_called()
        self.ensure_output.assert_not_called()

    def test_e6_no_participate_events_raises_after_app_window(self) -> None:
        for frame in (window_frame(0, 0), pd.DataFrame(columns=["first_event_dt", "last_event_dt", "arms_cnt", "users_cnt"])):
            with self.subTest(rows=len(frame)):
                self.execute_sql.reset_mock()
                self.execute_sql.return_value = frame
                with self.assertRaises(ValueError) as ctx:
                    bandit.get_bandit_experiment("ug_app_ios_tour_paywall_stand", config=self.cfg)
                self.assertTrue(str(ctx.exception).startswith("No 'Bandit Experiment User Participate' events found"))
                sql = self.window_sql()
                self.assertIn("ug_rt_events_app", sql)
                self.assertIn("'UGT_IOS'", sql)
                # Ruling R8: the no-events error comes before any registry write.
                self.ensure_output.assert_not_called()

    def test_e7_query_error_propagates(self) -> None:
        self.execute_sql.side_effect = RuntimeError("Code: 60. Table does not exist")
        with self.assertRaises(RuntimeError) as ctx:
            bandit.get_bandit_experiment("ug_app_android_sale_banner", config=self.cfg)
        self.assertEqual(str(ctx.exception), "Code: 60. Table does not exist")
        self.assertIn("ug_rt_events_app", self.window_sql())


class DiscoverBanditArmsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = ExperimentCalculatorConfig()
        self.execute_sql = mock.Mock(return_value=arm_frame())
        patcher = mock.patch.object(bandit, "execute_sql", self.execute_sql)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_c7_android_arm_discovery_reads_app_table(self) -> None:
        exp_info = window_exp_info("ug_app_android_sale_banner", ANDROID)
        arms = bandit.discover_bandit_arms(exp_info, config=self.cfg)
        sql = self.execute_sql.call_args.args[0]
        self.assertIn("ug_rt_events_app", sql)
        self.assertIn("'UGT_ANDROID'", sql)
        for part in ("ug_rt_events_web", "is_bot", "extractURLParameter"):
            self.assertNotIn(part, sql)
        self.assertEqual(list(arms["arm"]), ["control", "arm_a"])

    def test_e8_client_derived_from_slug_not_clients_list(self) -> None:
        exp_info = window_exp_info("ug_app_ios_sale_banner", WEB)
        bandit.discover_bandit_arms(exp_info, config=self.cfg)
        bandit.discover_bandit_arms(exp_info, config=self.cfg)
        first_sql, second_sql = (call.args[0] for call in self.execute_sql.call_args_list)
        self.assertIn("'UGT_IOS'", first_sql)
        self.assertNotIn("ug_rt_events_web", first_sql)
        self.assertEqual(first_sql, second_sql)


class ResolveBanditAdminExperimentTests(unittest.TestCase):
    def test_c8_app_admin_candidates_resolve_8129(self) -> None:
        cfg = ExperimentCalculatorConfig()
        candidates = pd.DataFrame(
            [
                {
                    "admin_exp_id": 8129,
                    "covered_users": 75929,
                    "coverage_share": 0.99999,
                    "holdout_share": 0.00001,
                    "variations_cnt": 2,
                }
            ]
        )
        execute_sql = mock.Mock(return_value=candidates)
        write_row = mock.Mock()
        patches = {
            "execute_sql": execute_sql,
            "_ensure_bandit_experiments_table": mock.Mock(return_value="db.ug_exp_bandit_experiments"),
            "get_bandit_registry_row": mock.Mock(return_value=None),
            "_config_declared_admin_exp_id": mock.Mock(return_value=None),
            "_admin_experiment_windows": mock.Mock(return_value={}),
            "ensure_bandit_output_exp_id": mock.Mock(return_value=OUTPUT_EXP_ID),
            "_write_bandit_registry_row": write_row,
        }
        with mock.patch.multiple(bandit, **patches):
            admin_exp_id = bandit.resolve_bandit_admin_experiment(
                window_exp_info("ug_app_ios_sale_banner", IOS), config=cfg
            )
        sql = execute_sql.call_args.args[0]
        self.assertIn("ug_rt_events_app", sql)
        self.assertIn("'UGT_IOS'", sql)
        self.assertNotIn("is_bot", sql)
        self.assertEqual(admin_exp_id, 8129)
        self.assertEqual(write_row.call_args.args[1:], ("ug_app_ios_sale_banner", OUTPUT_EXP_ID, 8129))


class BanditReportClientTests(unittest.TestCase):
    def _report_clients(self, slug: str, client: str) -> list:
        reader = mock.Mock(return_value=pd.DataFrame())
        with mock.patch.object(repo, "get_experiment", mock.Mock(return_value=window_exp_info(slug, client))), \
                mock.patch.multiple(
                    bandit,
                    resolve_bandit_admin_experiment=mock.Mock(return_value=None),
                    get_bandit_arm_registry=mock.Mock(return_value=pd.DataFrame()),
                    get_bandit_reconciliation=mock.Mock(return_value=pd.DataFrame()),
                ), \
                mock.patch.multiple(
                    bandit_report,
                    get_experiment_stats_confluence_table_data=reader,
                    build_bandit_arm_confluence_table_code=mock.Mock(return_value=""),
                    build_bandit_reconciliation_confluence_table_code=mock.Mock(return_value=""),
                ):
            bandit_report.get_bandit_experiment_confluence_report_code(slug, config=ExperimentCalculatorConfig())
        self.assertEqual(reader.call_count, 1)
        return reader.call_args.kwargs["clients"]

    def test_c9_report_reads_the_slug_client(self) -> None:
        self.assertEqual(self._report_clients("ug_app_ios_sale_banner", IOS), [IOS])
        self.assertEqual(self._report_clients("ug_seasons_sale_banner_iter_4", WEB), [WEB])


if __name__ == "__main__":
    unittest.main()
