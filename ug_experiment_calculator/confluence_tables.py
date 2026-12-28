from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
import datetime
from html import escape
import math
from pathlib import Path
import uuid
from typing import Any, Optional

import pandas as pd
import scipy.stats as scipy_stats

from .colors import (
    HEADER_COLOR,
    PVALUE_NEGATIVE_COLOR,
    PVALUE_NEUTRAL_COLOR,
    PVALUE_POSITIVE_COLOR,
)
from .config import ExperimentCalculatorConfig
from .confluence_charts import (
    build_metric_confluence_chart_code,
    build_metric_confluence_lift_chart_code,
    build_stat_confluence_chart_code,
)
from .metrics import (
    config_enabled_for_domain,
    config_enabled_for_subdomain,
    config_included_in_summary,
    load_metrics_config,
    normalize_metric_config,
)
from .rollout import DEFAULT_IMPACT_LOOKBACK_DAYS
from .value_formatting import (
    apply_number_affixes,
    format_diff_percent,
    format_integer_value,
    format_metric_number,
    format_pvalue,
    number_or_none,
)


TOTAL_SEGMENT = "Total"

TABLE_COLUMNS: tuple[str, ...] = (
    "dt",
    "metric",
    "variation_pair",
    "mean_0",
    "mean_1",
    "lift",
    "pvalue",
    "client",
    "segment",
)

STATS_TABLE_COLUMNS: tuple[str, ...] = (
    "dt",
    "metric",
    "variation",
    "value",
    "client",
    "segment",
)

DESIGN_TABLE_COLUMNS: tuple[str, ...] = (
    "Metrics",
    "Design / each metric",
    "Baseline",
    "Lift, %",
    "MDE",
    "Power",
    "Alpha",
    "Sample size (per variation)",
    "Duration (days)",
)

DESIGN_METRIC_TYPE_COLUMN_ALIASES: tuple[str, ...] = (
    "Metric type",
    "Metric Type",
    "metric_type",
    "Type",
    "type",
)
DESIGN_DEFAULT_METRIC_TYPE = "Goal"
DESIGN_SUMMARY_ROW = "Design summary"
DESIGN_SAMPLE_ROW = "Sample"
DESIGN_DAYS_ROW = "Days"
DESIGN_SEPARATOR = "—"
DESIGN_REALITY_DURATION_CHECK = "duration of exp ≥ design"
DESIGN_REALITY_BALANCE_CHECK = "A/B balance is maintained"
DESIGN_REALITY_NO_BUGS_CHECK = "No visible bugs were found throughout the experiment"
DESIGN_REALITY_NO_EXTERNAL_EFFECTS_CHECK = "No external effects are visible"
ROLLOUT_IMPACT_EXPERIMENT_START_COLUMN = "Experiment Start"
ROLLOUT_IMPACT_TITLE = "Forecast (per day)"
ROLLOUT_IMPACT_MEMBERS_STAT = "members"
ROLLOUT_IMPACT_INSTALL_STAT = "install_cnt"
DEFAULT_ROLLOUT_IMPACT_STATS: tuple[str, ...] = ("subscriptions_cnt", "charge_cnt", "revenue")
CLIENT_SORT_ORDER: tuple[str, ...] = (
    "UG_WEB DESKTOP",
    "UG_WEB MOBWEB",
    "UG_WEB",
    "UGT_IOS",
    "UG_IOS",
    "UGT_ANDROID",
    "UG_ANDROID",
)


@dataclass(frozen=True)
class _MetricTableConfig:
    name: str
    display_name: str
    table_position: int
    positive: bool
    prefix: str
    suffix: str
    value_type: str
    source_index: int


@dataclass(frozen=True)
class _ReportSection:
    key: str
    title: str
    metrics_label: str
    stats_label: str
    domain: str
    subdomain: str | None


_REPORT_SECTIONS: tuple[_ReportSection, ...] = (
    _ReportSection("monetization", "Monetization", "Monetization Metrics", "Monetization Stats", "monetization", None),
    _ReportSection("retention", "Retention", "Retention Metrics", "Retention Stats", "product", "retention"),
    _ReportSection("tab", "Tab View", "Tab View Metrics", "Long Tab View Stats", "product", "tab"),
)
METRIC_CHARTS_COLUMNS: tuple[str, ...] = ("Metric", "P-value by day", "Lift by day")
STATS_CHARTS_COLUMNS: tuple[str, ...] = ("Metric", "Values by day")


def get_experiment_confluence_table_data(
    exp_id: int,
    *,
    clients: Optional[Sequence[str]] = None,
    segments: Optional[Sequence[str]] = None,
    metrics: Optional[Sequence[str]] = None,
    config: Optional[ExperimentCalculatorConfig] = None,
) -> pd.DataFrame:
    from clickhouse_worker import clickhouse_string_literal as _clickhouse_string_literal
    from clickhouse_worker import execute_sql

    cfg = config or ExperimentCalculatorConfig.from_env()
    clients = _expand_report_query_clients(exp_id, clients, config=cfg)
    filters = [f"`exp_id` = {int(exp_id)}"]
    filters.extend(_in_filter("client", clients, _clickhouse_string_literal))
    filters.extend(_in_filter("segment", segments, _clickhouse_string_literal))
    filters.extend(_in_filter("metric", metrics, _clickhouse_string_literal))
    where_sql = "\n        and ".join(filters)

    query = f"""
        select
            `dt`,
            `metric`,
            `variation_pair`,
            `control_variation`,
            `test_variation`,
            `mean_0`,
            `mean_1`,
            `lift`,
            `pvalue`,
            `client`,
            `segment`
        from {cfg.exp_results_table}
        where
            {where_sql}
        order by
            `client`,
            `segment`,
            `dt`,
            `control_variation`,
            `test_variation`,
            `metric`
    """
    return execute_sql(query)


def get_experiment_confluence_table_code(
    exp_id: int,
    *,
    clients: Optional[Sequence[str]] = None,
    segments: Optional[Sequence[str]] = None,
    metrics_yaml_path: str | Path | None = None,
    domain: str = "monetization",
    subdomain: str | None = None,
    config: Optional[ExperimentCalculatorConfig] = None,
    thousands_separator: bool = True,
) -> str:
    cfg = config or ExperimentCalculatorConfig.from_env()
    metric_configs = _load_metric_table_configs(metrics_yaml_path or cfg.metrics_yaml_path, domain=domain, subdomain=subdomain)
    rows = get_experiment_confluence_table_data(
        exp_id,
        clients=clients,
        segments=segments,
        metrics=[metric_config.name for metric_config in metric_configs],
        config=cfg,
    )
    return build_experiment_confluence_table_code(
        rows,
        metrics_yaml_path=metrics_yaml_path or cfg.metrics_yaml_path,
        domain=domain,
        subdomain=subdomain,
        thousands_separator=thousands_separator,
    )


def get_experiment_stats_confluence_table_data(
    exp_id: int,
    *,
    clients: Optional[Sequence[str]] = None,
    segments: Optional[Sequence[str]] = None,
    metrics: Optional[Sequence[str]] = None,
    config: Optional[ExperimentCalculatorConfig] = None,
) -> pd.DataFrame:
    from clickhouse_worker import clickhouse_string_literal as _clickhouse_string_literal
    from clickhouse_worker import execute_sql

    cfg = config or ExperimentCalculatorConfig.from_env()
    clients = _expand_report_query_clients(exp_id, clients, config=cfg)
    filters = [f"`exp_id` = {int(exp_id)}"]
    filters.extend(_in_filter("client", clients, _clickhouse_string_literal))
    filters.extend(_in_filter("segment", segments, _clickhouse_string_literal))
    filters.extend(_in_filter("metric", metrics, _clickhouse_string_literal))
    where_sql = "\n        and ".join(filters)

    query = f"""
        select
            `dt`,
            `metric`,
            `variation`,
            `value`,
            `client`,
            `segment`
        from {cfg.exp_stats_table}
        where
            {where_sql}
        order by
            `client`,
            `segment`,
            `dt`,
            `variation`,
            `metric`
    """
    return execute_sql(query)


def get_experiment_stats_confluence_table_code(
    exp_id: int,
    *,
    clients: Optional[Sequence[str]] = None,
    segments: Optional[Sequence[str]] = None,
    stats_yaml_path: str | Path | None = None,
    domain: str = "monetization",
    subdomain: str | None = None,
    config: Optional[ExperimentCalculatorConfig] = None,
    thousands_separator: bool = True,
) -> str:
    cfg = config or ExperimentCalculatorConfig.from_env()
    stats_configs = _load_metric_table_configs(stats_yaml_path or cfg.stats_yaml_path, domain=domain, subdomain=subdomain)
    rows = get_experiment_stats_confluence_table_data(
        exp_id,
        clients=clients,
        segments=segments,
        metrics=[stats_config.name for stats_config in stats_configs],
        config=cfg,
    )
    return build_experiment_stats_confluence_table_code(
        rows,
        stats_yaml_path=stats_yaml_path or cfg.stats_yaml_path,
        domain=domain,
        subdomain=subdomain,
        thousands_separator=thousands_separator,
    )


def get_rollout_impact_confluence_table_code(
    exp_id: int,
    *,
    clients: Optional[Sequence[str]] = None,
    segment_name: str = TOTAL_SEGMENT,
    stats: Optional[Sequence[str]] = None,
    stats_yaml_path: str | Path | None = None,
    metrics_yaml_path: str | Path | None = None,
    domain: str = "monetization",
    subdomain: str | None = None,
    lookback_days: int = DEFAULT_IMPACT_LOOKBACK_DAYS,
    date_end: Any = None,
    config: Optional[ExperimentCalculatorConfig] = None,
    thousands_separator: bool = True,
    update_split_users: bool = False,
    ensure_experiment_users: bool = False,
    daily_users_by_client: Any = None,
) -> str:
    from .rollout import calculate_rollout_impact_estimate

    cfg = config or ExperimentCalculatorConfig.from_env()
    significance_configs = _rollout_impact_significance_metric_configs(
        metrics_yaml_path or cfg.metrics_yaml_path,
        domain=domain,
        subdomain=subdomain,
    )
    metric_names = _rollout_impact_significance_metric_names(stats, significance_configs)
    stats_rows = get_experiment_stats_confluence_table_data(
        exp_id,
        clients=clients,
        segments=[segment_name],
        metrics=_rollout_impact_query_stats(stats),
        config=cfg,
    )
    metric_rows = (
        get_experiment_confluence_table_data(
            exp_id,
            clients=clients,
            segments=[segment_name],
            metrics=metric_names,
            config=cfg,
        )
        if metric_names
        else pd.DataFrame(columns=TABLE_COLUMNS)
    )
    impact_rows = calculate_rollout_impact_estimate(
        exp_id,
        clients=clients,
        segment_name=segment_name,
        lookback_days=lookback_days,
        date_end=date_end,
        update_split_users=update_split_users,
        ensure_experiment_users=ensure_experiment_users,
        daily_users_by_client=daily_users_by_client,
        config=cfg,
    )
    return build_rollout_impact_confluence_table_code(
        stats_rows,
        impact_rows,
        metric_rows=metric_rows,
        stats=stats,
        segment_name=segment_name,
        stats_yaml_path=stats_yaml_path or cfg.stats_yaml_path,
        metrics_yaml_path=metrics_yaml_path or cfg.metrics_yaml_path,
        domain=domain,
        subdomain=subdomain,
        thousands_separator=thousands_separator,
    )


def get_experiment_confluence_report_code(
    exp_id: int,
    *,
    clients: Optional[Sequence[str]] = None,
    segments: Optional[Sequence[str]] = None,
    design_reality_check: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]] | None = None,
    stats: Optional[Sequence[str]] = None,
    stats_yaml_path: str | Path | None = None,
    metrics_yaml_path: str | Path | None = None,
    lookback_days: int = DEFAULT_IMPACT_LOOKBACK_DAYS,
    date_end: Any = None,
    config: Optional[ExperimentCalculatorConfig] = None,
    thousands_separator: bool = True,
    update_split_users: bool = False,
    ensure_experiment_users: bool = False,
    daily_users_by_client: Any = None,
    crm_include_landing_funnel: bool = True,
    separate_charts: bool = False,
) -> str:
    from .repository import get_experiment, get_experiment_clients

    cfg = config or ExperimentCalculatorConfig.from_env()
    exp_info = get_experiment(exp_id, config=cfg)
    if exp_info.get("is_crm"):
        # A CRM (Bloomreach) send is reported on the CRM team's template, not this one.
        from .crm_report import get_crm_experiment_confluence_report_code

        return get_crm_experiment_confluence_report_code(
            exp_id,
            include_landing_funnel=crm_include_landing_funnel,
            config=cfg,
        )
    selected_clients = _ordered_report_clients(
        get_experiment_clients(exp_info, list(clients) if clients is not None else None, config=cfg)
    )

    forecast_code = get_rollout_impact_confluence_table_code(
        exp_id,
        clients=selected_clients,
        segment_name=TOTAL_SEGMENT,
        stats=stats,
        stats_yaml_path=stats_yaml_path or cfg.stats_yaml_path,
        metrics_yaml_path=metrics_yaml_path or cfg.metrics_yaml_path,
        domain="monetization",
        subdomain=None,
        lookback_days=lookback_days,
        date_end=date_end,
        config=cfg,
        thousands_separator=thousands_separator,
        update_split_users=update_split_users,
        ensure_experiment_users=ensure_experiment_users,
        daily_users_by_client=daily_users_by_client,
    )
    design_reality_check_code = get_design_reality_check_confluence_table_code(
        exp_id,
        design_reality_check or {},
        clients=selected_clients,
        config=cfg,
        thousands_separator=thousands_separator,
    )

    client_blocks = {}
    for client in selected_clients:
        sections = {}
        for section in _REPORT_SECTIONS:
            sections[f"{section.key}_metrics"] = _get_report_metric_table_code(
                exp_id,
                client=client,
                segments=segments,
                metrics_yaml_path=metrics_yaml_path or cfg.metrics_yaml_path,
                domain=section.domain,
                subdomain=section.subdomain,
                config=cfg,
                thousands_separator=thousands_separator,
                include_charts=not separate_charts,
            )
            sections[f"{section.key}_stats"] = _get_report_stats_table_code(
                exp_id,
                client=client,
                segments=segments,
                stats_yaml_path=stats_yaml_path or cfg.stats_yaml_path,
                domain=section.domain,
                subdomain=section.subdomain,
                config=cfg,
                thousands_separator=thousands_separator,
                include_charts=not separate_charts,
            )
        client_blocks[client] = sections

    date_start, report_date_end = _experiment_dates(exp_info)
    return build_experiment_confluence_report_code(
        exp_id,
        date_start=date_start,
        date_end=report_date_end,
        exposure_event=str(exp_info.get("experiment_event_start") or ""),
        forecast_code=forecast_code,
        design_reality_check_code=design_reality_check_code,
        client_blocks=client_blocks,
        separate_charts=separate_charts,
    )


def get_experiment_confluence_charts_code(
    exp_id: int,
    *,
    clients: Optional[Sequence[str]] = None,
    segments: Optional[Sequence[str]] = None,
    stats_yaml_path: str | Path | None = None,
    metrics_yaml_path: str | Path | None = None,
    config: Optional[ExperimentCalculatorConfig] = None,
) -> str:
    from .repository import get_experiment, get_experiment_clients

    cfg = config or ExperimentCalculatorConfig.from_env()
    exp_info = get_experiment(exp_id, config=cfg)
    if exp_info.get("is_crm"):
        # The CRM report template has no charts.
        return ""
    selected_clients = _ordered_report_clients(
        get_experiment_clients(exp_info, list(clients) if clients is not None else None, config=cfg)
    )

    metrics_path = metrics_yaml_path or cfg.metrics_yaml_path
    stats_path = stats_yaml_path or cfg.stats_yaml_path
    metric_names = [metric_config.name for metric_config in _load_metric_table_configs(metrics_path)]
    stat_names = [stats_config.name for stats_config in _load_metric_table_configs(stats_path)]
    client_rows = {
        client: {
            "metrics": get_experiment_confluence_table_data(
                exp_id, clients=[client], segments=segments, metrics=metric_names, config=cfg
            ),
            "stats": get_experiment_stats_confluence_table_data(
                exp_id, clients=[client], segments=segments, metrics=stat_names, config=cfg
            ),
        }
        for client in selected_clients
    }
    return build_experiment_confluence_charts_code(
        client_rows,
        metrics_yaml_path=metrics_path,
        stats_yaml_path=stats_path,
    )


def build_experiment_confluence_report_code(
    exp_id: int,
    *,
    date_start: Any,
    date_end: Any,
    exposure_event: str,
    forecast_code: str,
    client_blocks: Mapping[str, Mapping[str, str]],
    design_reality_check_code: str = "",
    separate_charts: bool = False,
) -> str:
    # separate_charts changes the layout only: client_blocks must already come without charts.
    build_client_body = _build_separate_report_client_body if separate_charts else _build_report_client_body
    body_blocks = [
        _date_range_paragraph(date_start, date_end),
        _paragraph(_strong_text("Exposure event: ") + escape(str(exposure_event))),
        _heading(2, "Decision"),
        _heading(3, "Next steps"),
        forecast_code,
        _ui_expand("Design vs Reality check", design_reality_check_code),
        _heading(2, "Significance analysis"),
    ]

    for client in _ordered_report_clients(client_blocks):
        sections = client_blocks[client]
        body_blocks.append(_ui_expand(str(client), build_client_body(sections)))

    body_blocks.append(_heading(2, "Insights"))
    return _ui_expand(f"#{int(exp_id)}", "\n".join(body_blocks), expanded=True)


def build_experiment_confluence_charts_code(
    client_rows: Mapping[str, Mapping[str, pd.DataFrame | Iterable[Mapping[str, Any]] | None]],
    *,
    metrics_yaml_path: str | Path | None = None,
    stats_yaml_path: str | Path | None = None,
) -> str:
    cfg = ExperimentCalculatorConfig.from_env()
    client_blocks = []
    for client in _ordered_report_clients(client_rows):
        client_body = _build_charts_client_body(
            client_rows[client] or {},
            metrics_yaml_path=metrics_yaml_path or cfg.metrics_yaml_path,
            stats_yaml_path=stats_yaml_path or cfg.stats_yaml_path,
        )
        if client_body:
            client_blocks.append(_ui_expand(client, client_body))
    return "\n".join(client_blocks)


def build_experiment_confluence_table_code(
    rows: pd.DataFrame | Iterable[Mapping[str, Any]],
    *,
    metrics_yaml_path: str | Path | None = None,
    domain: str = "monetization",
    subdomain: str | None = None,
    thousands_separator: bool = True,
) -> str:
    cfg = ExperimentCalculatorConfig.from_env()
    table_html = _build_experiment_confluence_table_body(
        rows,
        metrics_yaml_path=metrics_yaml_path or cfg.metrics_yaml_path,
        domain=domain,
        subdomain=subdomain,
        thousands_separator=thousands_separator,
    )
    return table_html or _rollout_impact_table("")


def build_experiment_stats_confluence_table_code(
    rows: pd.DataFrame | Iterable[Mapping[str, Any]],
    *,
    stats_yaml_path: str | Path | None = None,
    domain: str = "monetization",
    subdomain: str | None = None,
    thousands_separator: bool = True,
) -> str:
    cfg = ExperimentCalculatorConfig.from_env()
    table_html = _build_experiment_stats_confluence_table_body(
        rows,
        stats_yaml_path=stats_yaml_path or cfg.stats_yaml_path,
        domain=domain,
        subdomain=subdomain,
        thousands_separator=thousands_separator,
    )
    return _ui_expand("Stats", table_html or _table([]))


def get_design_reality_check_confluence_table_code(
    exp_id: int,
    design_rows: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
    *,
    clients: Optional[Sequence[str]] = None,
    config: Optional[ExperimentCalculatorConfig] = None,
    thousands_separator: bool = True,
    srm_alpha: float = 0.001,
) -> str:
    from .repository import get_experiment, get_experiment_clients

    cfg = config or ExperimentCalculatorConfig.from_env()
    exp_info = get_experiment(exp_id, config=cfg)
    selected_clients = _ordered_report_clients(
        get_experiment_clients(exp_info, list(clients) if clients is not None else None, config=cfg)
    )
    variations = list(range(1, int(exp_info.get("variations") or 0) + 1))
    experiment_rows = get_experiment_stats_confluence_table_data(
        exp_id,
        clients=selected_clients,
        segments=[TOTAL_SEGMENT],
        metrics=["members"],
        config=cfg,
    )
    return build_design_reality_check_confluence_table_code(
        experiment_rows,
        design_rows,
        clients=selected_clients,
        variations=variations,
        actual_duration_days=_experiment_duration_days(exp_info),
        thousands_separator=thousands_separator,
        srm_alpha=srm_alpha,
    )


def build_design_reality_check_confluence_table_code(
    experiment_rows: pd.DataFrame | Iterable[Mapping[str, Any]],
    design_rows: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
    *,
    clients: Optional[Sequence[str]] = None,
    variations: Optional[Sequence[Any]] = None,
    actual_duration_days: Any = None,
    thousands_separator: bool = True,
    srm_alpha: float = 0.001,
) -> str:
    experiment_df = _prepare_design_reality_experiment_rows(experiment_rows)
    design_by_client = _prepare_design_reality_design_rows(design_rows)
    variation_values = _design_reality_variations(experiment_df, variations)
    client_values = _design_reality_clients(experiment_df, design_by_client, clients)
    if not client_values:
        return _table([])

    rows = [
        _design_reality_header_row(variation_values),
        _design_reality_variations_header_row(variation_values),
    ]
    for client in client_values:
        rows.extend(
            _design_reality_client_rows(
                client,
                design_by_client.get(client, {}),
                experiment_df[experiment_df["client"] == client].copy(),
                variation_values,
                actual_duration_days=actual_duration_days,
                thousands_separator=thousands_separator,
                srm_alpha=srm_alpha,
            )
        )
    return _table(rows, header_row_count=2)


def build_rollout_impact_confluence_table_code(
    stats_rows: pd.DataFrame | Iterable[Mapping[str, Any]],
    impact_rows: pd.DataFrame | Iterable[Mapping[str, Any]],
    *,
    metric_rows: pd.DataFrame | Iterable[Mapping[str, Any]] | None = None,
    stats: Optional[Sequence[str]] = None,
    segment_name: str = TOTAL_SEGMENT,
    stats_yaml_path: str | Path | None = None,
    metrics_yaml_path: str | Path | None = None,
    domain: str = "monetization",
    subdomain: str | None = None,
    thousands_separator: bool = True,
) -> str:
    df = _prepare_stats_table_rows(stats_rows)
    impact_df = _prepare_rollout_impact_rows(impact_rows)
    metric_df = _prepare_rollout_impact_metric_rows(metric_rows)
    cfg = ExperimentCalculatorConfig.from_env()
    stats_configs = _load_metric_table_configs(stats_yaml_path or cfg.stats_yaml_path, domain=domain, subdomain=subdomain)
    significance_configs = _rollout_impact_significance_metric_configs(
        metrics_yaml_path or cfg.metrics_yaml_path,
        domain=domain,
        subdomain=subdomain,
    )
    metric_configs = _rollout_impact_metric_configs(df, stats_configs, stats)

    if df.empty or not metric_configs:
        return _rollout_impact_table("")

    df = df[df["segment"] == str(segment_name)].copy()
    latest_df = _latest_stats_rows_by_client(df)
    metric_df = metric_df[metric_df["segment"] == str(segment_name)].copy()
    latest_metric_df = _latest_metric_rows_by_client(metric_df)
    variations = _rollout_impact_variations(latest_df)
    if latest_df.empty or not variations:
        return _rollout_impact_table("")

    if impact_df.empty:
        impact_clients = _ordered_values(latest_df["client"])
        impact_df = pd.DataFrame({
            "client": impact_clients,
            "expected_affected_users": [None] * len(impact_clients),
        })

    clients = _rollout_impact_clients(latest_df, impact_df)
    if not clients:
        return _table([])

    row_specs = _rollout_impact_row_specs(variations)
    table_height = 2 + len(row_specs)
    blocks = [
        _prepare_rollout_impact_client_block(
            client,
            latest_df[latest_df["client"] == client].copy(),
            latest_metric_df[latest_metric_df["client"] == client].copy(),
            impact_df,
            metric_configs,
            significance_configs,
            row_specs,
            include_row_names=client_index == 0,
            thousands_separator=thousands_separator,
        )
        for client_index, client in enumerate(clients)
    ]

    header_row_count = 2
    rows = []
    for row_index in range(table_height):
        cells = []
        for block_index, block in enumerate(blocks):
            if block_index > 0:
                separator = _design_separator_cell_for_row(row_index, header_row_count, table_height)
                if separator is not None:
                    cells.append(separator)
            cells.extend(block[row_index])
        rows.append(_row(cells))

    return _rollout_impact_table(_table(rows, header_row_count=header_row_count))


def _get_report_metric_table_code(
    exp_id: int,
    *,
    client: str,
    segments: Optional[Sequence[str]],
    metrics_yaml_path: str | Path,
    domain: str,
    subdomain: str | None,
    config: ExperimentCalculatorConfig,
    thousands_separator: bool,
    include_charts: bool = True,
) -> str:
    metric_configs = _load_metric_table_configs(metrics_yaml_path, domain=domain, subdomain=subdomain)
    if not metric_configs:
        return ""

    rows = get_experiment_confluence_table_data(
        exp_id,
        clients=[client],
        segments=segments,
        metrics=[metric_config.name for metric_config in metric_configs],
        config=config,
    )
    return _build_experiment_confluence_table_body(
        rows,
        metrics_yaml_path=metrics_yaml_path,
        domain=domain,
        subdomain=subdomain,
        thousands_separator=thousands_separator,
        include_charts=include_charts,
    )


def _get_report_stats_table_code(
    exp_id: int,
    *,
    client: str,
    segments: Optional[Sequence[str]],
    stats_yaml_path: str | Path,
    domain: str,
    subdomain: str | None,
    config: ExperimentCalculatorConfig,
    thousands_separator: bool,
    include_charts: bool = True,
) -> str:
    stats_configs = _load_metric_table_configs(stats_yaml_path, domain=domain, subdomain=subdomain)
    if not stats_configs:
        return ""

    rows = get_experiment_stats_confluence_table_data(
        exp_id,
        clients=[client],
        segments=segments,
        metrics=[stats_config.name for stats_config in stats_configs],
        config=config,
    )
    return _build_experiment_stats_confluence_table_body(
        rows,
        stats_yaml_path=stats_yaml_path,
        domain=domain,
        subdomain=subdomain,
        thousands_separator=thousands_separator,
        include_charts=include_charts,
    )


def _build_experiment_confluence_table_body(
    rows: pd.DataFrame | Iterable[Mapping[str, Any]],
    *,
    metrics_yaml_path: str | Path,
    domain: str,
    subdomain: str | None,
    thousands_separator: bool,
    include_charts: bool = True,
) -> str:
    df = _prepare_table_rows(rows)
    metric_configs = _load_metric_table_configs(metrics_yaml_path, domain=domain, subdomain=subdomain)

    if df.empty or not metric_configs:
        return ""

    client_names = _ordered_values(df["client"])
    client_blocks = []
    for client in client_names:
        client_df = df[df["client"] == client].copy()
        table_html = _build_client_table(
            client_df,
            metric_configs,
            thousands_separator=thousands_separator,
            include_charts=include_charts,
        )
        if not table_html:
            continue
        if len(client_names) > 1:
            client_blocks.append(_ui_expand(str(client), table_html))
        else:
            client_blocks.append(table_html)

    return "\n".join(client_blocks)


def _build_experiment_stats_confluence_table_body(
    rows: pd.DataFrame | Iterable[Mapping[str, Any]],
    *,
    stats_yaml_path: str | Path,
    domain: str,
    subdomain: str | None,
    thousands_separator: bool,
    include_charts: bool = True,
) -> str:
    df = _prepare_stats_table_rows(rows)
    stats_configs = _load_metric_table_configs(stats_yaml_path, domain=domain, subdomain=subdomain)

    if df.empty or not stats_configs:
        return ""

    client_names = _ordered_values(df["client"])
    client_blocks = []
    for client in client_names:
        client_df = df[df["client"] == client].copy()
        table_html = _build_stats_client_table(
            client_df,
            stats_configs,
            thousands_separator=thousands_separator,
            include_charts=include_charts,
        )
        if not table_html:
            continue
        if len(client_names) > 1:
            client_blocks.append(_ui_expand(str(client), table_html))
        else:
            client_blocks.append(table_html)

    return "\n".join(client_blocks)


def build_design_confluence_table_code(
    platform_frames: Mapping[str, pd.DataFrame],
    *,
    thousands_separator: bool = True,
) -> str:
    blocks = []
    for platform_index, (platform, df) in enumerate(platform_frames.items()):
        blocks.append(
            _prepare_design_platform_block(
                str(platform),
                df,
                include_row_names=platform_index == 0,
                thousands_separator=thousands_separator,
            )
        )
    if not blocks:
        return _table([])

    table_height = len(DESIGN_TABLE_COLUMNS) + 5
    header_row_count = 3
    rows = []
    for row_index in range(table_height):
        cells = []
        for block_index, block in enumerate(blocks):
            if block_index > 0:
                separator = _design_separator_cell_for_row(row_index, header_row_count, table_height)
                if separator is not None:
                    cells.append(separator)
            cells.extend(block[row_index])
        rows.append(_row(cells))

    return _table(rows, header_row_count=header_row_count)


def _prepare_design_reality_experiment_rows(rows: pd.DataFrame | Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    df = rows.copy() if isinstance(rows, pd.DataFrame) else pd.DataFrame(list(rows))
    if df.empty:
        return pd.DataFrame(columns=["client", "variation", "sample_size"])

    if "metric" in df.columns:
        df = df[df["metric"].astype(str) == "members"].copy()
    if "segment" in df.columns:
        df = df[df["segment"].astype(str) == TOTAL_SEGMENT].copy()

    if "sample_size" not in df.columns:
        if "value" not in df.columns:
            raise ValueError("Missing Design vs Reality experiment column: sample_size")
        df["sample_size"] = df["value"]

    missing_columns = {"client", "variation", "sample_size"}.difference(df.columns)
    if missing_columns:
        missing_columns_str = ", ".join(sorted(missing_columns))
        raise ValueError(f"Missing Design vs Reality experiment columns: {missing_columns_str}")

    df["client"] = df["client"].astype(str)
    df["variation"] = df["variation"].map(_normalize_variation_value)
    df["sample_size"] = pd.to_numeric(df["sample_size"], errors="coerce")
    if "dt" in df.columns:
        df["dt"] = pd.to_datetime(df["dt"], errors="coerce")
        df = (
            df.sort_values("dt")
            .groupby(["client", "variation"], as_index=False, dropna=False)
            .tail(1)
            .reset_index(drop=True)
        )
    return df[["client", "variation", "sample_size"]].reset_index(drop=True)


def _prepare_design_reality_design_rows(
    rows: Mapping[str, Mapping[str, Any]] | Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    if isinstance(rows, Mapping):
        items = [
            {"client": client, **dict(values)}
            for client, values in rows.items()
            if isinstance(values, Mapping)
        ]
    else:
        items = [dict(item) for item in rows]

    result = {}
    for item in items:
        client = _first_present_value(item, "client", "platform", "Platform")
        if client is None:
            continue
        result[str(client)] = {
            "duration_days": _first_present_value(
                item,
                "Duration (days)",
                "duration_days",
                "duration",
                "days",
            ),
            "sample_size": _first_present_value(
                item,
                "Sample size",
                "Sample size (per variation)",
                "sample_size",
                "sample_size_per_variation",
                "sample",
            ),
        }
    return result


def _design_reality_variations(df: pd.DataFrame, variations: Optional[Sequence[Any]]) -> list[Any]:
    if variations is not None:
        values = [_normalize_variation_value(variation) for variation in variations]
    else:
        values = df["variation"].dropna().drop_duplicates().tolist()
    return sorted(values, key=_variation_sort_key)


def _design_reality_clients(
    df: pd.DataFrame,
    design_by_client: Mapping[str, Mapping[str, Any]],
    clients: Optional[Sequence[str]],
) -> list[str]:
    if clients is not None:
        return _ordered_report_clients(clients)

    result = []
    for client in [*design_by_client.keys(), *df["client"].dropna().astype(str).drop_duplicates().tolist()]:
        if client not in result:
            result.append(client)
    return _ordered_report_clients(result)


def _design_reality_header_row(variations: Sequence[Any]) -> str:
    sample_colspan = max(len(variations), 1)
    return _row([
        _cell("Platform", background=HEADER_COLOR, bold=True, rowspan=2, align="left"),
        _cell("Type", background=HEADER_COLOR, bold=True, rowspan=2, align="left"),
        _cell("Duration (days)", background=HEADER_COLOR, bold=True, rowspan=2, align="left"),
        _cell("Sample size", background=HEADER_COLOR, bold=True, colspan=sample_colspan, align="left"),
        _cell("Other", background=HEADER_COLOR, bold=True, rowspan=2, align="left"),
    ])


def _design_reality_variations_header_row(variations: Sequence[Any]) -> str:
    values = variations or [""]
    return _row([
        _cell(_design_reality_variation_label(variation), background=HEADER_COLOR, bold=True, align="left")
        for variation in values
    ])


def _design_reality_client_rows(
    client: str,
    design: Mapping[str, Any],
    experiment_df: pd.DataFrame,
    variations: Sequence[Any],
    *,
    actual_duration_days: Any,
    thousands_separator: bool,
    srm_alpha: float,
) -> list[str]:
    variation_values = list(variations) or [""]
    design_duration = _design_reality_design_number(design, "duration_days")
    design_sample_size = _design_reality_design_number(design, "sample_size")
    actual_duration = _number_or_none(actual_duration_days)
    experiment_samples = {
        row["variation"]: _number_or_none(row["sample_size"])
        for _, row in experiment_df.iterrows()
    }
    sample_values = [experiment_samples.get(variation) for variation in variation_values]
    duration_check_selected = (
        actual_duration is not None
        and design_duration is not None
        and actual_duration >= design_duration
    )
    balance_check_selected = _design_reality_srm_passed(sample_values, srm_alpha=srm_alpha)

    design_cells = [
        _cell(client, background=HEADER_COLOR, bold=True, rowspan=3, align="left"),
        _row_header_cell("Design"),
        _cell(_format_design_reality_number(design_duration, thousands_separator=thousands_separator)),
    ]
    design_cells.extend(
        _cell(_format_design_reality_number(design_sample_size, thousands_separator=thousands_separator))
        for _ in variation_values
    )
    design_cells.append(_design_reality_other_cell())

    experiment_cells = [
        _row_header_cell("Experiment"),
        _cell(_format_design_reality_number(actual_duration, thousands_separator=thousands_separator)),
    ]
    experiment_cells.extend(
        _cell(_format_design_reality_number(experiment_samples.get(variation), thousands_separator=thousands_separator))
        for variation in variation_values
    )

    checks_cells = [
        _row_header_cell("Checks"),
        _checkbox_cell(DESIGN_REALITY_DURATION_CHECK, duration_check_selected),
        _checkbox_cell(DESIGN_REALITY_BALANCE_CHECK, balance_check_selected, colspan=len(variation_values)),
    ]

    return [
        _row(design_cells),
        _row(experiment_cells),
        _row(checks_cells),
    ]


def _design_reality_variation_label(variation: Any) -> str:
    if str(variation) == "1":
        return "control"
    if variation == "":
        return ""
    return f"variation {_format_variation(variation)}"


def _design_reality_other_cell() -> str:
    return _cell(
        _checkbox_list([
            (DESIGN_REALITY_NO_BUGS_CHECK, True),
            (DESIGN_REALITY_NO_EXTERNAL_EFFECTS_CHECK, True),
        ]),
        rowspan=3,
        raw=True,
        align="left",
    )


def _design_reality_design_number(design: Mapping[str, Any], key: str) -> float:
    value = _number_or_none(design.get(key))
    return 0 if value is None else value


def _checkbox_cell(label: str, selected: bool, *, colspan: int | None = None) -> str:
    return _cell(
        _checkbox_list([(label, selected)]),
        colspan=colspan,
        raw=True,
        align="left",
    )


def _checkbox_list(items: Sequence[tuple[str, bool]]) -> str:
    task_items = []
    for label, selected in items:
        task_items.extend([
            "  <ac:task>",
            f"    <ac:task-id>{uuid.uuid4()}</ac:task-id>",
            f"    <ac:task-status>{'complete' if selected else 'incomplete'}</ac:task-status>",
            f"    <ac:task-body>{escape(label)}</ac:task-body>",
            "  </ac:task>",
        ])
    return "\n".join([
        "<ac:task-list>",
        *task_items,
        "</ac:task-list>",
    ])


def _design_reality_srm_passed(sample_values: Sequence[float | None], *, srm_alpha: float) -> bool:
    observed = [
        float(value)
        for value in sample_values
        if value is not None and math.isfinite(float(value))
    ]
    if len(observed) != len(sample_values) or len(observed) < 2:
        return False
    if any(value < 0 for value in observed) or sum(observed) <= 0:
        return False

    expected = [sum(observed) / len(observed)] * len(observed)
    pvalue = float(scipy_stats.chisquare(f_obs=observed, f_exp=expected).pvalue)
    return pvalue >= float(srm_alpha)


def _format_design_reality_number(value: Any, *, thousands_separator: bool) -> str:
    return format_integer_value(value, thousands_separator=thousands_separator)


def _first_present_value(values: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in values:
            return values[key]
    return None


def _build_client_table(
    df: pd.DataFrame,
    metric_configs: list[_MetricTableConfig],
    *,
    thousands_separator: bool,
    include_charts: bool = True,
) -> str:
    metric_names = set(df["metric"])
    metric_configs = [metric_config for metric_config in metric_configs if metric_config.name in metric_names]
    if not metric_configs:
        return ""

    rows = []
    segment_names = _ordered_segments(df["segment"])
    header_row_count = 2 if segment_names and segment_names[0] != TOTAL_SEGMENT else 1
    for segment_index, segment in enumerate(segment_names):
        segment_df = df[df["segment"] == segment].copy()
        if segment_index > 0 or segment != TOTAL_SEGMENT:
            rows.append(_segment_row(str(segment), len(metric_configs) + 1))
        rows.extend(
            _build_segment_rows(
                segment_df,
                metric_configs,
                thousands_separator=thousands_separator,
                include_charts=include_charts,
            )
        )
    return _table(rows, header_row_count=header_row_count)


def _build_stats_client_table(
    df: pd.DataFrame,
    stats_configs: list[_MetricTableConfig],
    *,
    thousands_separator: bool,
    include_charts: bool = True,
) -> str:
    metric_names = set(df["metric"])
    stats_configs = [stats_config for stats_config in stats_configs if stats_config.name in metric_names]
    if not stats_configs:
        return ""

    rows = []
    segment_names = _ordered_segments(df["segment"])
    header_row_count = 2 if segment_names and segment_names[0] != TOTAL_SEGMENT else 1
    for segment_index, segment in enumerate(segment_names):
        segment_df = df[df["segment"] == segment].copy()
        if segment_index > 0 or segment != TOTAL_SEGMENT:
            rows.append(_segment_row(str(segment), len(stats_configs) + 1))
        rows.extend(
            _build_stats_segment_rows(
                segment_df,
                stats_configs,
                thousands_separator=thousands_separator,
                include_charts=include_charts,
            )
        )
    return _table(rows, header_row_count=header_row_count)


def _build_segment_rows(
    df: pd.DataFrame,
    metric_configs: list[_MetricTableConfig],
    *,
    thousands_separator: bool,
    include_charts: bool = True,
) -> list[str]:
    latest_df = _latest_rows(df)
    test_variations = _test_variations(latest_df)

    rows = [_header_row(metric_configs)]
    rows.append(_control_row(latest_df, metric_configs, thousands_separator=thousands_separator))

    for test_variation in test_variations:
        rows.append(
            _test_variation_row(
                latest_df,
                metric_configs,
                test_variation,
                thousands_separator=thousands_separator,
            )
        )
        rows.append(
            _lift_row(
                latest_df,
                metric_configs,
                test_variation,
                thousands_separator=thousands_separator,
            )
        )
        rows.append(
            _pvalue_row(
                latest_df,
                metric_configs,
                test_variation,
                thousands_separator=thousands_separator,
            )
        )

    if include_charts:
        rows.append(_cumulatives_row(df, metric_configs))
    return rows


def _build_stats_segment_rows(
    df: pd.DataFrame,
    stats_configs: list[_MetricTableConfig],
    *,
    thousands_separator: bool,
    include_charts: bool = True,
) -> list[str]:
    latest_df = _latest_stats_rows(df)
    variations = _stat_variations(latest_df)

    rows = [_header_row(stats_configs)]
    if any(str(variation) == "1" for variation in variations):
        rows.append(_stats_variation_row(latest_df, stats_configs, 1, "Control", thousands_separator=thousands_separator))

    for variation in variations:
        if str(variation) == "1":
            continue
        rows.append(
            _stats_variation_row(
                latest_df,
                stats_configs,
                variation,
                f"Variation {_format_variation(variation)}",
                thousands_separator=thousands_separator,
            )
        )

    if include_charts:
        rows.append(_stats_cumulatives_row(df, stats_configs))
    return rows


def _header_row(metric_configs: list[_MetricTableConfig]) -> str:
    cells = [_cell("Variation", background=HEADER_COLOR, bold=True, align="left")]
    cells.extend(
        _cell(metric_config.display_name, background=HEADER_COLOR, bold=True, align="left")
        for metric_config in metric_configs
    )
    return _row(cells)


def _stats_variation_row(
    df: pd.DataFrame,
    stats_configs: list[_MetricTableConfig],
    variation: Any,
    row_label: str,
    *,
    thousands_separator: bool,
) -> str:
    cells = [_row_header_cell(row_label)]
    for stats_config in stats_configs:
        row = _latest_stats_metric_row(df, stats_config.name, variation)
        cells.append(
            _cell(
                _format_stats_table_value(
                    _row_number(row, "value"),
                    stats_config,
                    thousands_separator=thousands_separator,
                )
            )
        )
    return _row(cells)


def _control_row(
    df: pd.DataFrame,
    metric_configs: list[_MetricTableConfig],
    *,
    thousands_separator: bool,
) -> str:
    cells = [_row_header_cell("Control")]
    for metric_config in metric_configs:
        metric_rows = df[df["metric"] == metric_config.name]
        cells.append(
            _cell(
                _format_metric_table_value(
                    _first_number(metric_rows, "mean_0"),
                    metric_config,
                    thousands_separator=thousands_separator,
                )
            )
        )
    return _row(cells)


def _test_variation_row(
    df: pd.DataFrame,
    metric_configs: list[_MetricTableConfig],
    test_variation: Any,
    *,
    thousands_separator: bool,
) -> str:
    cells = [_row_header_cell(f"Variation {_format_variation(test_variation)}")]
    for metric_config in metric_configs:
        row = _latest_metric_pair_row(df, metric_config.name, test_variation)
        cells.append(
            _cell(
                _format_metric_table_value(
                    _row_number(row, "mean_1"),
                    metric_config,
                    thousands_separator=thousands_separator,
                )
            )
        )
    return _row(cells)


def _lift_row(
    df: pd.DataFrame,
    metric_configs: list[_MetricTableConfig],
    test_variation: Any,
    *,
    thousands_separator: bool,
) -> str:
    cells = [_row_header_cell("diff, %")]
    for metric_config in metric_configs:
        row = _latest_metric_pair_row(df, metric_config.name, test_variation)
        cells.append(
            _cell(
                _format_diff_percent(
                    _row_number(row, "lift"),
                    thousands_separator=thousands_separator,
                )
            )
        )
    return _row(cells)


def _pvalue_row(
    df: pd.DataFrame,
    metric_configs: list[_MetricTableConfig],
    test_variation: Any,
    *,
    thousands_separator: bool,
) -> str:
    cells = [_row_header_cell("pvalue")]
    for metric_config in metric_configs:
        row = _latest_metric_pair_row(df, metric_config.name, test_variation)
        pvalue = _row_number(row, "pvalue")
        lift = _row_number(row, "lift")
        cells.append(
            _cell(
                _format_pvalue(pvalue, thousands_separator=thousands_separator),
                background=_pvalue_background(pvalue, lift, metric_config.positive),
            )
        )
    return _row(cells)


def _cumulatives_row(df: pd.DataFrame, metric_configs: list[_MetricTableConfig]) -> str:
    cells = [_row_header_cell("cumulatives")]
    for metric_config in metric_configs:
        cells.append(_charts_cell(_metric_chart_codes(df, metric_config)))
    return _row(cells)


def _stats_cumulatives_row(df: pd.DataFrame, stats_configs: list[_MetricTableConfig]) -> str:
    cells = [_row_header_cell("cumulatives")]
    for stats_config in stats_configs:
        cells.append(_charts_cell(_stat_chart_codes(df, stats_config)))
    return _row(cells)


def _metric_chart_codes(df: pd.DataFrame, metric_config: _MetricTableConfig) -> list[str]:
    metric_rows = df[df["metric"] == metric_config.name]
    if metric_rows.empty:
        return []
    return [
        build_metric_confluence_chart_code(metric_rows, metric_config.name),
        build_metric_confluence_lift_chart_code(metric_rows, metric_config.name),
    ]


def _stat_chart_codes(df: pd.DataFrame, stats_config: _MetricTableConfig) -> list[str]:
    metric_rows = df[df["metric"] == stats_config.name]
    if metric_rows.empty:
        return []
    return [build_stat_confluence_chart_code(metric_rows, stats_config.name)]


def _charts_cell(chart_codes: Sequence[str]) -> str:
    return _cell("\n".join(chart_codes), raw=True) if chart_codes else _cell("")


def _build_charts_client_body(
    rows: Mapping[str, pd.DataFrame | Iterable[Mapping[str, Any]] | None],
    *,
    metrics_yaml_path: str | Path,
    stats_yaml_path: str | Path,
) -> str:
    metric_rows, stats_rows = rows.get("metrics"), rows.get("stats")
    metrics_df = _prepare_table_rows([] if metric_rows is None else metric_rows)
    stats_df = _prepare_stats_table_rows([] if stats_rows is None else stats_rows)

    section_blocks = []
    for section in _REPORT_SECTIONS:
        scope = {"domain": section.domain, "subdomain": section.subdomain}
        metrics_body = _build_charts_table_body(
            metrics_df,
            _load_metric_table_configs(metrics_yaml_path, **scope),
            METRIC_CHARTS_COLUMNS,
            _metric_chart_codes,
        )
        stats_body = _build_charts_table_body(
            stats_df,
            _load_metric_table_configs(stats_yaml_path, **scope),
            STATS_CHARTS_COLUMNS,
            _stat_chart_codes,
        )
        section_body = _join_report_blocks([
            _report_labeled_table(section.metrics_label, metrics_body) if metrics_body else "",
            _report_labeled_table(section.stats_label, stats_body) if stats_body else "",
        ])
        if section_body:
            section_blocks.append(_ui_expand(section.title, section_body))
    return "\n".join(section_blocks)


def _build_charts_table_body(
    df: pd.DataFrame,
    item_configs: list[_MetricTableConfig],
    columns: Sequence[str],
    chart_codes: Callable[[pd.DataFrame, _MetricTableConfig], list[str]],
) -> str:
    df = df[df["metric"].isin([item_config.name for item_config in item_configs])]
    client_names = _ordered_values(df["client"])
    client_blocks = []
    for client in client_names:
        table_html = _build_charts_client_table(df[df["client"] == client], item_configs, columns, chart_codes)
        client_blocks.append(_ui_expand(str(client), table_html) if len(client_names) > 1 else table_html)
    return "\n".join(client_blocks)


def _build_charts_client_table(
    df: pd.DataFrame,
    item_configs: list[_MetricTableConfig],
    columns: Sequence[str],
    chart_codes: Callable[[pd.DataFrame, _MetricTableConfig], list[str]],
) -> str:
    item_names = set(df["metric"])
    item_configs = [item_config for item_config in item_configs if item_config.name in item_names]
    header_row = _row([_cell(column, background=HEADER_COLOR, bold=True, align="left") for column in columns])

    rows = []
    segment_names = _ordered_segments(df["segment"])
    for segment in segment_names:
        segment_df = df[df["segment"] == segment]
        if segment != TOTAL_SEGMENT:
            rows.append(_segment_row(str(segment), len(columns)))
        rows.append(header_row)
        for item_config in item_configs:
            chart_cells = [_charts_cell([code]) for code in chart_codes(segment_df, item_config)]
            empty_cells = [_charts_cell([])] * (len(columns) - 1)
            rows.append(_row([_row_header_cell(item_config.display_name), *(chart_cells or empty_cells)]))
    return _table(rows, header_row_count=1 if segment_names[0] == TOTAL_SEGMENT else 2)


def _prepare_rollout_impact_client_block(
    client: str,
    df: pd.DataFrame,
    metric_df: pd.DataFrame,
    impact_df: pd.DataFrame,
    metric_configs: list[_MetricTableConfig],
    significance_configs: Mapping[str, _MetricTableConfig],
    row_specs: list[tuple[str, Any]],
    *,
    include_row_names: bool,
    thousands_separator: bool,
) -> list[list[str]]:
    value_column_count = len(metric_configs) + 1
    expected_users = _rollout_impact_expected_users(impact_df, client)
    control_values = {
        metric_config.name: _rollout_impact_metric_estimate(df, metric_config.name, 1, expected_users)
        for metric_config in metric_configs
    }

    rows = []
    client_header_cells = [_cell("", background=HEADER_COLOR, bold=True, align="left")] if include_row_names else []
    client_header_cells.append(
        _cell(
            _format_rollout_client_name(client),
            background=HEADER_COLOR,
            bold=True,
            colspan=value_column_count,
            align="center",
        )
    )
    rows.append(client_header_cells)

    column_header_cells = [_row_header_cell("Variations")] if include_row_names else []
    column_header_cells.append(
        _cell(ROLLOUT_IMPACT_EXPERIMENT_START_COLUMN, background=HEADER_COLOR, bold=True, align="right")
    )
    column_header_cells.extend(
        _cell(metric_config.display_name, background=HEADER_COLOR, bold=True, align="right")
        for metric_config in metric_configs
    )
    rows.append(column_header_cells)

    for row_type, variation in row_specs:
        cells = [_row_header_cell(_rollout_impact_row_label(row_type, variation))] if include_row_names else []
        cells.append(_rollout_impact_experiment_start_cell(row_type, expected_users, thousands_separator=thousands_separator))
        for metric_config in metric_configs:
            value = _rollout_impact_row_value(
                df,
                metric_config.name,
                variation,
                row_type,
                expected_users,
                control_values.get(metric_config.name),
            )
            background = _rollout_impact_diff_background(
                metric_df,
                metric_config.name,
                variation,
                row_type,
                significance_configs,
            )
            cells.append(
                _cell(
                    _format_stats_table_value(value, metric_config, thousands_separator=thousands_separator),
                    background=background,
                )
            )
        rows.append(cells)

    return rows


def _rollout_impact_table(body: str) -> str:
    return "\n".join([
        f"<h2>{escape(ROLLOUT_IMPACT_TITLE)}</h2>",
        body or _table([]),
    ])


def _rollout_impact_metric_estimate(
    df: pd.DataFrame,
    metric: str,
    variation: Any,
    expected_users: float | None,
) -> float | None:
    if expected_users is None:
        return None

    members = _rollout_impact_stat_value(df, ROLLOUT_IMPACT_MEMBERS_STAT, variation)
    metric_value = _rollout_impact_stat_value(df, metric, variation)
    if members in (None, 0) or metric_value is None:
        return None

    return metric_value / members * expected_users


def _rollout_impact_row_value(
    df: pd.DataFrame,
    metric: str,
    variation: Any,
    row_type: str,
    expected_users: float | None,
    control_value: float | None,
) -> float | None:
    if row_type != "diff":
        return _rollout_impact_metric_estimate(df, metric, variation, expected_users)

    test_value = _rollout_impact_metric_estimate(df, metric, variation, expected_users)
    if test_value is None or control_value is None:
        return None
    return test_value - control_value


def _rollout_impact_diff_background(
    metric_df: pd.DataFrame,
    stat_name: str,
    variation: Any,
    row_type: str,
    significance_configs: Mapping[str, _MetricTableConfig],
) -> str | None:
    if row_type != "diff" or metric_df.empty:
        return None

    significance_config = significance_configs.get(stat_name)
    if significance_config is None:
        return None

    row = _latest_metric_pair_row(metric_df, significance_config.name, variation)
    pvalue = _row_number(row, "pvalue")
    lift = _row_number(row, "lift")
    return _pvalue_background(pvalue, lift, significance_config.positive)


def _rollout_impact_stat_value(df: pd.DataFrame, metric: str, variation: Any) -> float | None:
    row = _latest_stats_metric_row(df, metric, variation)
    return _row_number(row, "value")


def _rollout_impact_experiment_start_cell(
    row_type: str,
    expected_users: float | None,
    *,
    thousands_separator: bool,
) -> str:
    if row_type == "diff":
        return _cell("")

    value = format_integer_value(expected_users, thousands_separator=thousands_separator)
    return _cell(value)


def _rollout_impact_metric_configs(
    df: pd.DataFrame,
    stats_configs: list[_MetricTableConfig],
    stats: Optional[Sequence[str]],
) -> list[_MetricTableConfig]:
    configs_by_name = {stats_config.name: stats_config for stats_config in stats_configs}
    if stats is None:
        stat_names = list(DEFAULT_ROLLOUT_IMPACT_STATS)
        if ROLLOUT_IMPACT_INSTALL_STAT in set(df["metric"].dropna().astype(str)):
            stat_names.append(ROLLOUT_IMPACT_INSTALL_STAT)
    else:
        stat_names = [str(stat) for stat in stats]

    requested = [configs_by_name[name] for name in stat_names if name in configs_by_name]
    return sorted(requested, key=lambda item: (item.table_position, item.source_index, item.name))


def _rollout_impact_query_stats(stats: Optional[Sequence[str]]) -> list[str]:
    stat_names = list(stats) if stats is not None else [
        *DEFAULT_ROLLOUT_IMPACT_STATS,
        ROLLOUT_IMPACT_INSTALL_STAT,
    ]
    result = [ROLLOUT_IMPACT_MEMBERS_STAT]
    for stat in stat_names:
        stat_name = str(stat)
        if stat_name not in result:
            result.append(stat_name)
    return result


def _rollout_impact_significance_metric_names(
    stats: Optional[Sequence[str]],
    significance_configs: Mapping[str, _MetricTableConfig],
) -> list[str]:
    stat_names = _rollout_impact_query_stats(stats)
    result = []
    for stat_name in stat_names:
        significance_config = significance_configs.get(stat_name)
        if significance_config is None or significance_config.name in result:
            continue
        result.append(significance_config.name)
    return result


def _rollout_impact_significance_metric_configs(
    metrics_yaml_path: str | Path,
    *,
    domain: str | None = None,
    subdomain: str | None = None,
) -> dict[str, _MetricTableConfig]:
    metrics_config = load_metrics_config(metrics_yaml_path)
    result: dict[str, _MetricTableConfig] = {}
    for metric_index, (metric_name, metric_items) in enumerate(metrics_config.items()):
        metric_config = normalize_metric_config(metric_items)
        if not config_enabled_for_domain(metric_config, domain):
            continue
        if not config_enabled_for_subdomain(metric_config, subdomain):
            continue
        if not config_included_in_summary(metric_config):
            continue
        numerator = str(metric_config.get("numerator") or "")
        table_position = int(metric_config.get("table_position") or 0)
        if not numerator or table_position <= 0:
            continue

        item = _MetricTableConfig(
            name=metric_name,
            display_name=str(metric_config.get("display_name") or metric_name),
            table_position=table_position,
            positive=bool(int(metric_config.get("positive", 1))),
            prefix=str(metric_config.get("prefix") or ""),
            suffix=str(metric_config.get("suffix") or ""),
            value_type=str(metric_config.get("type") or ""),
            source_index=metric_index,
        )
        if numerator not in result or _metric_config_sort_key(item) < _metric_config_sort_key(result[numerator]):
            result[numerator] = item

    return result


def _metric_config_sort_key(metric_config: _MetricTableConfig) -> tuple[int, int, str]:
    return (metric_config.table_position, metric_config.source_index, metric_config.name)


def _prepare_rollout_impact_rows(rows: pd.DataFrame | Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    if isinstance(rows, pd.DataFrame):
        df = rows.copy()
    elif isinstance(rows, Mapping):
        df = pd.DataFrame([
            {"client": client, "expected_affected_users": value}
            for client, value in rows.items()
        ])
    else:
        df = pd.DataFrame(list(rows))
    if df.empty:
        return pd.DataFrame(columns=["client", "expected_affected_users"])

    missing_columns = {"client"}.difference(df.columns)
    if missing_columns:
        missing_columns_str = ", ".join(sorted(missing_columns))
        raise ValueError(f"Missing rollout impact columns: {missing_columns_str}")

    if "expected_affected_users" not in df.columns:
        if {"average_daily_users", "experiment_share"}.issubset(df.columns):
            df["expected_affected_users"] = (
                pd.to_numeric(df["average_daily_users"], errors="coerce")
                * pd.to_numeric(df["experiment_share"], errors="coerce")
            )
        elif "users_per_day" in df.columns:
            df["expected_affected_users"] = df["users_per_day"]
        elif "daily_users" in df.columns:
            df["expected_affected_users"] = df["daily_users"]
        else:
            raise ValueError("Missing rollout impact column: expected_affected_users")

    df["client"] = df["client"].astype(str)
    df["expected_affected_users"] = pd.to_numeric(df["expected_affected_users"], errors="coerce")
    return df[["client", "expected_affected_users"]].reset_index(drop=True)


def _prepare_rollout_impact_metric_rows(rows: pd.DataFrame | Iterable[Mapping[str, Any]] | None) -> pd.DataFrame:
    if rows is None:
        return pd.DataFrame(columns=[*TABLE_COLUMNS, "test_variation"])
    return _prepare_table_rows(rows)


def _latest_stats_rows_by_client(df: pd.DataFrame) -> pd.DataFrame:
    return (
        df.sort_values("dt")
        .groupby(["client", "segment", "metric", "variation"], as_index=False, dropna=False)
        .tail(1)
        .reset_index(drop=True)
    )


def _latest_metric_rows_by_client(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    return (
        df.sort_values("dt")
        .groupby(["client", "segment", "metric", "variation_pair"], as_index=False, dropna=False)
        .tail(1)
        .reset_index(drop=True)
    )


def _rollout_impact_variations(df: pd.DataFrame) -> list[Any]:
    variations = _stat_variations(df)
    control_values = [variation for variation in variations if str(variation) == "1"]
    test_values = [variation for variation in variations if str(variation) != "1"]
    return control_values + test_values


def _rollout_impact_row_specs(variations: Sequence[Any]) -> list[tuple[str, Any]]:
    rows = []
    if any(str(variation) == "1" for variation in variations):
        rows.append(("control", 1))

    for variation in variations:
        if str(variation) == "1":
            continue
        rows.append(("variation", variation))
        rows.append(("diff", variation))
    return rows


def _rollout_impact_clients(stats_df: pd.DataFrame, impact_df: pd.DataFrame) -> list[str]:
    result = []
    for client in _ordered_values(impact_df["client"]):
        client_text = str(client)
        if client_text not in result:
            result.append(client_text)
    for client in _ordered_values(stats_df["client"]):
        client_text = str(client)
        if client_text not in result:
            result.append(client_text)
    return sorted(result, key=_rollout_impact_client_sort_key)


def _rollout_impact_client_sort_key(client: str) -> tuple[int, int, str]:
    client_text = str(client)
    ordered_clients = {client: (index, 0) for index, client in enumerate(CLIENT_SORT_ORDER)}
    group, priority = ordered_clients.get(client_text, (len(CLIENT_SORT_ORDER), 0))
    return (group, priority, client_text)


def _ordered_report_clients(clients: Iterable[Any]) -> list[str]:
    result = []
    for client in clients:
        client_text = str(client)
        if client_text not in result:
            result.append(client_text)
    return sorted(result, key=_report_client_sort_key)


def _expand_report_query_clients(
    exp_id: int,
    clients: Optional[Sequence[str]],
    *,
    config: ExperimentCalculatorConfig,
) -> Optional[list[str]]:
    if clients is None:
        return None

    from .bandit import BANDIT_OUTPUT_EXP_ID_BASE
    from .repository import UG_WEB_BANDIT_CLIENT, get_experiment, get_experiment_clients

    # A bandit cohort has exactly one calculation client and no admin registry
    # row to expand from; its result partitions use a reserved negative id.
    if UG_WEB_BANDIT_CLIENT in {str(client) for client in clients} or int(exp_id) <= BANDIT_OUTPUT_EXP_ID_BASE:
        return [str(client) for client in clients]

    exp_info = get_experiment(exp_id, config=config)
    return get_experiment_clients(exp_info, list(clients), config=config)


def _report_client_sort_key(client: str) -> tuple[int, int, str]:
    client_text = str(client)
    if client_text in CLIENT_SORT_ORDER:
        return (0, CLIENT_SORT_ORDER.index(client_text), client_text)
    return (1, 0, client_text)


def _experiment_dates(exp_info: Mapping[str, Any]) -> tuple[datetime.date, datetime.date]:
    date_start_ts = int(exp_info["date_start"])
    date_end_ts = int(exp_info["date_end"])
    date_start = datetime.datetime.fromtimestamp(date_start_ts, datetime.timezone.utc).date()
    if date_end_ts <= date_start_ts:
        return date_start, datetime.datetime.now(datetime.timezone.utc).date()
    return date_start, datetime.datetime.fromtimestamp(date_end_ts, datetime.timezone.utc).date()


def _experiment_duration_days(exp_info: Mapping[str, Any]) -> int:
    date_start_ts = int(exp_info["date_start"])
    date_end_ts = int(exp_info["date_end"])
    if date_end_ts <= date_start_ts:
        date_end_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    return max(0, int(math.ceil((date_end_ts - date_start_ts) / 86400)))


def _rollout_impact_expected_users(impact_df: pd.DataFrame, client: str) -> float | None:
    rows = impact_df[impact_df["client"] == str(client)]
    if rows.empty:
        return None
    return _number_or_none(rows.iloc[0]["expected_affected_users"])


def _rollout_impact_row_label(row_type: str, variation: Any) -> str:
    if row_type == "control":
        return "control"
    if row_type == "diff":
        return "diff"
    return f"variation {_format_variation(variation)}"


def _format_rollout_client_name(client: Any) -> str:
    return _format_text(client)


def _prepare_design_platform_block(
    platform: str,
    df: pd.DataFrame,
    *,
    include_row_names: bool,
    thousands_separator: bool,
) -> list[list[str]]:
    prepared_df = df.copy() if isinstance(df, pd.DataFrame) else pd.DataFrame(df)
    source_columns = _design_source_columns(prepared_df)
    values_by_row = _design_values_by_row(prepared_df, source_columns, thousands_separator=thousands_separator)
    metric_type_values = _design_metric_type_values(prepared_df)
    value_count = max(len(prepared_df.index), 1)

    rows = []
    rows.append([
        _cell(
            platform,
            background=HEADER_COLOR,
            bold=True,
            colspan=value_count + int(include_row_names),
            align="center",
        )
    ])

    rows.append(
        _design_metric_row(
            DESIGN_TABLE_COLUMNS[0],
            metric_type_values,
            value_count,
            include_row_name=include_row_names,
            is_type_row=True,
        )
    )
    rows.append(
        _design_metric_row(
            DESIGN_TABLE_COLUMNS[0],
            values_by_row[DESIGN_TABLE_COLUMNS[0]],
            value_count,
            include_row_name=include_row_names,
            is_type_row=False,
        )
    )

    for row_name in DESIGN_TABLE_COLUMNS[1:]:
        cells = [_row_header_cell(row_name)] if include_row_names else []
        cells.extend(
            _design_value_cell(
                value,
                row_name,
                background=None,
                bold=False,
                italic=True,
                align="right",
            )
            for value in _pad_design_values(values_by_row[row_name], value_count)
        )
        rows.append(cells)

    rows.append([
        _cell(
            DESIGN_SUMMARY_ROW,
            background=HEADER_COLOR,
            bold=True,
            colspan=value_count + int(include_row_names),
            align="left",
        )
    ])
    rows.append(_design_summary_value_row(
        DESIGN_SAMPLE_ROW,
        values_by_row["Sample size (per variation)"],
        value_count,
        include_row_name=include_row_names,
    ))
    rows.append(_design_summary_value_row(
        DESIGN_DAYS_ROW,
        values_by_row["Duration (days)"],
        value_count,
        include_row_name=include_row_names,
    ))
    return rows


def _design_metric_row(
    row_name: str,
    values: list[str],
    value_count: int,
    *,
    include_row_name: bool,
    is_type_row: bool,
) -> list[str]:
    cells = []
    if include_row_name and is_type_row:
        cells.append(_cell(row_name, background=HEADER_COLOR, bold=True, rowspan=2, align="left"))
    cells.extend(
        _design_value_cell(
            value,
            row_name,
            background=HEADER_COLOR,
            bold=True,
            italic=False,
            align="left",
        )
        for value in _pad_design_values(values, value_count)
    )
    return cells


def _design_source_columns(df: pd.DataFrame) -> list[Any]:
    if all(column in df.columns for column in DESIGN_TABLE_COLUMNS):
        return list(DESIGN_TABLE_COLUMNS)

    columns = []
    metric_type_column = _design_metric_type_column(df)
    for column in df.columns:
        if column == metric_type_column:
            continue
        columns.append(column)
        if len(columns) == len(DESIGN_TABLE_COLUMNS):
            break
    return columns


def _design_metric_type_column(df: pd.DataFrame) -> Any | None:
    for column_name in DESIGN_METRIC_TYPE_COLUMN_ALIASES:
        if column_name in df.columns:
            return column_name
    return None


def _design_metric_type_values(df: pd.DataFrame) -> list[str]:
    metric_type_column = _design_metric_type_column(df)
    if metric_type_column is None:
        return [DESIGN_DEFAULT_METRIC_TYPE] * len(df.index)

    values = []
    for value in df[metric_type_column].tolist():
        formatted_value = _format_text(value)
        values.append(formatted_value or DESIGN_DEFAULT_METRIC_TYPE)
    return values


def _design_values_by_row(
    df: pd.DataFrame,
    source_columns: list[Any],
    *,
    thousands_separator: bool,
) -> dict[str, list[str]]:
    result = {}
    metric_values = _design_column_values(df, source_columns, "Metrics")
    for column_index, row_name in enumerate(DESIGN_TABLE_COLUMNS):
        if column_index >= len(source_columns):
            result[row_name] = [""] * len(df.index)
            continue

        source_column = source_columns[column_index]
        result[row_name] = [
            _format_design_table_value(
                value,
                row_name,
                metric=metric_values[row_index] if row_index < len(metric_values) else "",
                thousands_separator=thousands_separator,
            )
            for row_index, value in enumerate(df[source_column].tolist())
        ]
    return result


def _design_column_values(df: pd.DataFrame, source_columns: list[Any], row_name: str) -> list[Any]:
    column_index = DESIGN_TABLE_COLUMNS.index(row_name)
    if column_index >= len(source_columns):
        return []
    return df[source_columns[column_index]].tolist()


def _format_design_table_value(
    value: Any,
    row_name: str,
    *,
    metric: Any,
    thousands_separator: bool,
) -> str:
    if row_name in {"Metrics", "Design / each metric"}:
        return _format_text(value)

    if row_name == "Baseline":
        return _format_design_baseline(value, metric=metric, thousands_separator=thousands_separator)
    if row_name == "Lift, %":
        formatted_value = _format_diff_percent(value, thousands_separator=thousands_separator)
        return formatted_value or _format_text(value)
    if row_name == "Alpha":
        formatted_value = _format_pvalue(value, thousands_separator=thousands_separator)
        return formatted_value or _format_text(value)
    if row_name in {"Sample size (per variation)", "Duration (days)"}:
        return _format_design_integer(value, thousands_separator=thousands_separator)

    formatted_value = format_metric_number(value, thousands_separator=thousands_separator)
    if formatted_value == "":
        return _format_text(value)
    return formatted_value


def _format_design_baseline(value: Any, *, metric: Any, thousands_separator: bool) -> str:
    formatted_value = format_metric_number(value, thousands_separator=thousands_separator)
    if formatted_value == "":
        return _format_text(value)

    prefix, suffix = _design_baseline_affixes(metric)
    return apply_number_affixes(formatted_value, prefix=prefix, suffix=suffix)


def _design_baseline_affixes(metric: Any) -> tuple[str, str]:
    metric_text = _format_text(metric)
    if ", %" in metric_text:
        return "", "%"
    if ", $" in metric_text:
        return "$", ""
    return "", ""


def _design_value_cell(
    value: str,
    row_name: str,
    *,
    background: str | None,
    bold: bool,
    italic: bool,
    align: str,
) -> str:
    if row_name == "Design / each metric":
        return _cell(
            _format_raw_design_link(value),
            background=background,
            bold=bold,
            italic=italic,
            raw=True,
            align=align,
        )

    return _cell(value, background=background, bold=bold, italic=italic, align=align)


def _format_raw_design_link(value: str) -> str:
    value = str(value)
    if value.startswith("<p>") or value.startswith("<ac:"):
        return value
    return f"<p>{value}</p>"


def _format_design_integer(value: Any, *, thousands_separator: bool) -> str:
    return format_integer_value(value, default=_format_text(value), thousands_separator=thousands_separator)


def _pad_design_values(values: list[str], value_count: int) -> list[str]:
    return values + [""] * max(0, value_count - len(values))


def _design_summary_value_row(
    row_name: str,
    values: list[str],
    value_count: int,
    *,
    include_row_name: bool,
) -> list[str]:
    max_index = _max_design_value_index(values)
    cells = [_row_header_cell(row_name)] if include_row_name else []
    for value_index in range(value_count):
        if value_index == max_index:
            cells.append(_cell(values[value_index], bold=True, italic=True))
        else:
            cells.append(_cell(DESIGN_SEPARATOR, italic=True))
    return cells


def _max_design_value_index(values: list[str]) -> int | None:
    max_index = None
    max_value = None
    for value_index, value in enumerate(values):
        number_value = number_or_none(str(value).replace(",", ""))
        if number_value is None:
            continue
        if max_value is None or number_value > max_value:
            max_index = value_index
            max_value = number_value
    return max_index


def _design_separator_cell(rowspan: int) -> str:
    return _cell(
        "",
        background=HEADER_COLOR,
        rowspan=rowspan,
        raw=True,
    )


def _design_separator_cell_for_row(
    row_index: int, header_row_count: int, table_height: int
) -> str | None:
    """Between-blocks divider cell for the given row, split at the ``<thead>``/``<tbody>``
    boundary.

    A single ``rowspan`` cell that starts in ``<thead>`` and extends into ``<tbody>`` is
    clamped by HTML renderers at the section boundary — the divider column then collapses
    in the body and the data cells shift left into it. To keep one continuous (same-colour)
    divider that renders correctly, emit one cell spanning the header rows and a second
    spanning the body rows, instead of a single full-height cell. When there is no header
    split (``header_row_count == 0``) this is a single full-height cell as before.
    """
    if row_index == 0:
        return _design_separator_cell(header_row_count or table_height)
    if header_row_count and row_index == header_row_count:
        return _design_separator_cell(table_height - header_row_count)
    return None


def _load_metric_table_configs(
    metrics_yaml_path: str | Path,
    *,
    domain: str | None = None,
    subdomain: str | None = None,
) -> list[_MetricTableConfig]:
    metrics_config = load_metrics_config(metrics_yaml_path)
    result = []
    for metric_index, (metric_name, metric_items) in enumerate(metrics_config.items()):
        metric_config = normalize_metric_config(metric_items)
        if not config_enabled_for_domain(metric_config, domain):
            continue
        if not config_enabled_for_subdomain(metric_config, subdomain):
            continue
        if not config_included_in_summary(metric_config):
            continue
        table_position = int(metric_config.get("table_position") or 0)
        if table_position <= 0:
            continue

        result.append(_MetricTableConfig(
            name=metric_name,
            display_name=str(metric_config.get("display_name") or metric_name),
            table_position=table_position,
            positive=bool(int(metric_config.get("positive", 1))),
            prefix=str(metric_config.get("prefix") or ""),
            suffix=str(metric_config.get("suffix") or ""),
            value_type=str(metric_config.get("type") or ""),
            source_index=metric_index,
        ))

    return sorted(result, key=lambda item: (item.table_position, item.source_index, item.name))


def _prepare_table_rows(rows: pd.DataFrame | Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    df = rows.copy() if isinstance(rows, pd.DataFrame) else pd.DataFrame(list(rows))
    if df.empty:
        for column in TABLE_COLUMNS:
            if column not in df.columns:
                df[column] = pd.Series(dtype="object")
        return df

    missing_columns = set(TABLE_COLUMNS).difference(df.columns)
    if missing_columns:
        missing_columns_str = ", ".join(sorted(missing_columns))
        raise ValueError(f"Missing Confluence table columns: {missing_columns_str}")

    df["dt"] = pd.to_datetime(df["dt"], errors="coerce")
    df = df.dropna(subset=["dt", "metric", "variation_pair", "client", "segment"]).copy()

    for column in ("metric", "variation_pair", "client", "segment"):
        df[column] = df[column].astype(str)
    for column in ("mean_0", "mean_1", "lift", "pvalue"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    if "test_variation" not in df.columns:
        df["test_variation"] = df["variation_pair"].map(_parse_test_variation)
    else:
        df["test_variation"] = df["test_variation"].map(_normalize_variation_value)

    sort_columns = ["client", "segment", "metric", "dt"]
    return df.sort_values(sort_columns).reset_index(drop=True)


def _prepare_stats_table_rows(rows: pd.DataFrame | Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    df = rows.copy() if isinstance(rows, pd.DataFrame) else pd.DataFrame(list(rows))
    if df.empty:
        for column in STATS_TABLE_COLUMNS:
            if column not in df.columns:
                df[column] = pd.Series(dtype="object")
        return df

    missing_columns = set(STATS_TABLE_COLUMNS).difference(df.columns)
    if missing_columns:
        missing_columns_str = ", ".join(sorted(missing_columns))
        raise ValueError(f"Missing Confluence stats table columns: {missing_columns_str}")

    df["dt"] = pd.to_datetime(df["dt"], errors="coerce")
    df = df.dropna(subset=["dt", "metric", "variation", "client", "segment"]).copy()

    for column in ("metric", "client", "segment"):
        df[column] = df[column].astype(str)
    df["variation"] = df["variation"].map(_normalize_variation_value)
    df["value"] = pd.to_numeric(df["value"], errors="coerce")

    sort_columns = ["client", "segment", "metric", "variation", "dt"]
    return df.sort_values(sort_columns, key=_stats_sort_key).reset_index(drop=True)


def _latest_rows(df: pd.DataFrame) -> pd.DataFrame:
    return (
        df.sort_values("dt")
        .groupby(["metric", "variation_pair"], as_index=False, dropna=False)
        .tail(1)
        .reset_index(drop=True)
    )


def _latest_stats_rows(df: pd.DataFrame) -> pd.DataFrame:
    return (
        df.sort_values("dt")
        .groupby(["metric", "variation"], as_index=False, dropna=False)
        .tail(1)
        .reset_index(drop=True)
    )


def _latest_metric_pair_row(df: pd.DataFrame, metric: str, test_variation: Any) -> pd.Series | None:
    row = df[(df["metric"] == metric) & (df["test_variation"].map(str) == str(test_variation))]
    if row.empty:
        return None
    return row.iloc[0]


def _latest_stats_metric_row(df: pd.DataFrame, metric: str, variation: Any) -> pd.Series | None:
    row = df[(df["metric"] == metric) & (df["variation"].map(str) == str(variation))]
    if row.empty:
        return None
    return row.iloc[0]


def _test_variations(df: pd.DataFrame) -> list[Any]:
    values = df["test_variation"].dropna().drop_duplicates().tolist()
    return sorted(values, key=_variation_sort_key)


def _stat_variations(df: pd.DataFrame) -> list[Any]:
    values = df["variation"].dropna().drop_duplicates().tolist()
    return sorted(values, key=_variation_sort_key)


def _ordered_values(series: pd.Series) -> list[Any]:
    return series.dropna().drop_duplicates().tolist()


def _ordered_segments(series: pd.Series) -> list[Any]:
    values = _ordered_values(series)
    total_values = [value for value in values if value == TOTAL_SEGMENT]
    other_values = [value for value in values if value != TOTAL_SEGMENT]
    return total_values + other_values


def _pvalue_background(pvalue: float | None, lift: float | None, positive: bool) -> str | None:
    if pvalue is None:
        return None
    if pvalue >= 0.05 or lift is None or lift == 0:
        return PVALUE_NEUTRAL_COLOR
    is_good = lift > 0 if positive else lift < 0
    return PVALUE_POSITIVE_COLOR if is_good else PVALUE_NEGATIVE_COLOR


def _first_number(df: pd.DataFrame, column: str) -> float | None:
    if df.empty:
        return None
    return _number_or_none(df.iloc[0][column])


def _row_number(row: pd.Series | None, column: str) -> float | None:
    if row is None:
        return None
    return _number_or_none(row[column])


def _number_or_none(value: Any) -> float | None:
    return number_or_none(value)


def _format_metric_table_value(
    value: Any,
    metric_config: _MetricTableConfig,
    *,
    thousands_separator: bool,
) -> str:
    formatted_value = format_metric_number(value, thousands_separator=thousands_separator)
    if formatted_value == "":
        return ""
    return apply_number_affixes(formatted_value, prefix=metric_config.prefix, suffix=metric_config.suffix)


def _format_stats_table_value(
    value: Any,
    stats_config: _MetricTableConfig,
    *,
    thousands_separator: bool,
) -> str:
    if stats_config.value_type == "int":
        formatted_value = format_integer_value(value, thousands_separator=thousands_separator)
        if formatted_value == "":
            return ""
        return apply_number_affixes(formatted_value, prefix=stats_config.prefix, suffix=stats_config.suffix)

    return _format_metric_table_value(value, stats_config, thousands_separator=thousands_separator)


def _format_int_value(value: Any) -> str:
    return format_integer_value(value)


def _format_diff_percent(value: Any, *, thousands_separator: bool) -> str:
    return format_diff_percent(value, thousands_separator=thousands_separator)


def _format_pvalue(value: Any, *, thousands_separator: bool) -> str:
    return format_pvalue(value, thousands_separator=thousands_separator)


def _format_variation(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _format_text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def _parse_test_variation(variation_pair: str) -> Any:
    parts = str(variation_pair).split(" vs ")
    if len(parts) != 2:
        return variation_pair
    return _normalize_variation_value(parts[1])


def _normalize_variation_value(value: Any) -> Any:
    number_value = _number_or_none(value)
    if number_value is None:
        return value
    if number_value.is_integer():
        return int(number_value)
    return number_value


def _variation_sort_key(value: Any) -> tuple[int, Any]:
    number_value = _number_or_none(value)
    if number_value is None:
        return (1, str(value))
    return (0, number_value)


def _stats_sort_key(series: pd.Series) -> pd.Series:
    if series.name == "variation":
        return pd.to_numeric(series, errors="coerce").fillna(float("inf"))
    return series


def _table(rows: list[str], *, header_row_count: int = 0) -> str:
    header_row_count = min(max(int(header_row_count), 0), len(rows))
    header_rows = [_as_table_header_row(row) for row in rows[:header_row_count]]
    body_rows = rows[header_row_count:]

    table_rows = ["<table>"]
    if header_rows:
        table_rows.extend([
            "  <thead>",
            *[f"    {row}" for row in header_rows],
            "  </thead>",
        ])
    table_rows.extend([
        "  <tbody>",
        *[f"    {row}" for row in body_rows],
        "  </tbody>",
        "</table>",
    ])
    return "\n".join(table_rows)


def _as_table_header_row(row: str) -> str:
    return row.replace("<td", "<th").replace("</td>", "</th>")


def _row(cells: list[str]) -> str:
    return "<tr>" + "".join(cells) + "</tr>"


def _row_header_cell(value: str) -> str:
    return _cell(value, background=HEADER_COLOR, bold=True, align="left")


def _segment_row(segment: str, colspan: int) -> str:
    return _row([_cell(segment, background=HEADER_COLOR, bold=True, colspan=colspan, align="left")])


def _cell(
    value: str,
    *,
    background: str | None = None,
    bold: bool = False,
    italic: bool = False,
    colspan: int | None = None,
    rowspan: int | None = None,
    raw: bool = False,
    align: str = "right",
) -> str:
    attributes = _cell_attributes(
        background=background,
        colspan=colspan,
        rowspan=rowspan,
        align=align,
        italic=raw and italic,
    )

    if raw:
        return f"<td{attributes}>{value}</td>"

    escaped_value = escape(str(value))
    if italic:
        escaped_value = f"<em>{escaped_value}</em>"
    if bold:
        escaped_value = f"<strong>{escaped_value}</strong>"
    return f"<td{attributes}><p>{escaped_value}</p></td>"


def _cell_attributes(
    *,
    background: str | None,
    colspan: int | None,
    rowspan: int | None,
    align: str,
    italic: bool,
) -> str:
    attributes = []
    if background:
        escaped_background = escape(background)
        attributes.append(f'class="highlight-{escaped_background} confluenceTd"')
        attributes.append(f'data-highlight-colour="{escaped_background}"')
        attributes.append(f'bgcolor="{escaped_background}"')
    styles = []
    if align:
        styles.append(f"text-align:{escape(align)}")
    if italic:
        styles.append("font-style:italic")
    if styles:
        attributes.append(f'style="{";".join(styles)}"')
    if colspan is not None:
        attributes.append(f'colspan="{int(colspan)}"')
    if rowspan is not None:
        attributes.append(f'rowspan="{int(rowspan)}"')

    return " " + " ".join(attributes) if attributes else ""


def _build_report_client_body(sections: Mapping[str, str]) -> str:
    stats_body = _join_report_blocks([
        _report_labeled_table(section.stats_label, sections.get(f"{section.key}_stats", ""))
        for section in _REPORT_SECTIONS
    ])
    return _join_report_blocks([
        *[
            _report_labeled_table(section.metrics_label, sections.get(f"{section.key}_metrics", ""))
            for section in _REPORT_SECTIONS
        ],
        _ui_expand("Stats", stats_body),
    ])


def _build_separate_report_client_body(sections: Mapping[str, str]) -> str:
    return "\n".join(
        _ui_expand(section.title, _join_report_blocks([
            _report_labeled_table(section.metrics_label, sections.get(f"{section.key}_metrics", "")),
            _ui_expand("Stats", _report_labeled_table(section.stats_label, sections.get(f"{section.key}_stats", ""))),
        ]))
        for section in _REPORT_SECTIONS
    )


def _report_labeled_table(label: str, body: str) -> str:
    return "\n".join([
        _paragraph(_strong_text(label)),
        body or _table([]),
    ])


def _join_report_blocks(blocks: Sequence[str]) -> str:
    return f"\n{_blank_paragraph()}\n".join(block for block in blocks if block)


def _date_range_paragraph(date_start: Any, date_end: Any) -> str:
    return _paragraph(
        _date_picker(date_start)
        + " - "
        + _date_picker(date_end)
    )


def _date_picker(value: Any) -> str:
    if isinstance(value, datetime.datetime):
        value = value.date()
    if isinstance(value, datetime.date):
        date_text = value.strftime("%Y-%m-%d")
    else:
        date_text = str(value)
    return f'<time datetime="{escape(date_text)}" />'


def _heading(level: int, text: str) -> str:
    level = min(max(int(level), 1), 6)
    return f"<h{level}>{escape(text)}</h{level}>"


def _paragraph(body: str) -> str:
    return f"<p>{body}</p>"


def _blank_paragraph() -> str:
    return "<p><br /></p>"


def _strong_text(text: str) -> str:
    return f"<strong>{escape(text)}</strong>"


def _ui_expand(title: str, body: str, *, expanded: bool = False) -> str:
    macro_id = str(uuid.uuid4())
    parameters = [f'  <ac:parameter ac:name="title">{escape(title)}</ac:parameter>']
    if expanded:
        parameters.append('  <ac:parameter ac:name="expanded">true</ac:parameter>')
    return "\n".join([
        f'<ac:structured-macro ac:name="ui-expand" ac:macro-id="{macro_id}">',
        *parameters,
        "  <ac:rich-text-body>",
        body,
        "  </ac:rich-text-body>",
        "</ac:structured-macro>",
    ])


def _in_filter(column: str, values: Optional[Sequence[str]], literal_func) -> list[str]:
    if not values:
        return []
    quoted_values = ", ".join(literal_func(value) for value in values)
    return [f"`{column}` in ({quoted_values})"]
