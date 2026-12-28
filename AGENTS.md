# Technical Guide for AI Agents

This file is the operational contract for coding agents working in this repository. It complements `README.md` with implementation-level invariants, method preconditions, and common failure modes.

## Repository Map

- `ug_experiment_calculator/calculator.py` orchestrates full experiment calculation. Prefer changing this file only when the end-to-end pipeline changes.
- `ug_experiment_calculator/repository.py` owns ClickHouse I/O, transient/source/result table management, experiment metadata, and SQL template execution.
- `ug_experiment_calculator/metrics.py` owns cumulative aggregation, pairwise statistics, YAML normalization, metric/stat filtering, and funnel math.
- `ug_experiment_calculator/config.py` owns environment parsing and physical ClickHouse table names.
- `ug_experiment_calculator/bandit.py` owns bandit (aix) experiment identity: slug detection, the numeric output-id registry, the arm -> variation registry with per-arm facts, and the aix reconciliation (first record on the first calculation, re-recorded once over the full window after the experiment ends).
- `ug_experiment_calculator/bandit_report.py` owns the two-read bandit Confluence report (admin holdout read + per-arm descriptive table with arm grouping).
- `ug_experiment_calculator/crm.py` owns CRM (Bloomreach) experiment identity: `provider_id = 1` detection, the cohort window from 'AB Test Start', the 3-day attribution window, the CRM purchase flag, the automatic segments and the email engagement metrics.
- `ug_experiment_calculator/rollout.py` owns rollout share and rollout impact estimates.
- `ug_experiment_calculator/confluence_tables.py`, `confluence_charts.py`, `echarts.py`, `summary_tables.py`, and `value_formatting.py` are presentation/output layers.
- SQL templates live in `ug_experiment_calculator/queries/`.
- Metric, stat, and funnel definitions live in `metrics.yaml`, `stats.yaml`, and `funnels.yaml`.
- Public lazy exports are listed in `ug_experiment_calculator/__init__.py`.

## Preferred Entry Points

Use `calculate_exp_info(exp_id, config=None, update_rollout=True)` for a normal experiment recalculation. It handles experiment metadata, launch windows, users, subscription temp tables, monetization, product metrics, funnels, result writes, cleanup, and rollout updates.

`calculate_exp_info` also accepts an aix bandit experiment slug (e.g. `"ug_seasons_sale_banner_iter_4"`). A slug switches only the cohort step to the bandit resolver (client `UG_WEB BANDIT`, entry event `Bandit Experiment User Participate`, arm from the `aix_variant_id` event param, first-touch attribution, full-window cohort rebuild); pipeline steps 2-4 are reused unchanged, pairwise p-values are suppressed by design (NaN in `ug_exp_results`), and rollout is skipped. Significance for a bandit project lives only on the wrapping admin experiment, calculated the ordinary way. See README "Bandit-эксперименты (aix)".

UG app bandit pools use the same entry point. A slug starting `ug_app_ios_` is calculated under client `UGT_IOS BANDIT`, one starting `ug_app_android_` under `UGT_ANDROID BANDIT` (`bandit.bandit_client_for_slug`), from `default.ug_rt_events_app` on that platform's source only, through the `_app` twins of the bandit templates (`repository.render_bandit_query`). Any other `ug_app_*` slug raises `ValueError` before a query runs; every other slug, including `ug_mobweb_bss_ios` / `ug_mobweb_bss_android`, stays on the web path (`UG_WEB BANDIT`). The metric gate maps the app labels to `UGT_IOS` / `UGT_ANDROID` (`base_client_for_calculation`), so they get the platform's ordinary app metrics plus `participants` and the Sale Banner funnel (`participants -> sale banner view, %`, `participants -> sale banner click, %`), and none of the `UG_WEB BANDIT`-only Permanent Banner funnel metrics. App pools are not auto-discovered; calculate them by slug.

`calculate_exp_info` also switches to CRM mode for an admin row with `provider_id = 1` (an imported Bloomreach experiment, `ug_experiment_calculator/crm.py`): client `UG_CRM`, cohort = Bloomreach recipients on 'AB Test Start' keyed by the synthetic `unified_id = -user_id` with their real unified_ids in `subscription_unified_ids`, window = the send itself, 3-day attribution window (`attribution_window_seconds`, 7 days everywhere else), email purchases kept (they are dropped outside CRM mode), segments `Total` / `CRM purchases` / `Campaign purchases` built by the calculator, email engagement metrics (subdomain `crm_email`), no product metrics or rollout. See README "CRM-эксперименты (Bloomreach)". Its Confluence block is rendered on the CRM team's template by `crm_report` — `get_experiment_confluence_report_code` dispatches there for every CRM experiment.

Use lower-level repository methods only when you intentionally need part of the pipeline. Many of them require intermediate tables with specific schemas.

For Confluence/report output, use getters that read ClickHouse when possible:

- `get_experiment_confluence_report_code(...)`
- `get_experiment_confluence_charts_code(...)`
- `get_experiment_confluence_table_code(...)`
- `get_experiment_stats_confluence_table_code(...)`
- `get_latest_experiment_summary_tables(...)`
- `get_metric_confluence_chart_code(...)`
- `get_metric_confluence_lift_chart_code(...)`
- `get_metric_echarts_code(...)`

Use `build_*` variants only when you already have rows/DataFrames locally.

`get_experiment_confluence_report_code(..., separate_charts=True)` (since 0.26.0) returns the report without charts and `cumulatives` rows, one expand per section (Monetization / Retention / Tab View). `get_experiment_confluence_charts_code(...)`, or `build_experiment_confluence_charts_code(client_rows)` for local rows `{client: {"metrics": rows, "stats": rows}}`, returns the body with only the charts for a sub-page; `""` means there is nothing to publish (always so for CRM experiments). The caller creates the pages and adds the headings. The default report is unchanged.

`build_experiment_confluence_report_code(..., separate_charts=True)` changes only the layout: pass `client_blocks` with tables built without charts, because charts already inside them are kept without an error.

## Critical Table Contracts

There are three different subscription table shapes. Do not confuse them.

1. `cfg.subscriptions_table`, normally `sandbox.subscriptions`
   - Built by `subscriptions_store_by_sub_date.sql`.
   - Partitioned by `toYYYYMM(toDate(subscribed_dt))`.
   - Contains subscription attributes such as `subscription_id`, `product_code`, `subscribed_dt`, `next_subscribed_dt`, `trial`, `funnel_source`, `product_id`, `unified_id`, `payment_account_id`, `service_name`, `is_otp`, and `is_access_intro`.
   - Does not contain `charge_dt`, `cancel_dt`, `refund_dt`, `upgrade_dt`, revenue columns, or lifetime charge arrays.

2. `cfg.subscription_transactions_table`, normally `sandbox.subscriptions_transactions`
   - Built by `subscription_transactions_store_by_sub_date.sql`.
   - Also keyed by subscription and `subscribed_dt`.
   - Contains transaction-derived fields such as `charge_dt`, `cancel_dt`, `refund_dt`, `upgrade_dt`, `revenue_gross`, `refund_revenue_gross`, `upgrade_revenue`, `all_charges_arr`, and `all_charges_arr_uniq`.

3. `exp_subscription_{exp_launch_id}_{session_id}`
   - Created by `create_experiments_subscription_table(...)` using `subscriptions_joined_by_sub_date.sql`.
   - This is the joined experiment-local subscription table.
   - It contains both subscription attributes and transaction fields, including `charge_dt`.
   - Pass this table to `get_monetization_metrics(...)` and funnel helpers that need subscription events.

If ClickHouse reports `no column 'sta.charge_dt' in table 'sta'` inside `monetization_metrics.sql`, the usual cause is that `get_monetization_metrics(...)` was called with raw `subscriptions` instead of the joined `exp_subscription_*` table.

## Full Calculation Flow

The normal `calculate_exp_info` flow is:

1. Load `ExperimentCalculatorConfig` from the explicit `config` or `.env`/environment.
2. Load experiment metadata with `get_experiment(exp_id)`.
3. Expand clients, including `UG_WEB` into `UG_WEB DESKTOP` and/or `UG_WEB MOBWEB` when the experiment config requires it.
4. If `cfg.update_subscription_sources` is true, call `update_subscription_source_tables(...)`.
5. Always update `trial_conversion_model` via `update_trial_conversion_model(...)`.
6. Split the experiment into launch windows from history.
7. For each launch/client/segment, create or refresh `exp_users_{exp_launch_id}`.
8. Materialize slice-derived segments from the base users cache when a segment has `slice`.
9. Create `exp_subscription_{exp_launch_id}_{session_id}` via `create_experiments_subscription_table(...)`.
10. Run `get_monetization_metrics(...)` against that joined temp table.
11. Run retention and tab-view product metrics against `exp_users`.
12. Run enabled funnels.
13. Calculate cumulative metric/stat/funnel values and pairwise `1 vs N` results.
14. Drop only the target result partitions and insert fresh rows.
15. Drop the temporary subscription table — in a `finally`, so a failed segment does not leave it behind (a failed `CREATE ... AS SELECT` drops its partial table too).
16. Update rollout tables for the latest launch when `update_rollout=True`.

## Source Subscription Refresh

`update_subscription_source_tables(...)` maintains `subscriptions` and `subscriptions_transactions`.

- Missing source tables are created from `cfg.subscriptions_start_date` for one day, then updated.
- Existing tables are checked for required columns and `source_version`.
- `SUBSCRIPTION_SOURCE_VERSION` controls forced refresh when source SQL semantics change.
- Incremental refresh uses the minimum available max `subscribed_dt` across the two source tables, subtracts `SUBSCRIPTION_SOURCE_INCREMENTAL_LOOKBACK_DAYS` currently 45 days, clamps to `cfg.subscriptions_start_date`, rounds to full months, and refreshes half-year blocks (`SUBSCRIPTION_SOURCE_BLOCK_MONTHS`).
- The lookback is intentional. Trials can be subscribed in one month and charged in the next month, so old `subscribed_dt` partitions need to be reread after later charge events arrive.

Do not remove the lookback unless transaction logic changes to update by event date instead of subscription date.

- The whole refresh range is skipped when both tables were rebuilt within `SUBSCRIPTION_SOURCE_FRESHNESS` (1 hour, judged by the oldest `updated_at` in the range) and hold one transactions row per subscription in every month, and no finished month of the range is a gap (has `Subscribed` events in `ug_subscriptions_events` but no rows; the event log itself is empty in 2017-02, 2017-03, 2017-07..09 and 2017-11, which are not gaps).
- Both tables are `ReplicatedMergeTree`, and a read right after an insert can be served by a replica that has not fetched the new parts yet. The transactions build therefore runs only after `SYSTEM SYNC REPLICA ON CLUSTER` on `subscriptions`, and every block is validated afterwards: transactions rows must equal subscriptions rows per month. A mismatch rebuilds the transactions block once more, then raises instead of letting a calculation read an incomplete table (2026-10-07: partition 202610 was not yet on the reading replica and every October charge vanished from experiment 8054).
- Live partitions are never dropped before a rebuild. Each block is built into two per-refresh `ReplicatedMergeTree` staging tables (`subscriptions_staging_<id>`, `subscriptions_transactions_staging_<id>`, dropped in a `finally`), validated, and only then swapped in with `ALTER TABLE ... REPLACE PARTITION ... FROM` month by month. A failed insert or a gap month raises and leaves the live partitions as they were. The old drop-then-insert wiped 2025-12..2026-11 on 2026-11-01 when every insert failed on memory, and the next night every recalculated experiment published zero money.
- Both source queries read `ug_subscriptions_events` only from the block start on; the subscriptions query also stops at the block end except for the later `Subscribed` events of the block's own subscriptions (needed for `next_subscribed_dt`). Before 0.20.0 it aggregated the whole history for every block, about 0.8 GiB per month of output became 35+ GiB per block, and on 2026-11-01 it crossed the per-query memory limit. Every `argMinIf` over `Subscribed` events (this query, `subscriptions_by_sub_date.sql`, `subscriptions_joined_by_sub_date.sql`, `trial_conversion_model.sql`) orders by `subscribed_pick_key` = (`datetime`, `user_id = 0`, `payment_account_id`, hash of every picked field), not by `datetime` alone: iOS sends two `Subscribed` events for one `subscription_id` in the same second with different accounts (one often with `user_id = 0`), and the datetime-only key picked either at random (~0.1% of rows changed between identical runs). The earliest event still wins; among same-second events the identified user, then the smaller account.
- A web intro purchase is two `subscription_id`s: the intro subscription (one discounted charge at purchase) carries `original_subscription_id` pointing at the base one, but only on its `Subscribed` and `Charged` rows, never on its `Refunded` / `Canceled` rows. `subscription_transactions_store_by_sub_date.sql` and `subscriptions_by_sub_date.sql` therefore resolve the param per subscription (intro id -> base id over its `Subscribed` / `Charged` rows) and fall back to it on rows without the param. Keyed per row, the refund of an intro charge went to a key with no subscription row and was dropped: about 1.2% of web intro revenue (154 of 13 106 purchases, 2026-05..10) never reached `refund_dt` / `refund_revenue`. Source version 13 rebuilds the tables with it.
- `trial` is `UInt16`. The source table used to have it as `UInt8`, which stored every trial over 255 days modulo 256 (365 -> 109). `_ensure_trial_column_type` widens an old table and forces a full refresh so the truncated values are recomputed.
- `create_experiments_subscription_table(...)` calls `ensure_subscription_source_covers(...)` first: a calculation refuses to run when a finished month of the experiment window is a gap, instead of writing zero metrics that look like a result.

## Experiment Users Contracts

`create_experiment_users_table(exp_info, client, segment_name, segment, ...)` creates or updates `exp_users_{exp_launch_id}`.

Important columns include:

- `unified_id`, `variation`, `exp_start_dt`, `client`, `segment`, `segment_hash`
- `payment_account_id`
- web/app version columns
- mobweb bridge columns: `app_unified_id`, `has_app`, `subscription_unified_ids`

`segment_hash` is part of cache invalidation. It depends on user filters and experiment context. If filters or relevant experiment timing/client context change, existing rows for that segment are deleted and rebuilt.

For `UG_WEB`, use helpers from `repository.py` instead of hand-rolling client logic:

- `base_client_for_calculation`
- `source_client_for_calculation`
- `expand_experiment_clients`
- `is_mobweb_segment`
- `web_event_platform_filter_sql`

Every table one request writes and a later request reads must be `ReplicatedMergeTree` and synced (`_sync_table_replicas`) before the read: writes and reads go through the load balancer and can land on different nodes. This covers the mobweb stage tables (`exp_users_{id}_mobweb_web_users` / `_web_installs` / `_app_users`), every day of `exp_users_{id}` (the next day's insert dedupes against it), slice segments, and the result tables. `_ensure_mobweb_stage_table` drops and recreates a stage table that is still plain `MergeTree`; `MOBWEB_EXPERIMENT_USERS_CACHE_VERSION` is part of the mobweb `segment_hash`, so bumping it rebuilds only mobweb users caches (2026-10-12: experiment 7613 kept 12 of 26 entry days because the stage tables were per-node `MergeTree`). The only remaining `create_transient_table_sql` user is `exp_subscription_*`, which is safe because `create ... on cluster ... as select` fills every node's copy itself.

## Monetization Contracts

`get_monetization_metrics(exp_info, exp_users_table, subscription_table, client, segment_name, segment_hash="", ...)` is a low-level SQL runner.

Preconditions:

- `exp_users_table` must point to an experiment users table with the requested `client`, `segment`, and `segment_hash`.
- `subscription_table` must be the joined transient table returned by `create_experiments_subscription_table(...)`.
- `trial_conversion_model` should exist and have at least one `update_dt`; the main pipeline calls `update_trial_conversion_model(...)` before monetization.

Output is a DataFrame of daily raw aggregates by `dt` and `variation`. `metrics.py` later converts these aggregates into cumulative metric values and pairwise stats according to `metrics.yaml`.

`charged_trial_cnt` and related revenue fields depend on `sta.charge_dt`, which comes from `subscriptions_transactions` through the joined temp table.

`expected arpu, $` (`expected_revenue / members`) contract, since 0.25.0:

- Maturity rule, by time only: a clean trial inside the attribution window is matured when `first_charge_expected_dt + cushion <= toUnixTimestamp(now())`, otherwise it is pending. The cushion is `trial_maturity_cushion_seconds` (86400, 1 day) and `web_trial_maturity_cushion_seconds` (777600, 9 days) when `lower(platform) like '%web%'`. Both are named once at the top of `monetization_metrics.sql` and used through the `is_trial_outcome_pending` column of `subscription_matches_with_expected`; they are not `{placeholders}`. The rule never looks at `charge_dt`, `cancel_dt` or `refund_dt`: a pending trial stays valued by the model even if a charge or a cancel is already visible.
- Valuation: a pending clean trial is worth `expected_trial_net_price * expected_trial_conversion`; a matured clean trial and every other purchase is worth fact revenue minus 14-day refunds (0 if not charged in the charge window). Without pending clean trials `expected_revenue` equals `revenue`, so `expected arpu, $` equals `arpu, $` in value, variance and significance. `expected_trial_cnt` and `expected_charged_trial_cnt` keep the model for all clean trials.
- `expected_arpu_user_var` (SQL): `varSamp` over members of the per-member expected revenue, from the `expected_revenue_per_user` CTE. Its value expression must stay identical, term by term, to `expected_revenue` in the final select. `metrics.py` pools it across days with `members` and the `expected_revenue` group means.
- `expected_pending_trial_var_sum` (SQL): sum over pending clean trials of `expected_trial_net_price^2 * p * (1 - p)`, `p = expected_trial_conversion`; a plain sum, cumulated as a regular column.
- `expected_arpu_var` (derived in `calc_cumulative_aggregates`, not in SQL): cumulative `expected_arpu_user_var` + cumulative `expected_pending_trial_var_sum` / cumulative `members` (0 when there are no members). `metrics.yaml` points `expected arpu, $` at it. If any input column is missing it is not produced and the metric is skipped. None of the three columns is listed in `stats.yaml`, so none is written to `ug_exp_stats`.
- `arpu_var` (SQL) belongs to `arpu, $` only. Since 0.25.1 it is per member: `varSamp` over members of the per-member net revenue, OTP revenue included, from the same `expected_revenue_per_user` CTE. Its value expression must stay identical, term by term, to `revenue` in the final select.
- `lifetime_arpu_var` and `arppu_var` are still computed over joined member x subscription rows (a separate task).
- Known limitations of `expected arpu, $`: the model price of a pending trial (`expected_trial_net_price`) carries no CRM revenue coefficient and no refund deduction (pre-existing, not changed in 0.25.0); a trial that has just matured has only part of its 14-day refund window observed, so its fact value can still drop on a later recalculation; the outcome variance `price^2 * p * (1 - p)` targets the eventual realised ARPU, so the test is conservative relative to the estimator itself; a pending trial without a model row adds 0 revenue and 0 variance, and outcomes of several pending trials of one member are treated as independent.
- The CTE shape of `monetization_metrics.sql` is reused by the CRM member query (`crm_metrics.render_member_ctes_sql`): keep the final select as the last column-0 `select`, the CTE block before it ending with `)`, the CTE names `exp_users` and `subscription_matches_with_expected`, and the seven placeholders.

## Product Metrics Contracts

Retention and tab-view metrics read from `exp_users_table`, not from subscription tables.

- `get_retention_metrics(...)` calculates web/app/mobweb app retention.
- `get_tab_view_metrics(...)` calculates web/app/mobweb app tab-view metrics.
- For mobweb app product metrics, sampling is controlled by `ExperimentCalculatorConfig.mobweb_product_metrics_sample_rate` and env var `EXPERIMENT_MOBWEB_PRODUCT_METRICS_SAMPLE_RATE`.
- Product metrics use `domain: "product"` in YAML configs and reporting helpers.

Inside one `calculate_exp_info` run, product metrics are cached for segments with identical user filters. Segments that differ only by subscription filters can reuse product metric frames.

## Metrics and Stats

Metric configs are normalized from YAML list-of-singleton-dicts into plain dicts. Use `normalize_metric_config(...)` and `normalize_funnel_config(...)` rather than parsing manually.

To add a metric:

1. Add numerator/denominator/variance columns to the raw aggregate SQL or reuse existing columns.
2. Add the metric to `metrics.yaml`.
3. Set `sources`, optional `platforms`, optional `domain`, and `table_position`.
4. Ensure `calc_cumulative_aggregates(...)` and `calc_metrics_stats_by_variation_pairs(...)` receive the needed columns.

To add a stat shown in `ug_exp_stats`, add it to `stats.yaml` and make sure the raw/cumulative frame contains the corresponding metric column.

Pairwise comparisons are currently only `control variation 1 vs test variation N`.

## Result Table Writes

Result tables are:

- `ug_exp_stats`
- `ug_exp_results`
- `ug_exp_funnel_stats`
- `ug_exp_funnel_results`

The pipeline drops only partitions for the current `output_exp_id`, `client`, and `segment`, then inserts fresh rows. Previous launch windows use distinct negative numeric `output_exp_id` values and human-readable `exp_launch_id` strings.

Do not replace this with broad deletes or full table rewrites.

## Rollout Contracts

`calculate_rollout_share(...)` updates/reads split-user tables and returns cumulative experiment share by client/date.

`calculate_rollout_impact_estimate(...)` multiplies latest rollout share by average daily users. It can use either recent users from ClickHouse or a `daily_users_by_client` override.

Rollout writes use:

- per-experiment cache: `rollout_split_users_{exp_id}`
- aggregate table: `ug_exp_rollout_split_users`

The full experiment pipeline updates rollout only for the latest launch.

## Safe Development Checklist

Before editing:

- Read the relevant SQL template and its caller together.
- Check whether a method expects a raw source table, joined transient table, or result table.
- Preserve `segment_hash`, launch window, client expansion, and partitioning behavior unless the task explicitly changes them.
- Treat user/QA ClickHouse errors as possible wrong-table-contract errors before changing SQL fields.

After editing:

- Run `python -m compileall ug_experiment_calculator`.
- Run `git diff --check`.
- If dependencies are installed, import the touched public APIs from `.venv/bin/python`.
- If ClickHouse is available, run a small experiment or at least the specific helper on a known experiment.

## Common Failure Modes

- `no column 'sta.charge_dt' in table 'sta'`: `get_monetization_metrics` received raw `subscriptions`; create and pass `exp_subscription_*`.
- Missing newly added source fields: bump `SUBSCRIPTION_SOURCE_VERSION` and make sure both source SQL templates emit the expected schema.
- Trial charges missing across a month boundary: check source refresh lookback and whether `subscriptions_transactions` was refreshed for the subscription month.
- Duplicate or stale users: check `segment_hash`, launch window dates, and whether the client was removed during the experiment.
- Unexpected web/mobweb split: inspect `clients_options`, segment `platform`, and `expand_experiment_clients(...)`.
- Mobweb members several times too low, only some entry days present, and `select hostName(), count()` differs per node on a stage table: a stage table is plain `MergeTree`; it must be `ReplicatedMergeTree` (recreated automatically since 0.19.5).
- Product metrics too slow for mobweb: check sampling settings and avoid disabling mobweb product sampling without a clear reason.
- `Code: 47 Unknown expression or table expression identifier '<column>' in scope WITH …` on a segment with a filter (2026-11-03, exps 8210/8126): ClickHouse `ug_core` runs the new query analyzer since 2026-11-02 19:22 UTC, and it resolves a `WITH` alias where the `WITH` is declared, not where it is used. Segment conditions (`uwf`/`uhf`/`swf`/`shf`) are therefore inlined into the templates (`{where_sql}` / `{having_sql}` at the point of use) since 0.20.3 — never reintroduce them as top-level `WITH … as where_condition` macros. Constants (`date_start`, `date_end`, `exp_id`) may stay in `WITH`.
- `Code: 184 ILLEGAL_AGGREGATION` from a users insert: a segment's event filter (`uwf`) names a column that is also an aggregated output alias of the users query (`type`, `country`, `os`, `platform`, `rights`, `auth`) and landed on the aggregate. Since 0.20.3 `uwf` runs in a subquery over raw events. `uhf` and the rights filters still run in `HAVING` on the aggregated aliases, by design.
- A segment fails: the calculation logs it, finishes every other client and segment, skips the obsolete-segment/client cleanup (it would drop the failed segment's last good results), and then raises one `RuntimeError` listing every failed `launch/client/segment`. Before 0.20.3 the first failure aborted the run, and the clients after it went stale for weeks (exp 8147 Android).
- A client removed from `clients` mid-experiment keeps being calculated from the admin history context (from its first period up to the removal), on the users it accumulated; no special handling is needed as long as no other segment aborts the run.

