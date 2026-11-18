with
    toDate('{date_filter}') as `date_filter`,
    toDateTime({exp_start_ts}) as `exp_window_start_dt`,
    if({exp_end_ts} <= {exp_start_ts}, now(), toDateTime({exp_end_ts})) as `exp_window_end_dt`


select
    `urea`.`unified_id`,
    argMin(`urea`.`params.str_value`[indexOf(`urea`.`params.key`, 'aix_variant_id')], `urea`.`datetime`) as `arm`,
    {arm_variation_sql} as `variation`,
    toUInt8(uniqExact(`urea`.`params.str_value`[indexOf(`urea`.`params.key`, 'aix_variant_id')]) > 1) as `is_arm_switcher`,
    min(toUnixTimestamp(`urea`.`datetime`)) AS `exp_start_dt`,
    argMin(`urea`.`rights`, `urea`.`datetime`) AS `rights`,
    argMin(`urea`.`user_id`, `urea`.`datetime`) AS `user_id`,
    argMin(`urea`.`payment_account_id`, `urea`.`datetime`) AS `payment_account_id`,
    argMin(`urea`.`country`, `urea`.`datetime`) AS `country`,
    toUInt8OrZero(toString(argMin(`urea`.`auth`, `urea`.`datetime`))) AS `auth`,
    toInt64(0) AS `app_unified_id`,
    toUInt8(1) AS `has_app`,
    arrayDistinct(arrayFilter(x -> x > 0, [toInt64(`urea`.`unified_id`)])) AS `subscription_unified_ids`,
    multiIf(lower(toString(argMin(`urea`.`os`, `urea`.`datetime`))) in ('android', 'ios'), lower(toString(argMin(`urea`.`os`, `urea`.`datetime`))), '( Other )') AS `os`,
    '' AS `browser`,
    cast([], 'Array(UInt32)') AS `frontend_release_version`,
    cast([], 'Array(UInt32)') AS `backend_release_version`,
    if(empty(toString(argMin(`urea`.`app_version`, `urea`.`datetime`))), cast([], 'Array(UInt32)'), arrayMap(x -> toUInt32OrZero(x), splitByChar('.', toString(argMin(`urea`.`app_version`, `urea`.`datetime`))))) AS `web_version`,
    toInt64OrZero(toString(argMin(`urea`.`platform`, `urea`.`datetime`))) AS `platform`,
    toString(argMin(`urea`.`type`, `urea`.`datetime`)) AS `type`,
    toUInt8(toDate(toDateTime(intDiv(toInt64(`urea`.`unified_id`), 1000000000)), 'UTC') = toDate(toDateTime(min(toUnixTimestamp(`urea`.`datetime`)), 'UTC'))) AS `is_new`,
    toString(argMin(`urea`.`connection`, `urea`.`datetime`)) AS `connection`,
    multiIf(
        lower(toString(argMin(`urea`.`device_manufacturer`, `urea`.`datetime`))) = 'apple', 'Apple',
        lower(toString(argMin(`urea`.`device_manufacturer`, `urea`.`datetime`))) = 'samsung', 'samsung',
        lower(toString(argMin(`urea`.`device_manufacturer`, `urea`.`datetime`))) = 'xiaomi', 'Xiaomi',
        lower(toString(argMin(`urea`.`device_manufacturer`, `urea`.`datetime`))) = 'google', 'Google',
        '( Other )'
    ) AS `device_manufacturer`
from (
    -- The segment's event filter (uwf) runs on raw events: in the outer query a
    -- name like `type` or `country` is also an aggregated output alias, and the
    -- filter would land on the aggregate (ILLEGAL_AGGREGATION, exp 8147 'Paid').
    -- The app event table has no bot flag, page address, browser or web release
    -- columns: the web predicates on them are dropped and the columns are constants.
    select
        *
    from
        `default`.`ug_rt_events_app`
    where
        ({where_sql})
) as `urea`
where
    `urea`.`date` between toDate(`exp_window_start_dt`) and toDate(`exp_window_end_dt`)
and
    `urea`.`datetime` between `exp_window_start_dt` and `exp_window_end_dt`
and
    `urea`.`unified_id` > 0
and
    `urea`.`params.str_value`[indexOf(`urea`.`params.key`, 'aix_experiment_id')] = {aix_experiment_id_sql}
and
    `urea`.`params.str_value`[indexOf(`urea`.`params.key`, 'aix_variant_id')] != ''
and
    `urea`.`source` = '{client}'
group by
    `unified_id`
having
    ({having_sql})
and
    `variation` > 0
