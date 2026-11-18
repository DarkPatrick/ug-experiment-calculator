with
    toDate('{events_start_date}') as `events_start_date`

select
    min(`urea`.`datetime`) as `first_event_dt`,
    max(`urea`.`datetime`) as `last_event_dt`,
    uniqExact(`urea`.`params.str_value`[indexOf(`urea`.`params.key`, 'aix_variant_id')]) as `arms_cnt`,
    uniqExact(`urea`.`unified_id`) as `users_cnt`
from
    `default`.`ug_rt_events_app` as `urea`
where
    `urea`.`date` >= `events_start_date`
and
    `urea`.`event` = '{entry_event}'
and
    `urea`.`source` = {source_sql}
and
    `urea`.`unified_id` > 0
and
    `urea`.`params.str_value`[indexOf(`urea`.`params.key`, 'aix_experiment_id')] = {aix_experiment_id_sql}
