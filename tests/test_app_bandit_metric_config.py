"""Metric and stat gates for the UG app bandit clients (metrics.yaml / stats.yaml).

Pure tests: no ClickHouse. They read the real YAML files through the existing
`config_enabled_for_context` / `stats_columns_for_client` gate. Case ids (C*, E*)
refer to the calc-bandit-metrics-docs test cases.
"""

import subprocess
import tomllib
import unittest
from pathlib import Path

import yaml

from ug_experiment_calculator.config import ExperimentCalculatorConfig
from ug_experiment_calculator.metrics import (
    config_enabled_for_context,
    load_metrics_config,
    normalize_metric_config,
    platform_buckets_for_context,
    stats_columns_for_client,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_COMMIT = "210a73c"
IOS = "UGT_IOS BANDIT"
ANDROID = "UGT_ANDROID BANDIT"
WEB_BANDIT = "UG_WEB BANDIT"
APP_LABELS = (IOS, ANDROID)
ALL_BANDIT_SOURCES = [WEB_BANDIT, IOS, ANDROID]
SHARED_STATS = ("participants", "banner_view_user_cnt", "banner_click_user_cnt")
WEB_ONLY_STATS = (
    "banner_close_user_cnt",
    "plans_view_user_cnt",
    "checkout_view_user_cnt",
    "purchase_success_user_cnt",
)
SALE_VIEW = "participants -> sale banner view, %"
SALE_CLICK = "participants -> sale banner click, %"
NEW_METRICS = (SALE_VIEW, SALE_CLICK)
WEB_BANDIT_METRICS = (
    "participants -> banner view, %",
    "participants -> banner click, %",
    "participants -> banner close, %",
    "banner view -> banner click, %",
    "banner click -> plans view, %",
    "plans view -> checkout, %",
    "checkout -> purchase success, %",
    "participants -> trials, %",
    "participants -> buyers, %",
)


def baseline_yaml_text(relative_path: str) -> str:
    return subprocess.run(
        ["git", "show", f"{BASELINE_COMMIT}:{relative_path}"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def enabled_metrics(config: dict, client: str) -> set[str]:
    return {
        name
        for name, items in config.items()
        if config_enabled_for_context(normalize_metric_config(items), client)
    }


class _DuplicateKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping_no_duplicates(loader, node, deep=False):
    keys = [loader.construct_object(key_node, deep=deep) for key_node, _ in node.value]
    duplicates = {key for key in keys if keys.count(key) > 1}
    if duplicates:
        raise ValueError(f"duplicate keys: {sorted(duplicates)}")
    return loader.construct_mapping(node, deep=deep)


_DuplicateKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_no_duplicates
)


class AppBanditMetricConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cfg = ExperimentCalculatorConfig()
        cls.metrics_path = cfg.metrics_yaml_path
        cls.stats_path = cfg.stats_yaml_path
        cls.metrics = load_metrics_config(cls.metrics_path)
        cls.stats = load_metrics_config(cls.stats_path)
        cls.base_metrics = yaml.safe_load(baseline_yaml_text("ug_experiment_calculator/metrics.yaml"))
        cls.base_stats = yaml.safe_load(baseline_yaml_text("ug_experiment_calculator/stats.yaml"))

    def metric(self, name: str) -> dict:
        return normalize_metric_config(self.metrics[name])

    def stat(self, name: str) -> dict:
        return normalize_metric_config(self.stats[name])

    def test_c1_shared_bandit_stats_enabled_for_app_labels(self) -> None:
        for client in APP_LABELS:
            columns = stats_columns_for_client(self.stats_path, client)
            self.assertTrue(set(SHARED_STATS) <= columns, client)
        for stat_name in SHARED_STATS:
            self.assertEqual(self.stat(stat_name)["sources"], ALL_BANDIT_SOURCES, stat_name)

    def test_c2_web_only_bandit_stats_stay_web(self) -> None:
        for client in APP_LABELS:
            columns = stats_columns_for_client(self.stats_path, client)
            self.assertFalse(set(WEB_ONLY_STATS) & columns, client)
        for stat_name in WEB_ONLY_STATS:
            self.assertEqual(self.stat(stat_name)["sources"], [WEB_BANDIT], stat_name)

    def _check_sale_metric(self, name: str, numerator: str, position: int) -> None:
        config = self.metric(name)
        expected = {
            "domain": "monetization",
            "subdomain": "bandit_funnel",
            "numerator": numerator,
            "denominator": "participants",
            "percentage": True,
            "distribution": "bernoulli",
            "sources": [IOS, ANDROID],
            "platforms": ["all"],
            "table_position": position,
            "positive": 1,
            "suffix": "%",
        }
        self.assertEqual({key: config.get(key) for key in expected}, expected)
        gates = {
            client: config_enabled_for_context(config, client)
            for client in (IOS, ANDROID, WEB_BANDIT, "UG_WEB", "UGT_IOS")
        }
        self.assertEqual(
            gates,
            {IOS: True, ANDROID: True, WEB_BANDIT: False, "UG_WEB": False, "UGT_IOS": False},
        )

    def test_c3_sale_banner_view_metric(self) -> None:
        self._check_sale_metric(SALE_VIEW, "banner_view_user_cnt", 110)

    def test_c4_sale_banner_click_metric(self) -> None:
        self._check_sale_metric(SALE_CLICK, "banner_click_user_cnt", 111)

    def test_c5_app_label_gets_ordinary_app_metrics_plus_sale_banner(self) -> None:
        for label, base in ((IOS, "UGT_IOS"), (ANDROID, "UGT_ANDROID")):
            self.assertEqual(
                enabled_metrics(self.metrics, label),
                enabled_metrics(self.metrics, base) | set(NEW_METRICS),
                label,
            )
            sourced = {
                name for name, items in self.metrics.items()
                if base in normalize_metric_config(items).get("sources", [])
            }
            self.assertTrue(sourced and sourced <= enabled_metrics(self.metrics, label), label)
            self.assertEqual(
                stats_columns_for_client(self.stats_path, label),
                stats_columns_for_client(self.stats_path, base) | set(SHARED_STATS),
                label,
            )

    def test_c6_no_web_only_or_web_bandit_metric_for_app_labels(self) -> None:
        names = (
            "web retention 1d, %",
            "members -> install, %",
            "intros per user",
            "mobweb app retention 1d, %",
            "web tab view 60s users, %",
        ) + WEB_BANDIT_METRICS
        for client in APP_LABELS:
            enabled = [name for name in names if config_enabled_for_context(self.metric(name), client)]
            self.assertEqual(enabled, [], client)

    def test_c7_no_cross_platform_or_au_source_leakage(self) -> None:
        android_only = {"sources": ["UGT_ANDROID"], "platforms": ["all"]}
        au_ios = {"sources": ["UG_IOS"], "platforms": ["all"]}
        ios_only = {"sources": ["UGT_IOS"], "platforms": ["all"]}
        self.assertFalse(config_enabled_for_context(android_only, IOS))
        self.assertFalse(config_enabled_for_context(au_ios, IOS))
        self.assertFalse(config_enabled_for_context(ios_only, ANDROID))

    def test_c8_web_and_crm_gates_unchanged_against_baseline(self) -> None:
        for client in (WEB_BANDIT, "UG_WEB", "UG_CRM"):
            self.assertEqual(
                enabled_metrics(self.metrics, client),
                enabled_metrics(self.base_metrics, client),
                client,
            )
            self.assertEqual(
                enabled_metrics(self.stats, client),
                enabled_metrics(self.base_stats, client),
                client,
            )
        for name in WEB_BANDIT_METRICS:
            self.assertEqual(self.metric(name), normalize_metric_config(self.base_metrics[name]), name)

    def test_c9_banner_stat_descriptions_name_web_and_app_events(self) -> None:
        for stat_name, verb in (("banner_view_user_cnt", "View"), ("banner_click_user_cnt", "Click")):
            description = self.stat(stat_name)["description"]
            self.assertIn(f"Permanent Banner {verb}", description)
            self.assertIn(f"Sale Banner {verb}", description)

    def test_c10_version_bumped(self) -> None:
        with (REPO_ROOT / "pyproject.toml").open("rb") as file:
            self.assertEqual(tomllib.load(file)["project"]["version"], "0.25.0")

    def test_c11_docs_mention_app_slugs(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        section = readme.split("## Bandit-эксперименты (aix)", 1)[1].split("\n## ", 1)[0]
        for token in ("ug_app_ios_", "ug_app_android_", "ug_rt_events_app", IOS, ANDROID,
                      "ValueError", "ug_mobweb_bss_ios", SALE_VIEW, SALE_CLICK):
            self.assertIn(token, section)
        self.assertNotIn("только для source `UG_WEB BANDIT`", section)
        agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for token in ("ug_app_ios_", "ug_app_android_", IOS, ANDROID):
            self.assertIn(token, agents)

    def test_e1_no_duplicate_keys_and_key_counts(self) -> None:
        metrics = yaml.load(Path(self.metrics_path).read_text(encoding="utf-8"), Loader=_DuplicateKeyLoader)
        stats = yaml.load(Path(self.stats_path).read_text(encoding="utf-8"), Loader=_DuplicateKeyLoader)
        self.assertEqual(len(metrics), len(self.base_metrics) + 2)
        self.assertEqual(len(stats), len(self.base_stats))

    def test_e2_table_positions_unique_and_after_web_block(self) -> None:
        bandit_sources = {WEB_BANDIT, IOS, ANDROID}
        positions = [
            self.metric(name)["table_position"]
            for name in self.metrics
            if self.metric(name).get("subdomain") == "bandit_funnel"
            or bandit_sources & set(self.metric(name).get("sources", []))
        ]
        self.assertEqual(sorted(positions), list(range(101, 112)))
        names = list(self.metrics)
        self.assertEqual(names[names.index("participants -> buyers, %") + 1: names.index(SALE_CLICK) + 1],
                         [SALE_VIEW, SALE_CLICK])

    def test_e3_plain_app_clients_unchanged(self) -> None:
        for client in ("UGT_IOS", "UGT_ANDROID"):
            self.assertEqual(enabled_metrics(self.metrics, client), enabled_metrics(self.base_metrics, client))
            self.assertEqual(enabled_metrics(self.stats, client), enabled_metrics(self.base_stats, client))
            self.assertFalse(set(SHARED_STATS) & stats_columns_for_client(self.stats_path, client), client)

    def test_e4_enabled_metric_columns_are_enabled_stats(self) -> None:
        for client in APP_LABELS:
            stats = stats_columns_for_client(self.stats_path, client)
            missing = {
                name: (self.metric(name).get("numerator"), self.metric(name).get("denominator"))
                for name in enabled_metrics(self.metrics, client)
                if not {self.metric(name).get("numerator"), self.metric(name).get("denominator")} <= stats
            }
            self.assertTrue(set(NEW_METRICS) <= enabled_metrics(self.metrics, client), client)
            self.assertEqual(missing, {}, client)

    def test_e5_platform_bucket_all_enables_new_metrics(self) -> None:
        for client in APP_LABELS:
            self.assertEqual(platform_buckets_for_context(client), {"all"})
            for name in NEW_METRICS:
                self.assertTrue(config_enabled_for_context(self.metric(name), client), (client, name))

    def test_e6_malformed_labels_enable_nothing_bandit(self) -> None:
        for label in ("UGT_IOS  BANDIT", "ugt_ios bandit", ""):
            enabled = [
                name for name in NEW_METRICS
                if config_enabled_for_context(self.metric(name), label)
            ]
            self.assertEqual(enabled, [], label)
            self.assertNotIn("participants", stats_columns_for_client(self.stats_path, label), label)

    def test_e7_repeated_stat_reads_are_equal(self) -> None:
        self.assertEqual(
            stats_columns_for_client(self.stats_path, IOS),
            stats_columns_for_client(self.stats_path, IOS),
        )


if __name__ == "__main__":
    unittest.main()
