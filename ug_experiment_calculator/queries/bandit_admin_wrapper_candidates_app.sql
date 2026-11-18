with
    toDateTime({exp_start_ts}) as `exp_window_start_dt`,
    if({exp_end_ts} <= {exp_start_ts}, now(), toDateTime({exp_end_ts})) as `exp_window_end_dt`,
    `participate_events` as (
        select
            `urea`.`unified_id` as `unified_id`,
            `urea`.`experiments.id` as `admin_exp_ids`,
            `urea`.`experiments.variation` as `admin_variations`
        from
            `default`.`ug_rt_events_app` as `urea`
        where
            `urea`.`date` between toDate(`exp_window_start_dt`) and toDate(`exp_window_end_dt`)
        and
            `urea`.`datetime` between `exp_window_start_dt` and `exp_window_end_dt`
        and
            `urea`.`event` = '{entry_event}'
        and
            `urea`.`source` = {source_sql}
        and
            `urea`.`unified_id` > 0
        and
            `urea`.`params.str_value`[indexOf(`urea`.`params.key`, 'aix_experiment_id')] = {aix_experiment_id_sql}
    ),
    `total_participants` as (
        select
            uniqExact(`pev`.`unified_id`) as `participants_total`
        from
            `participate_events` as `pev`
    ),
    `exploded` as (
        select
            `pev`.`unified_id` as `unified_id`,
            `admin_exp_id`,
            `admin_variation`,
            toUInt64(`admin_exp_id`) as `admin_exp_id_key`
        from
            `participate_events` as `pev`
        array join
            `pev`.`admin_exp_ids` as `admin_exp_id`,
            `pev`.`admin_variations` as `admin_variation`
        where
            `admin_variation` > 0
    ),
    -- Per platform a clean holdout has no participants, so the variations of an
    -- admin wrapper are counted on its own activation events (ruling R18):
    -- 'App Experiment Start' with item_id = the admin experiment, same window and source.
    `activation_events` as (
        select
            toUInt64OrZero(toString(`urea`.`item_id`)) as `admin_exp_id_key`,
            `urea`.`experiments.variation`[indexOf(arrayMap(x -> toUInt64(x), `urea`.`experiments.id`), toUInt64OrZero(toString(`urea`.`item_id`)))] as `activation_variation`
        from
            `default`.`ug_rt_events_app` as `urea`
        where
            `urea`.`date` between toDate(`exp_window_start_dt`) and toDate(`exp_window_end_dt`)
        and
            `urea`.`datetime` between `exp_window_start_dt` and `exp_window_end_dt`
        and
            `urea`.`event` = 'App Experiment Start'
        and
            `urea`.`source` = {source_sql}
        and
            `urea`.`unified_id` > 0
        and
            toUInt64OrZero(toString(`urea`.`item_id`)) in (
                select
                    `exd`.`admin_exp_id_key` as `admin_exp_id_key`
                from
                    `exploded` as `exd`
            )
    ),
    `activation_variations` as (
        select
            `aev`.`admin_exp_id_key` as `admin_exp_id_key`,
            uniqExactIf(`aev`.`activation_variation`, `aev`.`activation_variation` > 0) as `activation_variations_cnt`
        from
            `activation_events` as `aev`
        group by
            `admin_exp_id_key`
    )

select
    `exd`.`admin_exp_id` as `admin_exp_id`,
    uniqExact(`exd`.`unified_id`) as `covered_users`,
    uniqExact(`exd`.`unified_id`) / (select `participants_total` from `total_participants`) as `coverage_share`,
    uniqExactIf(`exd`.`unified_id`, `exd`.`admin_variation` = 1) / uniqExact(`exd`.`unified_id`) as `holdout_share`,
    max(`avr`.`activation_variations_cnt`) as `variations_cnt`
from
    `exploded` as `exd`
left join
    `activation_variations` as `avr`
on
    `exd`.`admin_exp_id_key` = `avr`.`admin_exp_id_key`
group by
    `admin_exp_id`
having
    `variations_cnt` >= 2
and
    `coverage_share` >= 0.5
order by
    `holdout_share` asc,
    `covered_users` desc
limit 20
