"""Report without charts (`separate_charts=True`) and the separate charts-only body."""
from collections import Counter
from contextlib import contextmanager
import inspect
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
import uuid
import xml.etree.ElementTree as ET

import pandas as pd

import ug_experiment_calculator
from ug_experiment_calculator import confluence_tables
from ug_experiment_calculator.config import ExperimentCalculatorConfig


GOLDEN = Path(__file__).resolve().parent / "fixtures" / "report_0_25_0_golden.txt"
EXP_ID = 7001
EXP_INFO = {
    "id": EXP_ID, "variations": 3, "experiment_event_start": "Plans <View>",
    "date_start": 1767225600, "date_end": 1767398400,
}
CLIENTS = ["UG_IOS", "UGT_IOS", "UG_WEB"]  # the report shows them as UG_WEB, UGT_IOS, UG_IOS
OTHER = "CA & US"  # sorts before "Total", so Total-first is not an accident of the row order

METRICS_YAML = """
conv:
  - {domain: monetization, table_position: 2, suffix: "%", display_name: "members -> buyers, %"}
arpu:
  - {domain: monetization, table_position: 1, prefix: "$", display_name: "ARPU, $"}
hidden: [{domain: monetization, table_position: 3, include_in_summary: false}]
unplaced: [{domain: monetization, table_position: 0}]
ret7: [{domain: product, subdomain: retention, table_position: 1}]
tab: [{domain: product, subdomain: tab, table_position: 1}]
"""
STATS_YAML = """
buyers: [{domain: monetization, table_position: 2}]
members: [{domain: monetization, table_position: 1}]
hidden_cnt: [{domain: monetization, table_position: 3, include_in_summary: false}]
ret_cnt: [{domain: product, subdomain: retention, table_position: 1}]
tab_cnt: [{domain: product, subdomain: tab, table_position: 1}]
"""


def _metric_rows(client: str, segment: str, metric: str, *, empty: bool = False) -> list[dict]:
    seed = len(client) + 2 * len(segment) + 3 * len(metric)
    return [
        {
            "dt": f"2026-01-0{day}", "metric": metric, "variation_pair": f"1 vs {test}",
            "control_variation": 1, "test_variation": test,
            "mean_0": seed + day / 8, "mean_1": seed + test + day / 8,
            "lift": None if empty else (test - 2.5) * day * seed / 4,
            "pvalue": None if empty else round(1 / (seed + 7 * day * test), 4),
            "client": client, "segment": segment,
        }
        for day in (2, 1) for test in (3, 2)
    ]


def _stat_rows(client: str, segment: str, metric: str) -> list[dict]:
    return [
        {
            "dt": f"2026-01-0{day}", "metric": metric, "variation": variation,
            "value": 1000 * day + 10 * len(metric) + len(segment) + variation,
            "client": client, "segment": segment,
        }
        for day in (2, 1) for variation in (3, 1, 2)
    ]


def _dataset() -> tuple[pd.DataFrame, pd.DataFrame]:
    metrics = [
        *(row for name in ("ret7", "conv", "arpu", "hidden", "unplaced") for row in _metric_rows("UG_WEB", "Total", name)),
        *_metric_rows("UG_WEB", OTHER, "arpu"),
        *_metric_rows("UG_WEB", OTHER, "ret7", empty=True),
        *_metric_rows("UGT_IOS", OTHER, "tab"),  # a calculation that stopped before the stats
    ]
    stats = [
        *(row for name in ("tab_cnt", "ret_cnt", "buyers", "members", "hidden_cnt") for row in _stat_rows("UG_WEB", "Total", name)),
        *_stat_rows("UG_WEB", OTHER, "members"),
    ]
    return pd.DataFrame(metrics), pd.DataFrame(stats)


def _client_rows(metrics: pd.DataFrame, stats: pd.DataFrame, clients=CLIENTS) -> dict:
    return {
        client: {"metrics": metrics[metrics["client"] == client], "stats": stats[stats["client"] == client]}
        for client in clients
    }


def _reader(rows: pd.DataFrame):
    """Filters like the SQL of the stored-result readers; UG_WEB also covers its split clients."""
    def read(exp_id, *, clients=None, segments=None, metrics=None, config=None):
        found = rows
        if clients:
            found = found[found["client"].isin(clients) | found["client"].str.split(" ").str[0].isin(clients)]
        if segments:
            found = found[found["segment"].isin(segments)]
        if metrics:
            found = found[found["metric"].isin(metrics)]
        return found.copy()
    return mock.Mock(side_effect=read)


@contextmanager
def _warehouse(metrics: pd.DataFrame, stats: pd.DataFrame, exp_info=EXP_INFO):
    package = "ug_experiment_calculator"
    metric_reader, stat_reader = _reader(metrics), _reader(stats)
    with (
        mock.patch(f"{package}.repository.get_experiment", return_value=exp_info),
        mock.patch(f"{package}.repository.get_experiment_clients",
                   side_effect=lambda info, clients=None, config=None: list(clients or CLIENTS)),
        mock.patch(f"{package}.rollout.calculate_rollout_impact_estimate",
                   return_value=[{"client": client, "expected_affected_users": 5000} for client in CLIENTS]),
        mock.patch.object(confluence_tables, "get_experiment_confluence_table_data", metric_reader),
        mock.patch.object(confluence_tables, "get_experiment_stats_confluence_table_data", stat_reader),
        mock.patch("uuid.uuid4", return_value=uuid.UUID(int=0)),
    ):
        yield metric_reader, stat_reader


def _root(code: str) -> ET.Element:
    return ET.fromstring(f'<root xmlns:ac="ac">{code}</root>')


def _text(node: ET.Element) -> str:
    return "".join(node.itertext()).strip()


def _title(expand: ET.Element) -> str:
    return next(_text(item) for item in expand.findall("{ac}parameter") if item.get("{ac}name") == "title")


def _is_macro(node: ET.Element, name: str) -> bool:
    return node.tag == "{ac}structured-macro" and node.get("{ac}name") == name


def _charts(node: ET.Element) -> list[ET.Element]:
    return [item for item in node if _is_macro(item, "chart")]


def _canonical(node: ET.Element) -> str:
    return ET.canonicalize(ET.tostring(node), strip_text=True)


def _outline(node: ET.Element) -> list:
    """Expands as (title, content), tables as lists of rows, a chart cell as the subtitles of its charts."""
    result = []
    for child in node:
        if _is_macro(child, "ui-expand"):
            result.append((_title(child), _outline(child.find("{ac}rich-text-body"))))
        elif child.tag == "table":
            result.append([
                ["+".join(_text(chart[0]) for chart in _charts(cell)) or _text(cell) for cell in row]
                for row in child.findall("*/tr")
            ])
        elif _text(child):
            result.append(_text(child))
    return result


def _tables(code: str) -> dict:
    """{(client titles, table label): table}; the names of sections and wrappers are not part of the key."""
    found = {}

    def visit(node, clients, label):
        for child in node:
            if _is_macro(child, "ui-expand"):
                title = _title(child)
                is_client = title.startswith("UG")
                visit(child.find("{ac}rich-text-body"), (*clients, title) if is_client else clients, label)
            elif child.tag == "p" and _text(child):
                label = _text(child)
            elif child.tag == "table" and clients:
                found[clients, label] = child

    visit(_root(code), (), None)
    return found


def _charts_by_item(code: str) -> dict:
    """{(clients, label, segment, item): charts}, for `cumulatives` rows and for tables of charts alike."""
    found = {}
    for key, table in _tables(code).items():
        segment, header = "Total", []
        for row in table.findall("*/tr"):
            first = _text(row[0])
            charts = [[_canonical(chart) for chart in _charts(cell)] for cell in row[1:]]
            if len(row) == 1:
                segment = first
            elif first in ("Variation", "Metric"):
                header = [_text(cell) for cell in row]
            elif first == "cumulatives":
                found.update({(*key, segment, item): cell for item, cell in zip(header[1:], charts)})
            elif header[0] == "Metric":
                found[(*key, segment, first)] = [chart for cell in charts for chart in cell]
    return found


def _chart_macros(code: str) -> Counter:
    return Counter(re.findall(r'<ac:structured-macro ac:name="chart">.*?</ac:structured-macro>', code, re.DOTALL))


METRIC_HEADER = ["Metric", "P-value by day", "Lift by day"]
STAT_HEADER = ["Metric", "Values by day"]
METRIC_CHARTS = ["p-value", "diff, %"]


class SeparateReportChartsTest(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = {"metrics_yaml_path": Path(folder.name) / "metrics.yaml", "stats_yaml_path": Path(folder.name) / "stats.yaml"}
        self.paths["metrics_yaml_path"].write_text(METRICS_YAML, encoding="utf-8")
        self.paths["stats_yaml_path"].write_text(STATS_YAML, encoding="utf-8")
        self.config = ExperimentCalculatorConfig(**self.paths)
        self.metrics, self.stats = _dataset()

    def report(self, **kwargs) -> str:
        with _warehouse(self.metrics, self.stats):
            return confluence_tables.get_experiment_confluence_report_code(
                EXP_ID, config=self.config, stats=["members"], **kwargs)

    def charts(self, client_rows: dict) -> str:
        return confluence_tables.build_experiment_confluence_charts_code(client_rows, **self.paths)

    # ---------------------------------------------------------------- default output
    def test_default_report_equals_0_25_0(self) -> None:
        golden = GOLDEN.read_text(encoding="utf-8")
        self.assertEqual(self.report() + "\n", golden)

    def test_internal_builders_keep_their_0_25_0_call_form(self) -> None:
        golden = GOLDEN.read_text(encoding="utf-8")
        sections = {}
        with _warehouse(self.metrics, self.stats):
            for name, domain, subdomain in (
                ("monetization", "monetization", None), ("retention", "product", "retention"), ("tab", "product", "tab"),
            ):
                common = dict(client="UG_WEB", segments=None, domain=domain, subdomain=subdomain,
                              config=self.config, thousands_separator=True)
                sections[f"{name}_metrics"] = confluence_tables._get_report_metric_table_code(
                    EXP_ID, metrics_yaml_path=self.paths["metrics_yaml_path"], **common)
                sections[f"{name}_stats"] = confluence_tables._get_report_stats_table_code(
                    EXP_ID, stats_yaml_path=self.paths["stats_yaml_path"], **common)
            body = confluence_tables._build_report_client_body(sections)
        for name, table in sections.items():
            with self.subTest(section=name):
                self.assertEqual('ac:name="chart"' in table, name != "tab_metrics")
                self.assertIn(table, golden)
        self.assertIn(body, golden)

    # ---------------------------------------------------------------- report without charts
    def test_separate_report_layout(self) -> None:
        code = self.report(separate_charts=True)
        self.assertNotIn('ac:name="chart"', code)
        self.assertNotIn("cumulatives", code)
        wrapper = _outline(_root(code))[0][1]
        clients = wrapper[wrapper.index("Significance analysis") + 1:wrapper.index("Insights")]
        self.assertEqual([title for title, _ in clients], ["UG_WEB", "UGT_IOS", "UG_IOS"])
        for client, sections in clients:
            self.assertEqual([title for title, _ in sections], ["Monetization", "Retention", "Tab View"])
            for (_, content), prefix in zip(sections, ("Monetization", "Retention", "Tab View")):
                with self.subTest(client=client, section=prefix):
                    stats_label = "Long Tab View Stats" if prefix == "Tab View" else f"{prefix} Stats"
                    if client == "UG_IOS":
                        self.assertEqual(content, [f"{prefix} Metrics", [], ("Stats", [stats_label, []])])
                    else:
                        self.assertEqual([content[0], content[2][0], content[2][1][0]], [f"{prefix} Metrics", "Stats", stats_label])
        self.assertEqual(code.count('<ac:parameter ac:name="expanded">'), 1)  # only the #<id> block is open

    def test_separate_report_differs_only_by_the_cumulatives_rows(self) -> None:
        default, separate = self.report(), self.report(separate_charts=True)
        expected, actual = _tables(default), _tables(separate)
        self.assertEqual(set(actual), set(expected))
        for key, table in expected.items():
            for body in table:
                for row in [row for row in body if _text(row[0]) == "cumulatives"]:
                    body.remove(row)
            with self.subTest(table=key):
                self.assertEqual(_canonical(actual[key]), _canonical(table))

        def outside(code):
            root = _root(code)
            body = root[0].find("{ac}rich-text-body")
            for block in [item for item in body if _is_macro(item, "ui-expand") and _title(item) in CLIENTS]:
                body.remove(block)
            return _canonical(root)
        self.assertEqual(outside(separate), outside(default))

    def test_build_report_changes_only_the_layout_of_ready_tables(self) -> None:
        with _warehouse(self.metrics, self.stats):
            table = confluence_tables.build_experiment_confluence_table_code(
                self.metrics[self.metrics["client"] == "UG_WEB"], metrics_yaml_path=self.paths["metrics_yaml_path"])
        code = confluence_tables.build_experiment_confluence_report_code(
            EXP_ID, date_start="2026-01-01", date_end="2026-01-02", exposure_event="View", forecast_code="",
            client_blocks={"UG_WEB": {"monetization_metrics": table}}, separate_charts=True)
        self.assertIn(table, code)
        self.assertEqual(re.findall('ac:name="title">(.*?)<', code), [
            f"#{EXP_ID}", "Design vs Reality check", "UG_WEB", "Monetization", "Stats", "Retention", "Stats", "Tab View", "Stats"])

    # ---------------------------------------------------------------- charts body
    def test_charts_body_layout(self) -> None:
        code = self.charts(_client_rows(self.metrics, self.stats))  # UG_IOS has no rows
        self.assertEqual(_outline(_root(code)), [
            ("UG_WEB", [
                ("Monetization", [
                    "Monetization Metrics",
                    [METRIC_HEADER, ["ARPU, $", *METRIC_CHARTS], ["members -> buyers, %", *METRIC_CHARTS],
                     [OTHER], METRIC_HEADER, ["ARPU, $", *METRIC_CHARTS], ["members -> buyers, %", "", ""]],
                    "Monetization Stats",
                    [STAT_HEADER, ["members", "cumulative"], ["buyers", "cumulative"],
                     [OTHER], STAT_HEADER, ["members", "cumulative"], ["buyers", ""]],
                ]),
                ("Retention", [
                    "Retention Metrics",
                    # every p-value and lift of the second segment is empty: the item is still present
                    [METRIC_HEADER, ["ret7", *METRIC_CHARTS], [OTHER], METRIC_HEADER, ["ret7", *METRIC_CHARTS]],
                    "Retention Stats",
                    [STAT_HEADER, ["ret_cnt", "cumulative"]],
                ]),
                ("Tab View", [
                    "Long Tab View Stats", [STAT_HEADER, ["tab_cnt", "cumulative"]],
                ]),
            ]),
            ("UGT_IOS", [
                ("Tab View", ["Tab View Metrics", [[OTHER], METRIC_HEADER, ["tab", *METRIC_CHARTS]]]),
            ]),
        ])
        self.assertNotIn('ac:name="expanded"', code)
        self.assertNotIn(f"#{EXP_ID}", code)
        for row in _root(code).iter("tr"):
            if len(row) == 1:
                self.assertIn(row[0].get("colspan"), ("2", "3"))

    def test_charts_are_exactly_those_of_the_default_report(self) -> None:
        default, code = self.report(), self.charts(_client_rows(self.metrics, self.stats))
        self.assertEqual(_chart_macros(code), _chart_macros(default))
        self.assertEqual(_charts_by_item(code), _charts_by_item(default))

    def test_split_clients_get_nested_expands(self) -> None:
        for rows_name in ("metrics", "stats"):
            rows = getattr(self, rows_name)
            rows = rows[rows["client"] == "UG_WEB"]
            setattr(self, rows_name, pd.concat([rows.assign(client=f"UG_WEB {part}") for part in ("MOBWEB", "DESKTOP")]))
        code = self.charts({"UG_WEB": {"metrics": self.metrics, "stats": self.stats}})
        nested = re.findall('ac:name="title">(.*?)<', code)
        split = ["UG_WEB DESKTOP", "UG_WEB MOBWEB"]
        self.assertEqual(nested, ["UG_WEB", "Monetization", *split * 2, "Retention", *split * 2, "Tab View", *split])
        self.assertEqual(_charts_by_item(code), _charts_by_item(self.report(clients=["UG_WEB"])))

    def test_nothing_to_show_gives_an_empty_string(self) -> None:
        empty = self.metrics.iloc[0:0]
        only_hidden = self.metrics[self.metrics["metric"] == "hidden"]
        for client_rows in (
            {}, {"UG_WEB": {}}, {"UG_WEB": {"metrics": None, "stats": None}}, {"UG_WEB": {"metrics": [], "stats": empty}},
            {"UG_WEB": {"metrics": pd.DataFrame()}}, {"UG_WEB": {"metrics": only_hidden}},
        ):
            with self.subTest(client_rows=client_rows):
                self.assertEqual(self.charts(client_rows), "")

    def test_one_pass_iterators_fill_every_section(self) -> None:
        rows = _client_rows(self.metrics, self.stats, ["UG_WEB"])["UG_WEB"]
        records = {name: frame.to_dict("records") for name, frame in rows.items()}
        from_iterators = self.charts({"UG_WEB": {name: (row for row in items) for name, items in records.items()}})
        self.assertEqual(re.findall('ac:name="title">(.*?)<', from_iterators), ["UG_WEB", "Monetization", "Retention", "Tab View"])
        self.assertEqual(_charts_by_item(from_iterators), _charts_by_item(self.charts({"UG_WEB": rows})))

    def test_ready_rows_need_no_database_and_stay_unchanged(self) -> None:
        client_rows = _client_rows(self.metrics, self.stats, ["UG_WEB"])
        copies = {name: frame.copy(deep=True) for name, frame in client_rows["UG_WEB"].items()}
        offline = AssertionError("the database must not be used")
        with mock.patch("clickhouse_worker.execute_sql", side_effect=offline), \
             mock.patch("ug_experiment_calculator.repository.get_experiment", side_effect=offline):
            self.assertIn('ac:name="chart"', self.charts(client_rows))
        for name, frame in copies.items():
            pd.testing.assert_frame_equal(client_rows["UG_WEB"][name], frame)

    def test_missing_columns_raise_the_same_errors_as_the_tables(self) -> None:
        for name, column, message in (
            ("metrics", "pvalue", "Missing Confluence table columns: pvalue"),
            ("stats", "value", "Missing Confluence stats table columns: value"),
        ):
            with self.subTest(rows=name), self.assertRaisesRegex(ValueError, message):
                self.charts({"UG_WEB": {name: getattr(self, name).drop(columns=column)}})

    # ---------------------------------------------------------------- charts of a stored experiment
    def test_stored_charts_follow_the_clients_and_segments_of_the_report(self) -> None:
        for kwargs, metrics, stats, clients in (
            ({}, self.metrics, self.stats, CLIENTS),
            ({"clients": ["UGT_IOS", "UG_WEB"]}, self.metrics, self.stats, ["UGT_IOS", "UG_WEB"]),
            ({"segments": ["Total"], **self.paths},
             self.metrics[self.metrics["segment"] == "Total"], self.stats[self.stats["segment"] == "Total"], CLIENTS),
        ):
            with self.subTest(**kwargs), mock.patch("uuid.uuid4", return_value=uuid.UUID(int=0)):
                with _warehouse(self.metrics, self.stats):
                    code = confluence_tables.get_experiment_confluence_charts_code(EXP_ID, config=self.config, **kwargs)
                self.assertEqual(code, self.charts(_client_rows(metrics, stats, clients)))
                self.assertGreater(len(_charts_by_item(code)), 0)
                self.assertEqual(_charts_by_item(code), _charts_by_item(self.report(**kwargs)))

    def test_failure_of_any_query_reaches_the_caller(self) -> None:
        def run(fail_at):
            calls = []
            with _warehouse(self.metrics, self.stats) as readers:
                for reader in readers:
                    def read(*args, _original=reader.side_effect, **kwargs):
                        calls.append(kwargs)
                        if len(calls) == fail_at:
                            raise ConnectionError("ClickHouse unavailable")
                        return _original(*args, **kwargs)
                    reader.side_effect = read
                confluence_tables.get_experiment_confluence_charts_code(EXP_ID, config=self.config)
            return len(calls)

        total = run(None)
        self.assertGreater(total, 1)
        for number in range(1, total + 1):
            with self.subTest(query=number), self.assertRaises(ConnectionError):
                run(number)
        with mock.patch("ug_experiment_calculator.repository.get_experiment", side_effect=ValueError("unknown experiment")), \
             self.assertRaisesRegex(ValueError, "unknown experiment"):
            confluence_tables.get_experiment_confluence_charts_code(EXP_ID, config=self.config)

    def test_crm_experiment_has_the_crm_report_and_no_charts(self) -> None:
        with _warehouse(self.metrics, self.stats, {"id": 8018, "is_crm": True}) as readers, \
             mock.patch("ug_experiment_calculator.crm_report.get_crm_experiment_confluence_report_code", return_value="CRM") as crm:
            for separate_charts in (False, True):
                self.assertEqual(confluence_tables.get_experiment_confluence_report_code(
                    8018, config=self.config, separate_charts=separate_charts), "CRM")
            self.assertEqual(crm.call_args_list, [mock.call(8018, include_landing_funnel=True, config=self.config)] * 2)
            self.assertEqual(confluence_tables.get_experiment_confluence_charts_code(8018, config=self.config), "")
            for reader in readers:
                reader.assert_not_called()

    def test_public_interface(self) -> None:
        for name in ("get_experiment_confluence_charts_code", "build_experiment_confluence_charts_code"):
            self.assertIn(name, ug_experiment_calculator.__all__)
            self.assertIs(getattr(ug_experiment_calculator, name), getattr(confluence_tables, name))
        for name in ("get_experiment_confluence_report_code", "build_experiment_confluence_report_code"):
            last = list(inspect.signature(getattr(confluence_tables, name)).parameters.values())[-1]
            self.assertEqual((last.name, last.kind, last.default), ("separate_charts", last.KEYWORD_ONLY, False))
        packaged = confluence_tables.build_experiment_confluence_charts_code(
            {"UG_WEB": {"metrics": _metric_rows("UG_WEB", "Total", "arpu, $")}})
        self.assertEqual(_outline(_root(packaged)), [
            ("UG_WEB", [("Monetization", ["Monetization Metrics", [METRIC_HEADER, ["arpu, $", *METRIC_CHARTS]]])]),
        ])


if __name__ == "__main__":
    unittest.main()
