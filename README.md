# ug-experiment-calculator

Пакет считает метрики и воронки A/B-экспериментов Ultimate Guitar, сохраняет результаты в ClickHouse и умеет генерировать код графиков Apache ECharts и Confluence Chart macro для рассчитанных метрик.

Основной сценарий: по `exp_id` пакет достает настройки эксперимента, собирает пользователей и подписки, считает накопленные значения по вариациям, сравнивает контрольную ветку `1` с остальными вариациями и записывает результаты в ClickHouse.

## Что умеет проект

- Доставать список экспериментов для доменов UG Monetization, UG Product и UG Growth.
- Читать метаданные эксперимента: даты, платформы, вариации, событие старта, конфигурацию и сегменты.
- Создавать и переиспользовать ClickHouse-таблицу пользователей эксперимента `exp_users_{exp_id}`.
- Поддерживать локальные ClickHouse-кэши подписок `subscriptions` и `subscriptions_transactions`.
- Считать monetization-метрики из `metrics.yaml`.
- Считать web/app retention D1/D7/D14 по 15-дневному окну событий после попадания пользователя в эксперимент.
- Считать накопленные значения метрик по дням и вариациям.
- Считать pairwise-статистику для пар `1 vs N`: `mean_0`, `mean_1`, `mean_diff`, `lift`, `ci_low`, `ci_high`, `pvalue`.
- Считать funnel-агрегаты и pairwise-статистику для воронок из `funnels.yaml`.
- Записывать результаты в таблицы `ug_exp_stats`, `ug_exp_results`, `ug_exp_funnel_stats`, `ug_exp_funnel_results`.
- Генерировать ECharts-код для двух графиков одной метрики: lift по дням и доверительные интервалы по дням.
- Генерировать Confluence Chart macro для графика cumulative p-value одной метрики по дням.

## Установка

Проект рассчитан на Python `>=3.13`.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

Зависимости описаны в `pyproject.toml`. Внешний ClickHouse-клиент подключается как:

```toml
clickhouse-worker @ git+https://github.com/DarkPatrick/clickhouse-worker.git@main
```

Для реального запуска нужен доступ к ClickHouse и переменные окружения, которые ожидает `clickhouse_worker`.
`ExperimentCalculatorConfig.from_env()` перед чтением окружения загружает ближайший `.env` от текущей рабочей директории; значения из `.env` имеют приоритет над уже выставленными переменными окружения.

## Быстрый старт

```python
from ug_experiment_calculator import calculate_exp_info

raw_metrics, cumulative_metric_values, pairwise_metric_results, debug_info = calculate_exp_info(123456)
```

`calculate_exp_info` возвращает:

- `raw_metrics`: словарь `{(client, segment): DataFrame}` с сырыми monetization-агрегатами.
- `cumulative_metric_values`: словарь `{(client, segment): DataFrame}` с накопленными значениями метрик в long-формате.
- `pairwise_metric_results`: словарь `{(client, segment): DataFrame}` с pairwise-статистикой метрик.
- `debug_info`: строка с именами последних временных таблиц.

В обычном прод-сценарии важнее не возвращаемые датафреймы, а ClickHouse-таблицы, куда функция записывает результаты.

## Конфигурация

Конфигурация задается через `ExperimentCalculatorConfig`, `.env` или переменные окружения с префиксом `EXPERIMENT_`.
При вызове `ExperimentCalculatorConfig.from_env()` ближайший `.env` от текущей рабочей директории загружается с приоритетом над `os.environ`, а если `.env` не найден, используются только текущие переменные окружения.

```python
from ug_experiment_calculator import ExperimentCalculatorConfig, calculate_exp_info

config = ExperimentCalculatorConfig(
    database="sandbox",
    cluster="ug_core",
    table_prefix="dev_",
    update_subscription_sources=False,
)

calculate_exp_info(123456, config=config)
```

Переменные окружения:

| Переменная | Значение по умолчанию | Описание |
| --- | --- | --- |
| `EXPERIMENT_CH_DATABASE` | `sandbox` | ClickHouse database для создаваемых и читаемых таблиц. |
| `EXPERIMENT_CH_CLUSTER` | `ug_core` | ClickHouse cluster для DDL `ON CLUSTER`. |
| `EXPERIMENT_CH_TABLE_PREFIX` | пусто | Префикс физических таблиц, например `dev_`. |
| `EXPERIMENT_SUBSCRIPTIONS_START_DATE` | `2011-06-01` | Минимальная дата для кэшей подписок. |
| `EXPERIMENT_QUERIES_DIR` | `ug_experiment_calculator/queries` | Директория SQL-шаблонов. |
| `EXPERIMENT_METRICS_YAML_PATH` | `ug_experiment_calculator/metrics.yaml` | Путь к конфигу метрик. |
| `EXPERIMENT_STATS_YAML_PATH` | `ug_experiment_calculator/stats.yaml` | Путь к конфигу summary-статов. |
| `EXPERIMENT_FUNNELS_YAML_PATH` | `ug_experiment_calculator/funnels.yaml` | Путь к конфигу воронок. |
| `EXPERIMENT_DEFAULT_CLIENTS` | `UGT_IOS,UGT_ANDROID,UG_WEB` | Платформы, если в эксперименте не указан список клиентов. |
| `EXPERIMENT_UPDATE_SUBSCRIPTION_SOURCES` | `false` | Обновлять ли кэши `subscriptions` и `subscriptions_transactions` перед расчетом. |
| `EXPERIMENT_MOBWEB_PRODUCT_METRICS_SAMPLE_RATE` | `0.2` | Доля mobweb users для тяжелых app product-метрик после mobweb -> app перехода. |

`table_prefix` применяется к физическому имени таблицы. Например, логическая таблица `ug_exp_results` при `table_prefix="dev_"` станет `sandbox.dev_ug_exp_results`.

## Основной пайплайн расчета

`calculate_exp_info(exp_id)` выполняет такой пайплайн:

1. Читает информацию об эксперименте через SQL-шаблон `get_ug_exp_info.sql`.
2. Парсит `clients_list`, `project` и `segments` из конфигурации эксперимента.
3. Читает историю стартов/остановок из `mysql_u_guitarcom.ab_experiment_history` (`event_id = 5` старт, `event_id = 6` остановка) и строит launch-окна. Самый свежий launch считается основным и пишется под обычным `exp_id`; предыдущие launch-окна получают `exp_launch_id` вида `{exp_id}_launch_1`.
4. Внутри каждого launch-окна восстанавливает исторически активные клиенты из `experiment_attributes` в `ab_experiment_history`. Если client был удален во время эксперимента, он продолжает считаться до timestamp удаления: новые users для него больше не добавляются, но накопленные users остаются основой для метрик и статистик.
5. Если `update_subscription_sources=True`, обновляет таблицы `subscriptions` и `subscriptions_transactions`.
6. Для каждой пары `(client, segment)` создает или обновляет таблицу пользователей `exp_users_{exp_launch_id}`.
   Если в сегменте указан `slice`, создает derived-сегменты из уже готового users-cache без повторного скана сырых событий.
7. Создает временную таблицу подписок `exp_subscription_{exp_launch_id}_{session_id}`.
8. Читает monetization-агрегаты через `monetization_metrics.sql`.
9. Читает retention-агрегаты через `retention_metrics.sql` и подмешивает их к обычным метрикам.
10. Читает и считает воронки, разрешенные для текущей платформы.
11. Считает накопленные агрегаты по метрикам и воронкам.
12. Считает pairwise-статистику, где контрольная вариация всегда `1`.
13. Перезаписывает партиции текущего `output_exp_id/client/segment` в результирующих таблицах.
14. Удаляет временную таблицу подписок.
15. Если `update_rollout=True`, обновляет rollout split-users таблицы `rollout_split_users_{exp_id}` и `ug_exp_rollout_split_users` только для самого свежего launch.

Если таблица результата еще не существует, она создается по схеме датафрейма. Если существует, пакет удаляет только партиции текущего launch-окна, платформы и сегмента, а затем вставляет свежие строки. Для предыдущих launch-окон используется отдельный числовой `output_exp_id`, поэтому замена остается через `DROP PARTITION`, без `DELETE WHERE`. В каждой результирующей строке хранится `updated_at` - дата-время записи свежих данных; для партиции это время последнего пересчета ее строк.

## ClickHouse-таблицы

### Входные и кэш-таблицы

| Таблица | Назначение |
| --- | --- |
| `subscriptions` | Кэш подписок, обновляется блоками по полгода. |
| `subscriptions_transactions` | Кэш транзакций подписок, обновляется блоками по полгода. |
| `exp_users_{exp_launch_id}` | Пользователи launch-окна эксперимента с `client`, `segment`, `segment_hash`. |
| `exp_subscription_{exp_launch_id}_{session_id}` | Временная таблица подписок для одного запуска расчета. |

`subscriptions` хранит атрибуты подписки по `subscribed_dt`. `subscriptions_transactions` хранит события после оформления подписки, включая `charge_dt`, `cancel_dt`, `refund_dt`, `upgrade_dt` и массивы charge-событий. Эти поля добавляются к подписке только во временной таблице `exp_subscription_{exp_launch_id}_{session_id}` через SQL-шаблон `subscriptions_joined_by_sub_date.sql`.

Инкрементальное обновление source-кэшей берет последнюю доступную `subscribed_dt` в кэшах, отматывает старт на 45 дней назад, округляет диапазон до границ месяцев и перечитывает эти партиции. Этот lookback нужен, чтобы триалы, оформленные в конце предыдущего месяца и списавшиеся в новом месяце, получили актуальный `charge_dt` в `subscriptions_transactions`.

Если весь диапазон обновлялся меньше часа назад и в каждом месяце строк в `subscriptions_transactions` столько же, сколько в `subscriptions`, обновление пропускается. Обе таблицы реплицируемые, поэтому `subscriptions_transactions` строится только после `SYSTEM SYNC REPLICA ON CLUSTER` по `subscriptions`, а после сборки каждый блок сверяется по числу строк в месяце: при расхождении блок транзакций пересобирается ещё раз, а если не сошлось и после этого — расчёт падает с ошибкой, а не считает метрики на неполной таблице.

`exp_users_{exp_launch_id}` переиспользуется между запусками. `segment_hash` считается по фильтрам сегмента и контексту набора пользователей: `client`, `clients_options`, `experiment_event_start`, `date_start`, `date_end`. Если этот хэш изменился, строки сегмента удаляются и собираются заново. Для client-ов, удаленных во время активного launch-а, `date_end` берется из истории изменения клиента, поэтому users после удаления не добираются, а уже набранный сегмент продолжает участвовать в итоговых расчетах.

### Slice-сегменты

В конфиге сегмента можно указать опциональный `slice` по полю, которое уже есть в `exp_users_{exp_id}`:

```python
segments: {
    "Total": {
        "pro_rights": "All",
        "slice": "os",
    },
}
```

Пайплайн сначала считает базовый сегмент `Total`, затем материализует derived-сегменты из него через `insert select`: `Total - ios`, `Total - android`, и так далее для всех непустых значений `os`. Такие derived-сегменты проходят тот же расчет метрик, статистик и таблиц, но users не читаются повторно из raw events.

Для `UG_WEB` экспериментов пайплайн различает desktop web и mobweb по `clients_options` и сегменту:

- `platform = [1]` считается обычным web и использует `exp_raw_data_web*.sql`.
- Любые mobweb-платформы (`[2]`, `[2, 3]`) используют `exp_raw_data_mobweb*.sql`.
- Mixed web-конфиг, где для `UG_WEB` одновременно есть `platform = 1` и любая platform `> 1`, разворачивается в два расчетных клиента: `UG_WEB DESKTOP`, затем `UG_WEB MOBWEB`. Отсутствие platform-опции у `UG_WEB` тоже считается mixed web-конфигом: эксперимент запущен на все web-платформы, поэтому desktop и mobweb считаются отдельно. Это не segments/slices: exp users, метрики, статистики, forecast и итоговые report-блоки пишутся и отображаются как разные clients, аналогично отдельным app-клиентам.
- В mixed web-расчете desktop-блок получает desktop/web product-метрики, mobweb-блок получает mobweb-specific product-метрики; `mobweb_app_*` не попадают в desktop, а `web_*` product-метрики не попадают в mobweb.
- Внутри mixed web-расчета desktop-блок использует desktop-шаблон, а mobweb-блок использует mobweb-шаблон, чтобы не терять mobile web аудиторию.

В `exp_users_{exp_id}` есть дополнительные поля для mobweb-сценария:

| Поле | Назначение |
| --- | --- |
| `app_unified_id` | `unified_id` пользователя в app после перехода из mobweb, если найден `Tour Referral Start`. |
| `has_app` | Флаг, что mobweb-пользователь дошел до app-события. |
| `subscription_unified_ids` | Список id, по которым нужно искать подписки: web `unified_id` и, если есть, app `unified_id`. |

Для app/web экспериментов эти поля заполняются дефолтно и не меняют старую логику. Monetization-метрики используют `subscription_unified_ids`, чтобы учитывать подписку, оформленную в app после установки из mobweb.

Mobweb-пользователи собираются по дням через промежуточные таблицы `exp_users_{exp_id}_mobweb_web_users` / `_web_installs` / `_app_users`. Каждый этап пишется и читается отдельным запросом, а балансер ClickHouse может отправить их на разные ноды, поэтому промежуточные таблицы — `ReplicatedMergeTree`, и после каждой записи выполняется `SYSTEM SYNC REPLICA ON CLUSTER`. Таблицы, созданные старыми версиями как обычный `MergeTree`, пересоздаются автоматически, а кэш mobweb-пользователей пересобирается (отдельная версия кэша в `segment_hash`). Та же синхронизация выполняется после каждого дня `exp_users_{exp_id}`, срезов сегментов и записи результатов.

### Результирующие таблицы

| Таблица | Что хранит |
| --- | --- |
| `ug_exp_stats` | Накопленные значения метрик по дням, вариациям, платформам и сегментам. |
| `ug_exp_results` | Pairwise-статистика метрик для пар `1 vs N`. |
| `ug_exp_funnel_stats` | Накопленные значения funnel-переходов по дням и вариациям. |
| `ug_exp_funnel_results` | Pairwise-статистика funnel-переходов для пар `1 vs N`. |

Во всех результирующих таблицах есть поле `updated_at` с DateTime последней записи строки. Так как пересчет сначала удаляет партиции текущего `exp_id/client/segment`, а затем вставляет свежий набор строк, `max(updated_at)` по партиции показывает время ее последнего обновления.

`ug_exp_results` содержит ключевые поля:

- `dt`
- `metric`
- `variation_pair`
- `control_variation`
- `test_variation`
- `mean_0`
- `mean_1`
- `mean_diff`
- `lift`
- `ci_low`
- `ci_high`
- `pvalue`
- `exp_id`
- `base_exp_id`
- `exp_launch_id`
- `client`
- `segment`
- `updated_at`

`ug_exp_stats` хранит summary-статистики из `stats.yaml` в long-формате:

- `dt`
- `variation`
- `metric`
- `value`
- `exp_id`
- `base_exp_id`
- `exp_launch_id`
- `client`
- `segment`
- `updated_at`

В результирующих таблицах `exp_id` остается числовым, потому что существующие таблицы и партиции используют `Int64`. Для самого свежего launch это обычный id эксперимента. Для предыдущих launch-окон используется отдельный отрицательный `output_exp_id`, чтобы `DROP PARTITION` мог быстро заменять только нужное окно. Человекочитаемый ключ хранится в `exp_launch_id`, например `123456_launch_1`; исходный id эксперимента хранится в `base_exp_id`.

## Метрики

Метрики описаны в `ug_experiment_calculator/metrics.yaml`.

Пример:

```yaml
arpu, $:
  - numerator: revenue
  - denominator: members
  - percentage: false
  - variance: arpu_var
  - sources: ["UG_WEB", "UG_IOS", "UG_ANDROID", "UGT_ANDROID", "UGT_IOS"]
  - platforms: ["all"]
  - description: "average revenue per user"
```

Поля метрики:

| Поле | Описание |
| --- | --- |
| `numerator` | Колонка числителя в датафрейме monetization-агрегатов. |
| `denominator` | Колонка знаменателя. |
| `percentage` | Если `true`, `mean_0`, `mean_1`, `mean_diff`, `ci_low`, `ci_high` умножаются на `100`. |
| `distribution` | Сейчас используется `bernoulli` для конверсионных метрик без variance-колонки. |
| `variance` | Колонка дисперсии для revenue/count метрик. |
| `sources` | Список источников/клиентов, для которых считать метрику: `UG_WEB`, `UG_IOS`, `UG_ANDROID`, `UGT_ANDROID`, `UGT_IOS`. Для mixed web расчетные клиенты `UG_WEB DESKTOP` и `UG_WEB MOBWEB` матчятся как source `UG_WEB`. |
| `platforms` | Web-platform bucket: `all`, `desktop` (`platform=1`), `mobile` (`platform>1`), `phone` (`platform=2`), `tablet` (`platform=3`). |
| `domain` | Группа для генераторов таблиц и графиков: `monetization` или `product`. Если поле отсутствует, используется `monetization`. |
| `description` | Человекочитаемое описание. |
| `include_in_summary` | Если `false`, метрика считается и сохраняется, но не попадает в стандартные Confluence/summary-таблицы. По умолчанию `true`. |

Чтобы добавить новую метрику:

1. Убедиться, что `monetization_metrics.sql` возвращает нужные колонки числителя, знаменателя и, если нужно, дисперсии.
2. Добавить блок в `metrics.yaml`.
3. Включить нужные источники в `sources`.
4. Ограничить web-platform bucket через `platforms`, если метрика не должна считаться для всех.
5. Запустить `calculate_exp_info(exp_id)`.

Для `distribution: "bernoulli"` дисперсия считается как `p * (1 - p)`. Для остальных метрик нужна `variance`-колонка.

### Метрика `expected arpu, $`

`expected arpu, $` = `expected_revenue / members`. С версии 0.25.0:

- Оценка покупки. Чистый триал (clean trial) в окне атрибуции считается созревшим, когда `first_charge_expected_dt + запас <= текущее время запроса`; запас равен 1 дню (`trial_maturity_cushion_seconds = 86400`), для web-подписок - 9 дням (`web_trial_maturity_cushion_seconds = 777600`, строка `Charged` из Braintree приходит примерно через 8 дней после списания). Зрелость определяется только по времени: `charge_dt`, `cancel_dt`, `refund_dt` не учитываются.
  - Ожидающий (pending) чистый триал оценивается моделью: `expected_trial_net_price * expected_trial_conversion`, даже если списание или отмена уже видны.
  - Созревший чистый триал и все остальные покупки оцениваются по факту: выручка минус возвраты в течение 14 дней, `0`, если списания в окне не было.
  - Когда все триалы эксперимента созрели, `expected arpu, $` совпадает с `arpu, $`: одинаковы значение, дисперсия и значимость.
- Дисперсия. Метрика использует собственную колонку `expected_arpu_var`, а не `arpu_var`:
  - `expected_arpu_user_var` - выборочная дисперсия ожидаемой выручки по пользователям (одно значение на участника, без покупок - `0`); считается в SQL по дню входа и вариации и объединяется по дням в `calc_cumulative_aggregates` со средними от `expected_revenue`;
  - `expected_pending_trial_var_sum` - сумма `price^2 * p * (1 - p)` по ожидающим чистым триалам (еще не реализованная дисперсия исхода триала);
  - `expected_arpu_var` = кумулятивная `expected_arpu_user_var` + кумулятивная `expected_pending_trial_var_sum` / кумулятивные `members`; выводится в `metrics.py` после кумуляции, в SQL этой колонки нет.
- Эти три колонки не записываются в `ug_exp_stats`. В `ug_exp_results` у строк `expected arpu, $` поле `variance` равно `expected_arpu_var`. Уже посчитанные эксперименты меняются только после пересчета новой версией.
- `expected trial -> charge, %` по-прежнему использует модель для всех чистых триалов.
- С версии 0.25.1 `arpu_var` тоже считается по участникам: это выборочная дисперсия чистой выручки участника, включая OTP и за вычетом возвратов в течение 14 дней (без покупок - `0`). Раньше она считалась по строкам join участник x подписка. Значение `arpu, $` не изменилось, а доверительный интервал и p-value изменились.
- `lifetime_arpu_var` и `arppu_var` по-прежнему считаются по строкам join участник x подписка (это отдельная задача).

Известные ограничения `expected arpu, $`:

- Модельная цена ожидающего триала (`expected_trial_net_price`) не содержит CRM-коэффициента выручки и не уменьшается на возвраты. Так было и до версии 0.25.0, эта версия этого не меняет.
- У только что созревшего триала наблюдается лишь часть 14-дневного окна возвратов, поэтому его фактическая оценка еще может уменьшиться при следующем пересчете.
- Добавленная дисперсия исхода `price^2 * p * (1 - p)` описывает итоговый реализованный ARPU, а не саму текущую оценку. Относительно самой оценки тест консервативен: доверительный интервал шире, p-value больше.
- Ожидающий триал без строки в модели конверсии дает `0` выручки и `0` дисперсии; исходы нескольких ожидающих триалов одного участника считаются независимыми.

### Retention-метрики

Retention считается отдельным SQL-шаблоном `retention_metrics.sql` поверх уже собранной таблицы `exp_users_{exp_id}`. Для каждого дня попадания в эксперимент берется окно событий до `dt + 15 days`, а D1/D7/D14 считаются как пользователи с return-событием в интервалах `24-48`, `24-192` и `24-360` часов от `exp_start_dt`.

Все retention-метрики и retention-статистики размечены `domain: "product"`. Остальные метрики и статистики размечены `domain: "monetization"`. Генераторы таблиц и графиков по умолчанию используют `domain="monetization"`; для продуктового блока передайте `domain="product"`.

Return-события:

| Платформа | События | Метрики |
| --- | --- | --- |
| Web | `Tab View`, `Home View` | `web retention 1d/7d/14d, %` |
| App | `Tab Open`, `App Start`, `Courses Open`, `Shots Open`, `Tabs Open` | `app retention 1d/7d/14d, %` |
| Mobweb | app-события после mobweb -> app перехода | `mobweb app retention 1d/7d/14d, %` |

Mobweb app product-метрики (`mobweb_app_retention_*`, `mobweb_app_tab_view_*`) считаются по deterministic sample исходных web users. По умолчанию берется 20% (`mobweb_product_metrics_sample_rate=0.2`, env: `EXPERIMENT_MOBWEB_PRODUCT_METRICS_SAMPLE_RATE`), counts масштабируются обратно на полный mobweb-трафик. Для CI/p-value используется effective sample size `denominator * sample_rate`, чтобы статистика не выглядела как полный 100% расчет. Эти метрики являются приближенными, но расчет не упирается в полный mobweb x app join.

Внутри одного запуска retention не пересчитывается для сегментов с одинаковыми user-условиями: кэш-ключ строится по raw-user query type, `uwf`, `uhf`, rights-фильтрам и web-platform признакам. Сегменты, отличающиеся только subscription-фильтрами `swf/shf`, переиспользуют один retention-агрегат.

## Воронки

Воронки описаны в `ug_experiment_calculator/funnels.yaml`.

Текущий конфиг содержит `tour_subscription_funnels` для app-платформ:

```yaml
tour_subscription_funnels:
  - enabled: false
  - query: tour_subscription_funnels
  - name: "Tour subscription funnels"
  - description: "APP Funnels for Tour Install Pro trials, Tour Instant Offer charges, and Tour Post Decline Instant Offer subscriptions"
  - conditions:
      platforms: ["UG_IOS", "UG_ANDROID", "UGT_ANDROID", "UGT_IOS"]
```

Чтобы добавить новую воронку:

1. Добавить SQL-шаблон в `ug_experiment_calculator/queries`.
2. SQL должен возвращать `dt`, `variation`, идентификаторы funnel/transition и колонки `denominator_users`, `numerator_users`.
3. Добавить запись в `funnels.yaml`.
4. Указать платформы через `platforms` или `conditions.platforms`.
5. Явно включить расчет через `enabled: true` или `calculate: true`; по умолчанию воронки не считаются.

Воронки считаются отдельно от обычных метрик. Генерация ECharts для воронок пока не реализована.

## ECharts-графики для метрик

Модуль `ug_experiment_calculator.echarts` генерирует код Apache ECharts для одной метрики одного эксперимента, одной платформы и одного сегмента.

Готовый сценарий:

```python
from ug_experiment_calculator import get_metric_echarts_code

js_code = get_metric_echarts_code(
    exp_id=123456,
    metric="arpu, $",
    client="UG_WEB",
    segment="Total",
    lift_element_id="metric-lift-chart",
    ci_element_id="metric-ci-chart",
)
```

На странице должны существовать контейнеры и подключенный ECharts:

```html
<div id="metric-lift-chart" style="height: 420px"></div>
<div id="metric-ci-chart" style="height: 420px"></div>

<script src="https://cdn.jsdelivr.net/npm/echarts/dist/echarts.min.js"></script>
<script>
  // сюда вставляется js_code
</script>
```

Первый график:

- ось X: дата;
- ось Y: `diff, %`;
- отдельная линия для каждой пары вариаций;
- tooltip показывает дату, значение control-ветки, значение test-ветки, абсолютную разницу и lift.

Второй график:

- ось X: дата;
- ось Y: confidence interval;
- красная пунктирная линия на `0`;
- для каждой пары вариаций две линии доверительного интервала;
- пространство между линиями заполнено полупрозрачным цветом;
- tooltip показывает CI и `p-value`.

На обоих ECharts-графиках подписи дат на оси X повернуты на `30` градусов, а пересекающиеся подписи скрываются через `axisLabel.hideOverlap`.

Если данные уже есть в датафрейме или списке словарей, можно не ходить в ClickHouse:

```python
from ug_experiment_calculator import build_metric_echarts_code, build_metric_echarts_options

options = build_metric_echarts_options(rows)
js_code = build_metric_echarts_code(rows)
```

Ожидаемые колонки `rows`:

- `dt`
- `variation_pair`
- `mean_0`
- `mean_1`
- `mean_diff`
- `lift`
- `ci_low`
- `ci_high`
- `pvalue`

Опционально полезны `control_variation` и `test_variation`: если они есть, данные сортируются по ним.

## Confluence-графики p-value и lift

Модуль `ug_experiment_calculator.confluence_charts` генерирует нативные Confluence Chart macro для одной метрики одного эксперимента, одной платформы и одного сегмента.

```python
from ug_experiment_calculator import get_metric_confluence_chart_code

chart_code = get_metric_confluence_chart_code(
    exp_id=123456,
    metric="arpu, $",
    client="UG_WEB",
    segment="Total",
)
```

По умолчанию возвращается Confluence storage format:

```xml
<ac:structured-macro ac:name="chart">
  ...
</ac:structured-macro>
```

Для wiki markup:

```python
chart_code = get_metric_confluence_chart_code(
    exp_id=123456,
    metric="arpu, $",
    client="UG_WEB",
    segment="Total",
    output_format="wiki",
)
```

График:

- размер `250x125`;
- тип `timeSeries`;
- subtitle внутри Chart macro включен по умолчанию;
- ось X содержит даты в формате `yyyy-MM-dd`;
- ось Y содержит `pvalue` для каждой пары вариаций;
- легенда включена;
- добавляется красная серия `α = 0.05` как уровень значимости.

Для компактного графика `max_x_ticks` по умолчанию равен `2`, поэтому Confluence рисует очень мало подписей дат на оси X. `image_format` по умолчанию `png`, потому что нативный Chart macro поддерживает только `png` и `jpg`. Чтобы поменять subtitle или выбрать JPEG:

```python
chart_code = get_metric_confluence_chart_code(
    exp_id=123456,
    metric="arpu, $",
    client="UG_WEB",
    segment="Total",
    max_x_ticks=3,
    title="p-value",
    image_format="jpg",
)
```

Нативный Chart macro поддерживает настройку цветов серий, но не дает надежного параметра для пунктирной линии, поэтому уровень значимости рисуется красной линией без dash-стиля.

График `diff, %` строится аналогично, но берет колонку `lift` и не добавляет уровень значимости:

```python
from ug_experiment_calculator import get_metric_confluence_lift_chart_code

chart_code = get_metric_confluence_lift_chart_code(
    exp_id=123456,
    metric="arpu, $",
    client="UG_WEB",
    segment="Total",
)
```

Если данные уже есть локально:

```python
from ug_experiment_calculator import (
    build_metric_confluence_chart_code,
    build_metric_confluence_lift_chart_code,
)

pvalue_chart_code = build_metric_confluence_chart_code(rows, "arpu, $")
lift_chart_code = build_metric_confluence_lift_chart_code(rows, "arpu, $")
```

Ожидаемые колонки `rows`: `dt`, `variation_pair`, `pvalue` для p-value chart и `lift` для графика `diff, %`. Опционально полезны `control_variation` и `test_variation`.

## Confluence-таблица эксперимента

Модуль `ug_experiment_calculator.confluence_tables` генерирует Confluence storage table по рассчитанным строкам `ug_exp_results`.

```python
from ug_experiment_calculator import get_experiment_confluence_table_code

table_code = get_experiment_confluence_table_code(
    exp_id=123456,
    domain="monetization",
    thousands_separator=True,
)
```

Если в результате несколько платформ, каждая платформа оборачивается в `ac:structured-macro ac:name="ui-expand"` с названием платформы. Внутри платформы первым идет блок сегмента `Total`, затем остальные сегменты; перед каждым дополнительным сегментом добавляется строка на всю ширину таблицы с названием сегмента.

Строки каждого блока:

- `Variation` - заголовок, дальше метрики;
- `Control` - `mean_0`;
- `Variation N` - `mean_1` для test-вариации;
- `diff, %` - `lift`;
- `pvalue` - `pvalue`;
- `cumulatives` - два Confluence Chart macro друг под другом: cumulative p-value и cumulative diff по датам.

Колонки метрик берутся из `metrics.yaml`: только метрики с `table_position > 0` и без `include_in_summary: false`, порядок по `table_position`. Поле `positive` управляет раскраской p-value:

- `pvalue >= 0.05`: `#fffae6`;
- значимый хороший эффект: `#e3fcef`;
- значимый плохой эффект: `#ffebe6`.

Первый столбец, header row и строки названий сегментов имеют цвет `#eae6ff` и bold-текст.

Форматирование значений:

- значения `Control` и `Variation N` используют `prefix` и `suffix` из `metrics.yaml`;
- `diff, %` всегда выводится с суффиксом `%`;
- `pvalue >= 0.05` округляется до 2 знаков после точки, `pvalue < 0.05` - до 3 знаков;
- значения метрик и `diff, %` не используют экспоненциальную запись: `abs(value) >= 1` округляется до 2 знаков после точки, а `abs(value) < 1` - до первых двух ненулевых цифр, если перед ними не больше 5 нулей; иначе выводится `0.00`.
- по умолчанию целая часть числовых значений разделяется запятой по тысячам: `1234` -> `1,234`, `12345.6789` -> `12,345.6789`; чтобы вернуть прежний вид, передайте `thousands_separator=False`.

Из готовых строк:

```python
from ug_experiment_calculator import build_experiment_confluence_table_code

table_code = build_experiment_confluence_table_code(
    rows,
    metrics_yaml_path="ug_experiment_calculator/metrics.yaml",
    domain="monetization",
    thousands_separator=True,
)
```

Ожидаемые колонки `rows`: `dt`, `metric`, `variation_pair`, `mean_0`, `mean_1`, `lift`, `pvalue`, `client`, `segment`. Опционально полезны `control_variation` и `test_variation`.

Для статистик из `ug_exp_stats` есть аналогичная Confluence-таблица, обернутая в свернутый `ui-expand` с названием `Stats`.

```python
from ug_experiment_calculator import get_experiment_stats_confluence_table_code

stats_table_code = get_experiment_stats_confluence_table_code(
    exp_id=123456,
    domain="monetization",
    thousands_separator=True,
)
```

Строки каждого stats-блока:

- `Variation` - заголовок, дальше статистики из `stats.yaml`;
- `Control` - последнее значение variation `1`;
- `Variation N` - последнее значение variation `N`;
- `cumulatives` - один Confluence Chart macro `250x250` с накопленными значениями статистики по дням, серии сгруппированы по вариациям, ось дат ограничена двумя отсечками.

Колонки статистик берутся из `stats.yaml`: только элементы с `table_position > 0` и без `include_in_summary: false`, порядок по `table_position`. Заголовок использует `display_name`, если он задан. Значения используют те же правила форматирования, `prefix` и `suffix`, что и таблица метрик.

Из готовых строк:

```python
from ug_experiment_calculator import build_experiment_stats_confluence_table_code

stats_table_code = build_experiment_stats_confluence_table_code(
    rows,
    stats_yaml_path="ug_experiment_calculator/stats.yaml",
    domain="monetization",
    thousands_separator=True,
)
```

Ожидаемые колонки `rows`: `dt`, `metric`, `variation`, `value`, `client`, `segment`.

## Confluence-таблица дизайна эксперимента

```python
from ug_experiment_calculator import build_design_confluence_table_code

table_code = build_design_confluence_table_code({
    "UGT_IOS": ios_design_df,
    "UGT_ANDROID": android_design_df,
    "UG_WEB": web_design_df,
})
```

На вход передается словарь `platform -> pandas.DataFrame`. В каждом датафрейме ожидаются колонки:
`Metrics`, `Design / each metric`, `Baseline`, `Lift, %`, `MDE`, `Power`, `Alpha`, `Sample size (per variation)`, `Duration (days)`.

Дополнительно можно передать колонку с типом метрики: `Metric type`, `Metric Type`, `metric_type`, `Type` или `type`.
Значение выводится отдельной строкой над названием метрики. Если колонка или значение не переданы, используется `Goal`.

Если имена колонок совпадают полностью, значения берутся по этим именам в указанном порядке. Если в именах есть опечатки или лишние символы, значения берутся в текущем порядке колонок датафрейма, а названия строк все равно выводятся из фиксированного списка выше. Блоки платформ идут горизонтально и разделяются фиолетовой объединенной колонкой.

## Confluence-таблица Design vs Reality check

```python
from ug_experiment_calculator import get_design_reality_check_confluence_table_code

table_code = get_design_reality_check_confluence_table_code(
    7361,
    {
        "UGT_IOS": {"Duration (days)": 7, "Sample size": 10000},
        "UGT_ANDROID": {"Duration (days)": 7, "Sample size": 10000},
    },
)
```

`Duration (days)` и `Sample size` описывают дизайн эксперимента. `Sample size` считается одинаковым на вариацию и подставляется во все variation-колонки. Реальные значения `Experiment` читаются из `ug_exp_stats` по метрике `members` в сегменте `Total`, длительность берется из метаданных эксперимента. В строке `Checks` duration чекбокс отмечается, если реальная длительность не меньше дизайна; sample-size чекбокс отмечается, если проходит SRM-check против равномерного сплита.

В полном Confluence-блоке эксперимента тот же словарь можно передать в `get_experiment_confluence_report_code(..., design_reality_check=...)`, и таблица будет вставлена внутрь expand `Design vs Reality check`. Если `design_reality_check` не передан, expand все равно содержит таблицу, а дизайн-длительность и дизайн-sample size считаются равными `0`.

Для forecast-блока полного отчета можно передать `get_experiment_confluence_report_code(..., daily_users_by_client={"UG_WEB": 12000, "UG_IOS": 8000})`; при валидных положительных значениях для всех выбранных клиентов они будут использованы вместо recent users в rollout forecast.

### Отчет без графиков и отдельная страница с графиками

```python
from ug_experiment_calculator import (
    get_experiment_confluence_charts_code,
    get_experiment_confluence_report_code,
)

report_code = get_experiment_confluence_report_code(7361, separate_charts=True)
charts_code = get_experiment_confluence_charts_code(7361)
```

С `separate_charts=True` (с версии 0.26.0, по умолчанию `False`) в отчете нет графиков и строк `cumulatives`, а внутри каждого клиента три раздела: `Monetization`, `Retention`, `Tab View`. Без параметра отчет не меняется.

`get_experiment_confluence_charts_code(exp_id, clients=None, segments=None, ...)` возвращает только графики: p-value и diff по дням для метрик, значения по дням для статистик. `build_experiment_confluence_charts_code(client_rows)` собирает то же из готовых строк `{client: {"metrics": rows, "stats": rows}}`. Страницы и заголовки создает вызывающий код. Пустая строка означает, что графиков нет и подстраница не нужна; для CRM-эксперимента так всегда.

В `build_experiment_confluence_report_code(..., separate_charts=True)` параметр меняет только разметку: в `client_blocks` нужно передавать таблицы, собранные без графиков. Графики, которые уже есть в таблицах, останутся в отчете, ошибки не будет.

## Latest summary DataFrame

Модуль `ug_experiment_calculator.summary_tables` возвращает две pandas-таблицы по последней доступной дате эксперимента.

```python
from ug_experiment_calculator import get_latest_experiment_summary_tables

results_df, stats_df = get_latest_experiment_summary_tables(exp_id=123456)
```

`results_df` читается из `ug_exp_results` и содержит строки `client`, `segment`, `variation_pair`, `metric`, `description`, `control`, `test`, `diff`, `diff, %`, `ci_low`, `ci_high`, `pvalue`, `color`.

`stats_df` читается из `ug_exp_stats` и содержит строки `client`, `segment`, `metric`, `description`, `variation`, `value`.

Обе таблицы сортируются по `client`, `segment`, `table_position` и variation-полю, все значения возвращаются строками. `results_df` фильтруется и форматируется через `metrics.yaml`, `stats_df` - через `stats.yaml`; строки с `table_position <= 0`, `include_in_summary: false`, отсутствующие в конфиге или не разрешенные для источника через `sources`, не попадают в результат. В колонке `metric` выводится `display_name` из конфига, если он задан. Поле `color` в `results_df` использует ту же p-value раскраску, что Confluence-таблица.

Из готовых строк:

```python
from ug_experiment_calculator import build_latest_experiment_summary_tables

results_df, stats_df = build_latest_experiment_summary_tables(
    results_rows,
    stats_rows,
    metrics_yaml_path="ug_experiment_calculator/metrics.yaml",
    stats_yaml_path="ug_experiment_calculator/stats.yaml",
)
```

## Публичный API

Основные функции верхнего уровня импортируются из `ug_experiment_calculator`.

### Расчет экспериментов

```python
from ug_experiment_calculator import calculate_exp_info
```

- `calculate_exp_info(exp_id, config=None, update_rollout=True)` - полный расчет одного эксперимента. По умолчанию дополнительно обновляет rollout split-users данные для forecast-блока; для отключения передайте `update_rollout=False`.

### Конфигурация

```python
from ug_experiment_calculator import ExperimentCalculatorConfig
```

- `ExperimentCalculatorConfig.from_env()` - собрать конфиг из `.env` и переменных окружения; при конфликте значение из `.env` имеет приоритет.
- `config.full_table(name)` - получить полное имя таблицы с database и table_prefix.
- `config.physical_table(name)` - получить физическое имя таблицы с table_prefix.

### Поиск экспериментов

```python
from ug_experiment_calculator import (
    get_exps_list,
    get_ugm_exps_list,
    get_ugp_exps_list,
    get_ugg_exps_list,
    get_experiment,
)
```

- `get_exps_list(domain)` - список experiment id для указанного домена.
- `get_ugm_exps_list()` - эксперименты UG Monetization.
- `get_ugp_exps_list()` - эксперименты UG Product.
- `get_ugg_exps_list()` - эксперименты UG Growth.
- `get_experiment(id)` - метаданные одного эксперимента.

### Метрики и статистика

```python
from ug_experiment_calculator import (
    calc_cumulative_aggregates,
    calc_metrics_stats_by_variation_pairs,
    calc_stats,
    metric_columns_for_client,
    stats_columns_for_client,
)
```

- `calc_cumulative_aggregates(df)` - накопленные агрегаты по датам и вариациям.
- `calc_metrics_stats_by_variation_pairs(cumulative_df, metrics_yaml_path, control_variation=1, client="", domain=None)` - pairwise-статистика метрик.
- `calc_stats(...)` - низкоуровневый расчет p-value, Cohen's d и confidence interval.
- `metric_columns_for_client(metrics_yaml_path, client, segment=..., clients_options=..., domain=None)` - колонки из `metrics.yaml`, нужные источнику, web-platform bucket и домену.
- `stats_columns_for_client(stats_yaml_path, client, segment=..., clients_options=..., domain=None)` - колонки из `stats.yaml`, нужные источнику, web-platform bucket и домену для записи в `ug_exp_stats`.

### Графики

```python
from ug_experiment_calculator import (
    build_design_confluence_table_code,
    build_design_reality_check_confluence_table_code,
    build_experiment_confluence_table_code,
    build_experiment_stats_confluence_table_code,
    build_latest_experiment_summary_tables,
    build_metric_confluence_chart_code,
    build_metric_confluence_lift_chart_code,
    build_metric_echarts_code,
    build_metric_echarts_options,
    build_stat_confluence_chart_code,
    get_experiment_confluence_table_code,
    get_experiment_stats_confluence_table_code,
    get_design_reality_check_confluence_table_code,
    get_latest_experiment_summary_tables,
    get_metric_confluence_chart_code,
    get_metric_confluence_lift_chart_code,
    get_metric_echarts_code,
    get_stat_confluence_chart_code,
)
```

- `get_metric_echarts_code(..., domain="monetization")` - прочитать `ug_exp_results` и вернуть JS для двух ECharts-графиков метрики.
- `build_metric_echarts_code(rows, ...)` - собрать JS для ECharts из готовых строк.
- `build_metric_echarts_options(rows)` - вернуть два ECharts option-объекта.
- `get_metric_confluence_chart_code(..., domain="monetization")` - прочитать `ug_exp_results` и вернуть Confluence Chart macro для cumulative p-value.
- `build_metric_confluence_chart_code(rows, metric, ...)` - собрать Confluence Chart macro из готовых строк.
- `get_metric_confluence_lift_chart_code(..., domain="monetization")` - прочитать `ug_exp_results` и вернуть Confluence Chart macro для cumulative diff.
- `build_metric_confluence_lift_chart_code(rows, metric, ...)` - собрать lift Confluence Chart macro из готовых строк.
- `get_stat_confluence_chart_code(..., domain="monetization")` - прочитать `ug_exp_stats` и вернуть Confluence Chart macro для cumulative-статистики.
- `build_stat_confluence_chart_code(rows, metric, ...)` - собрать Confluence Chart macro по `dt`, `variation`, `value`.
- `get_experiment_confluence_table_code(..., domain="monetization")` - прочитать `ug_exp_results` и вернуть Confluence storage table по эксперименту.
- `build_experiment_confluence_table_code(rows, metrics_yaml_path=..., domain="monetization")` - собрать Confluence storage table из готовых строк.
- `get_experiment_stats_confluence_table_code(..., domain="monetization")` - прочитать `ug_exp_stats` и вернуть Confluence storage table для статистик внутри `ui-expand` `Stats`.
- `build_experiment_stats_confluence_table_code(rows, stats_yaml_path=..., domain="monetization")` - собрать Confluence storage table для статистик из готовых строк.
- `get_rollout_impact_confluence_table_code(..., domain="monetization", daily_users_by_client=None)` - прочитать latest stats и rollout impact estimate и вернуть Confluence storage table с оценкой эффекта раскатки. `daily_users_by_client` можно передать как `{client: users_per_day}` или строки/`DataFrame` с колонками `client` и `average_daily_users` / `daily_users` / `users_per_day` / `users`; значения должны быть `> 0` для каждого выбранного клиента. Если формат невалидный или клиент пропущен, используется стандартный расчет через rollout recent users.
- `build_rollout_impact_confluence_table_code(stats_rows, impact_rows, stats=..., domain="monetization")` - собрать Confluence storage table с оценкой раскатки из готовых строк. `impact_rows` принимает `expected_affected_users`, пару `average_daily_users` + `experiment_share`, а также простой формат `{client: users_per_day}` / колонку `users_per_day` для ручной сборки таблицы.
- `build_design_confluence_table_code(platform_frames)` - собрать Confluence storage table по словарю датафреймов дизайна эксперимента.
- `get_design_reality_check_confluence_table_code(exp_id, design_rows)` - прочитать actual sample size из `members` Total и собрать Confluence storage table для `Design vs Reality check`.
- `build_design_reality_check_confluence_table_code(experiment_rows, design_rows, ...)` - собрать `Design vs Reality check` из готовых строк actual sample size.
- `get_latest_experiment_summary_tables(..., domain="monetization")` - прочитать latest snapshot из `ug_exp_results` и `ug_exp_stats` и вернуть два отформатированных DataFrame.
- `build_latest_experiment_summary_tables(results_rows, stats_rows, domain="monetization", ...)` - собрать latest summary DataFrame из готовых строк.
- `calculate_rollout_share(exp_id, clients=None, segment_name="Total", ...)` - посчитать по дням и client cumulative-долю пользователей эксперимента среди всех пользователей, засплитованных в эксперимент. Первые попадания split-users сохраняются инкрементально по дням в `rollout_split_users_<exp_id>`, а дневные агрегаты - в `ug_exp_rollout_split_users`.
- `calculate_rollout_impact_estimate(exp_id, clients=None, lookback_days=14, daily_users_by_client=None, ...)` - оценить дневное число пользователей, на которых повлияет раскатка: среднее daily users за последние N полных дней с теми же client/platform/country filters умножается на финальную `experiment_share`. Если передан валидный `daily_users_by_client`, вместо recent users используются эти daily users по client; rollout share продолжает считаться стандартным путем.

### Форматирование значений

```python
from ug_experiment_calculator import (
    add_thousands_separator,
    apply_number_affixes,
    format_diff_percent,
    format_integer_value,
    format_metric_number,
    format_metric_value,
    format_plain_number,
    format_pvalue,
)
```

- `format_metric_number(value, thousands_separator=True)` - округлить число для табличного отображения без экспоненциальной записи.
- `format_metric_value(value, prefix="$", suffix="%", thousands_separator=True)` - добавить префикс/суффикс к отформатированному значению.
- `apply_number_affixes(value, prefix="$", suffix="%")` - добавить префикс/суффикс к готовой числовой строке, сохраняя знак перед префиксом.
- `add_thousands_separator(value)` - добавить разделитель тысяч в готовую числовую строку.
- `format_integer_value(value, default="", thousands_separator=True)` - округлить число до целого и отформатировать как строку.
- `format_diff_percent(value, thousands_separator=True)` - отформатировать lift/diff и добавить `%`.
- `format_pvalue(value, thousands_separator=True)` - отформатировать p-value по правилам Confluence-таблицы.
- `format_plain_number(value, thousands_separator=True)` - вывести число без экспоненциальной записи и без табличного округления.

### Воронки

```python
from ug_experiment_calculator import (
    calc_cumulative_funnel_aggregates,
    calc_funnel_stats_by_variation_pairs,
    funnel_calculation_enabled,
    load_funnels_config,
    funnel_enabled_for_client,
)
```

- `calc_cumulative_funnel_aggregates(df)` - накопленные denominator/numerator и conversion по funnel-переходам.
- `calc_funnel_stats_by_variation_pairs(cumulative_df, control_variation=1)` - pairwise-статистика воронок.
- `funnel_calculation_enabled(funnel_config)` - проверить, включен ли расчет воронки.
- `load_funnels_config(path)` - загрузить `funnels.yaml`.
- `funnel_enabled_for_client(funnel_config, client)` - проверить, включен ли расчет воронки и разрешена ли она для платформы.

### ClickHouse helpers

```python
from ug_experiment_calculator import (
    clear_exp_temp_tables,
    drop_table,
    drop_exp_partitions,
    update_subscription_source_tables,
    update_trial_conversion_model,
)
```

- `update_subscription_source_tables()` - обновить кэши подписок.
- `update_trial_conversion_model()` - обновить дневную таблицу `trial_conversion_model` с expected trial-to-charge conversion по `(platform, tier, base_price_int)`; при `EXPERIMENT_CH_TABLE_PREFIX` физическое имя получает тот же префикс.
- `create_experiments_subscription_table(exp_info, client, segment, ...)` - создать временную joined-таблицу подписок для одного расчета; именно эту таблицу нужно передавать в низкоуровневые subscription/monetization SQL.
- `get_monetization_metrics(..., subscription_table, ...)` - низкоуровневый helper, ожидающий `subscription_table` из `create_experiments_subscription_table`; raw `subscriptions` не подходит, потому что в ней нет `charge_dt`.
- `drop_exp_partitions(...)` - удалить партиции конкретного `exp_id/client/segment` из результирующей таблицы.
- `clear_exp_temp_tables()` - удалить временные таблицы, найденные SQL-шаблоном `get_sloperator_temp_tables.sql`.
- `drop_table(table_name)` - удалить таблицу на кластере.

## SQL-шаблоны

SQL-шаблоны лежат в `ug_experiment_calculator/queries` и читаются через `get_query(query_name, params)`.

Ключевые шаблоны:

| Шаблон | Назначение |
| --- | --- |
| `get_ug_exp_info.sql` | Метаданные эксперимента. |
| `get_ug_exps_ids_to_calc.sql` | Список экспериментов по домену. |
| `exp_raw_data_web.sql` / `exp_raw_data_mobweb.sql` / `exp_raw_data_app.sql` | Схема таблицы пользователей эксперимента. |
| `exp_raw_data_web_insert.sql` / `exp_raw_data_mobweb_insert.sql` / `exp_raw_data_app_insert.sql` | Инкрементальная вставка пользователей по дням. |
| `subscriptions_store_by_sub_date.sql` | Сбор подписок в кэш. |
| `subscription_transactions_store_by_sub_date.sql` | Сбор транзакций в кэш. |
| `subscriptions_joined_by_sub_date.sql` | Временная таблица подписок для эксперимента. |
| `monetization_metrics.sql` | Monetization-агрегаты по вариациям и датам. |
| `tour_subscription_funnels.sql` | Текущая funnel-логика. |
| `rollout_split_users_daily.sql` | Инкрементальная дневная вставка первых попаданий пользователей, засплитованных в эксперимент. |
| `rollout_recent_users_daily.sql` | Среднее количество активных пользователей в день для оценки раскатки. |
| `create_table_template.sql` | DDL-шаблон для Replicated ClickHouse-таблиц. |
| `create_transient_table_template.sql` | DDL-шаблон для нереплицируемой `MergeTree`; используется только для `exp_subscription_*`, которая заполняется на каждой ноде одной командой `create ... on cluster ... as select`. |

## Bandit-эксперименты (aix)

Пакет умеет считать multi-armed-bandit эксперименты системы **aix** (AI Experimentor), которые живут вне UG A/B админки. Их идентификатор - строковый slug (`ug_seasons_sale_banner_iter_4`), а группы - **арм**ы, чьи id приходят в event-параметре `aix_variant_id` на `default.ug_rt_events_web`. Вход в когорту - событие `Bandit Experiment User Participate`.

```python
from ug_experiment_calculator import calculate_exp_info

calculate_exp_info("ug_seasons_sale_banner_iter_4")
```

`calculate_exp_info` сам распознает slug (`is_bandit_experiment_id`) и меняет **только первый шаг** пайплайна - сбор когорты; шаги 2-4 (subscription source, `monetization_metrics.sql`, накопления/сравнения) переиспользуются без изменений, ни одна метрика не переименована.

Как это устроено:

- **Окно эксперимента** берется из самих participate-событий (нижняя граница скана - `EXPERIMENT_BANDIT_EVENTS_START_DATE`, по умолчанию `2026-08-01`); статус running/closed уточняется по snapshot-таблицам lifecycle-поллера (`ug_monetization_aix_lifecycle_*`), если они есть.
- **Числовой `output_exp_id`** для партиций результата выдается slug-у один раз из реестра `ug_exp_bandit_experiments` (диапазон от `-1 000 000 001` вниз); человекочитаемый slug хранится в `exp_launch_id`.
- **Арм -> номер вариации** назначается один раз и никогда не перенумеровывается (реестр `ug_exp_bandit_arms`): `control` -> 1, остальные по порядку первого появления; новые армы дописываются после максимума. Там же лежат факты арма: окно экспозиции (min/max его participate-событий), число participants и arm-switcher-ов.
- **Когорта** (`exp_raw_data_bandit.sql`, расчетный клиент `UG_WEB BANDIT`, обе web-платформы) - one row per user по **first-touch**: арм с первого participate-события в окне; колонки `arm` и `is_arm_switcher` дописаны к обычной схеме exp_users. Свитчеры не выбрасываются - они остаются в first-touch арме и считаются. Когорта пересобирается целиком при каждом расчете (инкремент по дням не используется, потому что флаг свитчера меняется задним числом).
- **Денominator bandit-метрик - `participants`** (distinct users на participate-событии). Колонку `participants` выдает только bandit-резолвер, а bandit-метрики в `metrics.yaml` включены только для bandit-клиентов (`UG_WEB BANDIT`, а для app-пулов `UGT_IOS BANDIT` / `UGT_ANDROID BANDIT`) - подстановка другой популяции невозможна по построению. Для когорты бандита `members` из monetization-агрегатов численно равен `participants` (вход в когорту и есть participate), поэтому существующие метрики применяются как есть: для `UG_WEB BANDIT` - метрики web-клиента (`arpu, $`, `trial -> charge, %`, web retention), для `UGT_IOS BANDIT` / `UGT_ANDROID BANDIT` - метрики обычного app-эксперимента своей платформы (`UGT_IOS` / `UGT_ANDROID`: `arpu, $`, `trial -> charge, %`, app retention), без web-only метрик.
- **Воронка баннера** (`bandit_funnel_metrics.sql`, метрики с subdomain `bandit_funnel`): participants -> banner view -> click -> plans -> checkout -> purchase success (+ banner close как annoyance-прокси); знаменатель каждого шага - предыдущий шаг. Считаются только события, тегированные `aix_experiment_id` этого эксперимента (как в референсе Redash 28893) - нетегированные Landing Plans View / PURCHASE_SUCCESS это органический трафик, а не воронка баннера, поэтому шаги после регистрации - задокументированный lower bound. Арм шага берется из собственного `aix_variant_id` события, с fallback на first-touch арм при пустом параметре.
- **Значимость подавлена by design**: `calc_metrics_stats_by_variation_pairs(..., suppress_significance=True)` пишет pairwise-строки (mean/lift против арма `control`) с `pvalue`/`ci_low`/`ci_high` = NaN - размеры армов эндогенны (бандит дает трафик победителям), фиксированный p-value невалиден. Значимость существует только на обертке - обычном admin-эксперименте с holdout-вариацией, который считается обычным `calculate_exp_info(<admin_id>)`.
- **Реконсиляция с aix-счетчиками** выполняется один раз: наш `participants -> banner click` против `exposures/conversions` из `ug_monetization_aix_lifecycle_arm_snapshots`; остаточное расхождение записывается в `ug_exp_bandit_reconciliation` и далее только читается отчетами (разрыв структурный: другой дедуп, кумулятивные счетчики aix, ожидание ассайнмента до 1500 мс). Пока эксперимент идет, запись не перезаписывается. После окончания эксперимента (lifecycle-статус не `active`) ближайший расчет один раз перезаписывает ее по полному окну, чтобы гейт покрывал итоговые цифры и все армы; запись, сделанная после закрытия эксперимента в aix (`closed_at` из `ug_monetization_aix_lifecycle_conclusions`), считается финальной и дальше только читается - даже если после закрытия продолжают приходить отдельные participate-события с закэшированных страниц и сдвигают конец окна. Без `closed_at` финальной считается запись, чей `window_end` дошел до конца окна. Внеплановая перезапись - `reconcile_bandit_experiment(..., force=True)`.
- **Rollout-блок не считается** для бандита (нет админского сплита).

**App-пулы (UG app, iOS/Android).** Слаги с префиксом `ug_app_ios_` и `ug_app_android_` (например `ug_app_ios_sale_banner`, `ug_app_android_sale_banner` под admin-оберткой 8129) считаются тем же `calculate_exp_info(slug)`, но из `default.ug_rt_events_app` и под своим расчетным клиентом: `ug_app_ios_*` -> `UGT_IOS BANDIT` (source `UGT_IOS`), `ug_app_android_*` -> `UGT_ANDROID BANDIT` (source `UGT_ANDROID`). Клиент выбирается по префиксу слага (`bandit_client_for_slug`), часть после платформы не проверяется, поэтому `_stand`-пулы и новые поверхности идут тем же путем. Одна платформа на слаг: iOS и Android не смешиваются друг с другом и с web, AU-источники `UG_IOS` / `UG_ANDROID` исключены. Слаг `ug_app_` с другой платформой (например `ug_app_web_x`) падает с `ValueError` с именем слага до любого запроса и записи. Остальные слаги, включая `ug_mobweb_bss_ios` / `ug_mobweb_bss_android`, остаются web-слагами (`UG_WEB BANDIT`, `ug_rt_events_web`) без изменений.

- Окно, армы, когорта, admin-обертка и воронка читаются `_app`-двойниками web-шаблонов (`bandit_experiment_window_app.sql`, `bandit_arm_discovery_app.sql`, `exp_raw_data_bandit_app.sql`, `bandit_admin_wrapper_candidates_app.sql`, `bandit_funnel_metrics_app.sql`); правила окна, first-touch, реестра армов и реконсиляции те же, что у web.
- Метрики: для `UGT_IOS BANDIT` / `UGT_ANDROID BANDIT` включены стат `participants`, все метрики и статы обычного app-эксперимента своей платформы (`UGT_IOS` / `UGT_ANDROID` - базовый клиент гейта) и per-arm воронка Sale Banner: `participants -> sale banner view, %` и `participants -> sale banner click, %` (стат-колонки `banner_view_user_cnt` / `banner_click_user_cnt`, в app это `Sale Banner View` / `Sale Banner Click`). Web-only метрики и web-воронка Permanent Banner (`participants -> banner view, %` и остальные метрики только для `UG_WEB BANDIT`) для app-пулов не включаются. Обычные app-эксперименты (клиенты `UGT_IOS` / `UGT_ANDROID`) bandit-строк не получают.
- App-пулы не попадают в автодискавери (`get_bandit_exps_list` оставляет только origin `www.ultimate-guitar.com`) - их считают по слагу вручную.

**Автодискавери бандитов.** `get_bandit_exps_list()` - bandit-аналог `get_exps_list`: возвращает слаги экспериментов production-origin `www.ultimate-guitar.com` (стенды `*.lan` отфильтровываются по хосту) со статусом `active` плюс завершенные/приостановленные за последние 30 дней (`include_ended_days`; зеркалит классическую семантику "status = 1 или закончился <=30 дней назад"). Источник - живой инстанс aix (`GET /api/experiments`, креды `AI_BANDIT_URL` / `AI_BANDIT_LOGIN` / `AI_BANDIT_PASSWORD` из `.env`); при их отсутствии или недоступности API список берется из снапшотов lifecycle-поллера в ClickHouse (5-минутное зеркало того же инстанса). `closed_at` берется из lifecycle-conclusions, при отсутствии - `created_at` как прокси.

```python
from ug_experiment_calculator import calculate_exp_info, get_bandit_exps_list

for slug in get_bandit_exps_list():
    calculate_exp_info(slug)
```

`get_bandit_experiments()` возвращает тот же список с деталями (status, origin, product_id, created_at, closed_at).

**Автоопределение admin-обертки.** Связку "слаг <-> admin-эксперимент с holdout" (например `ug_seasons_sale_banner_iter_4` <-> 7832) определяет `resolve_bandit_admin_experiment(exp_info)`, приоритеты: (1) закэшированная связка в `ug_exp_bandit_experiments` (колонка `admin_exp_id`), (2) admin-эксперимент, чья `Configuration` упоминает слаг (ручной override - просто впишите слаг в конфигурацию обертки), (3) эмпирика из participate-событий: обертка - это admin-эксперимент, который покрывает ~100% партиципантов и чья вариация 1 (holdout) среди них выедена (holdout не получает aix-контент и participate не шлет; пороги: coverage >= 0.95, доля вариации 1 <= 0.2%, tie-break - перекрытие окон). Успешный резолв кэшируется в реестре; `calculate_exp_info` по слагу резолвит связку автоматически, а `get_bandit_experiment_confluence_report_code(slug)` без `admin_exp_id` подставляет ее в Read 1 сам (явный аргумент всегда важнее). Если резолв не удался - в лог пишется предупреждение и отчет просит явный `admin_exp_id`.

Отчет - two-read (`ug_experiment_calculator.bandit_report`):

```python
from ug_experiment_calculator import get_bandit_experiment_confluence_report_code

report_code = get_bandit_experiment_confluence_report_code(
    "ug_seasons_sale_banner_iter_4",
    admin_exp_id=7832,   # обертка с holdout; None - только per-arm блок
    top_arms=10,
)
```

Read 1 - фиксированный admin-A/B (holdout против AI-bucket), единственный слой со значимостью. Read 2 - описательная per-arm таблица: армы колонками (control первым, дальше топ по participants, хвост сгруппирован в одну колонку "other N arms"), у каждого арма рядом со значениями метрик - participants, окно экспозиции, arm-switcher share (метка `contaminated` при >5%) и aix exposures; p-value нет by design. Плюс expand с записанной реконсиляцией. Значения per-arm таблицы пересчитываются из счетчиков `ug_exp_stats` (numerator/denominator метрики), поэтому сгруппированная колонка точная, а пул из 76 армов остается читаемым.

## CRM-эксперименты (Bloomreach)

CRM-рассылки с A/B-сплитом заводятся в админке автоматически как `Imported experiment [BLOOMREACH/<hex>]` с `provider_id = 1`: Bloomreach делит получателей одной кампании и пишет `AB Test Start` в `monetisation_crm.ug_bloomreach_campaign_events`. У такой строки нет события старта, `clients_options` и сегментов, а app/web-когорты этих получателей не видят, поэтому `get_experiment(<id>)` по `provider_id = 1` переключает эксперимент в CRM-режим (`ug_experiment_calculator.crm`):

```python
from ug_experiment_calculator import calculate_exp_info, get_crm_exps_list

calculate_exp_info(8018)          # CRM-режим включается сам по provider_id = 1
for exp_id in get_crm_exps_list():  # старт <= 30 дней назад, archive = 0
    calculate_exp_info(exp_id)
```

- **Окно** - сами события `AB Test Start` этой кампании (`bm_campaign_id = provider_experiment_id`), а не даты админки: imported-эксперимент часто месяцами висит `status = 1` после разовой отправки.
- **Когорта** (`exp_raw_data_crm.sql`, клиент `UG_CRM`) - одна строка на получателя Bloomreach (`user_id`); вариация - большее из значений по числовому id и по hex id (как в CRM-дашборде Redash 748). Ключ участника - синтетический `unified_id = -user_id`, поэтому Members совпадает с `uniqExact(user_id)` дашборда. Реальные идентичности лежат в `subscription_unified_ids`: `unified_id` из события плюс все `unified_id`, под которыми тот же `user_id` подписывался в окне. На exp 8018 только ~1/3 покупок получателя сделана под `unified_id` из email-события, поэтому связка только по `unified_id` теряла бы большинство покупок. Когорта пересобирается целиком при каждом расчете.
- **Окно атрибуции - 3 дня** (`attribution_window_seconds` в exp_info, CRM-процесс: n_days_window = 3). В `monetization_metrics.sql` окно стало параметром `{attribution_window_seconds}`; для всех остальных экспериментов это по-прежнему 7 дней (604800).
- **Источник подписок**: вне CRM-режима email-покупки по-прежнему исключаются (`funnel_source not like '%email%'`), в CRM-режиме - нет. CRM-покупка = `funnel_source like '%email%'` **или** `utm_medium = crm` в `monetisation_paid_ua.marketing_ug_subs_attribution_dbt` (`email_*` покрывает ~92% utm-CRM покупок на вебе, остальное видно только в атрибуции - как в Redash 22205).
- **Сегменты** строятся автоматически: `Total` - все покупки получателей (After Split, любой источник, аналог Redash 22202); `CRM purchases` - только CRM-покупки (After Split pure CRM, аналог 22205); `Campaign purchases` - покупки по UTM-кампаниям, которые кликали получатели этой рассылки (After Click, аналог 22199). Сегменты из Configuration админки добавляются после них (одноименные стандартным игнорируются): `uwf` фильтрует сырые события `ug_bloomreach_campaign_events` (например, `bm_country = 'US'`), `swf` / `shf` - подписки, rights-фильтры сбрасываются в `All` с warning, потому что у событий Bloomreach нет прав.
- **Дейли-крон** (`analytics-tools`, группа `crm`) берет CRM-эксперимент, как и любой другой, только когда в его Configuration есть непустой блок `segments`: так владелец помечает сплит как настоящий эксперимент, а импортированные служебные рассылки (ToS) не считаются. `get_crm_exps_list()` сам этот фильтр не применяет.
- **Деньги**: к CRM-покупкам (флаг `is_crm_subscription`) поверх сторовой комиссии применяются доп. коэффициенты CRM-команды: вне US/CA x0.84 на iOS и Android, на Android еще x0.95 (`crm_revenue_coeff`). Веб и не-CRM покупки не меняются. Правило второго года iOS (0.7 в первый год, 0.85 дальше) уже есть в `lifetime_revenue`.
- **Email-метрики** (`crm_email_metrics.sql`, subdomain `crm_email`, только для `UG_CRM`): флаги 0/1 на получателя в окне атрибуции - Sent, Delivered, Opened, Clicked (без consent-ссылок), Consent Reject; метрики `sent -> delivered, %`, `delivered -> opened, %`, `opened -> clicked, %`, `delivered -> clicked, %`, `delivered -> unsubscribed, %` - доли получателей с z-тестом. CRM-дашборд считает кортежи (campaign, action, date), поэтому абсолюты могут немного отличаться.
- **Не считаются** для CRM: app/web retention и tab views (когорта по `user_id` Bloomreach), воронки tour и rollout (разовая отправка).

**Блок итогов по CRM-шаблону.** `get_experiment_confluence_report_code(<id>)` для CRM-эксперимента сам переключается на `crm_report.get_crm_experiment_confluence_report_code` - разметку страницы CRM-команды "UG AI Analytics & CRM" (852003068): строка-шапка (split, день чтения, окно 3 дня, id), пустые Decision / Next steps, Email campaign, Landing funnel (пошаговая таблица + короткая версия), After Click (сегмент `Campaign purchases`), пустые Insights / Insight summary. Это первое чтение: его публикуют, как только у каждой рассылки закрылось 3-дневное окно атрибуции, и After Split в нем нет - в шапке написано, что After Split придет пост-анализом, когда созреют триалы. Без Forecast, Design vs Reality и expand-ов по клиентам. Все A/B-таблицы - строки A / B / `diff, %` / `p-value`, метрики в колонках (у воронки шаги в строках и колонки A, B, A %, B %, diff, p-value); diff относительный, у денег - в $; выручка и ARPPU - целые доллары, revenue per 1000 delivered - с центами; p-value помечается 🟢 / 🔴 / ⬜ с учетом направления метрики (`positive`). Текст, за который отвечает аналитик (Q&A-строки блоков, Decision, Next steps, Insights), остается пустым. `crm_include_landing_funnel=False` убирает воронку для теста, который не трогает пейволл.

**After Split как пост-анализ.** `get_crm_after_split_post_analysis_code(<id>)` (`crm_report`, экспортируется из пакета) возвращает отдельный блок пост-анализа After Split: заголовок Post-analysis, строку-шапку (день и дата чтения, id эксперимента), expand After Split на сегменте `CRM purchases` (та же таблица и то же описание, что раньше были в блоке итогов) и пустой Post-analysis summary. Его публикуют после 7-го дня, когда созрели триалы (pending trials по `UG_CRM` / `CRM purchases`), внутри уже опубликованного блока рассылки после Insights. Для не-CRM эксперимента вызов бросает `ValueError`.

**Метрики CRM-чтения вне stats-таблиц** (`ug_experiment_calculator.crm_metrics`). Считаются по запросу поверх уже посчитанной когорты (`exp_users_<id>`) и собственного SQL подписок калькулятора, подставленного подзапросом: новых таблиц не создают, числители совпадают с `ug_exp_stats`. Возвращают длинные DataFrame, оформление - на вызывающем.

```python
from ug_experiment_calculator import get_crm_extra_metrics, get_crm_landing_funnel, get_crm_payment_mix

get_crm_extra_metrics(8018, segment="CRM purchases")       # After Split
get_crm_extra_metrics(8018, segment="Campaign purchases")  # After Click
get_crm_landing_funnel(8018)                               # {"users": ..., "conversion": ...}
get_crm_payment_mix(8018, segment="CRM purchases")
```

- `get_crm_extra_metrics` - `revenue per 1000 delivered, $` (выручка сегмента / получатели с Email Delivered x 1000) и `clicks -> charges, %` (чарджи сегмента / кликнувшие получатели). Обе - отношения сумм по участникам, p-value против контроля по дельта-методу через `metrics.calc_stats`.
- `get_crm_landing_funnel` - воронка пейволла: Landing Open (`Landing Upgrade Open` с `utm_campaign` из кампаний этой рассылки, в окне атрибуции) → `Landing Instant Pay Available` → `Landing Ambulance View` (emergency offer) → Checkout View после первого Ambulance View (у offer нет accept-события) → `Landing Checkout View` → `Landing Purchase Click` → `PURCHASE_SUCCESS`. Связь с участником по `user_id` (лендинг открывается залогиненным из письма). Срезы `all` / `desktop` / `mobile` по реальному устройству первого открытия (`platform` 1 / 2-3), z-тесты конверсий шагов.
- `get_crm_payment_mix` - зачардженные подписки сегмента по способу оплаты первого чарджа (`ug_subscriptions_events.payment_method`), доли и chi-square p-value микса против контроля.
- `get_crm_landing_steps` - пошаговая воронка лендинга в разметке CRM-шаблона: на каждом шаге считаем, кто купил, дальше идут только некупившие (купил прямо на пейволле / ушел на чекаут и купил или ушел / ушел с пейволла / увидел emergency offer / купил из него / не купил ничего). Место покупки = `step` последнего `Landing Checkout View` перед первым `PURCHASE_SUCCESS` (`paywall` - платежная кнопка на самом пейволле, иначе чекаут), покупка до первого `Landing Ambulance View` - основной оффер, после - emergency, кошелек = `payment_method` первого чарджа (Apple Pay / Google Pay).
- Сверено на exp 8018 с опубликованной CRM-страницей: Landing Open 741 / 762 против 752 / 778 на странице, конверсии и их значимость совпадают; выручка в числителе равна `revenue` из `ug_exp_stats`.

## Важные допущения и ограничения

- Контрольная вариация сейчас жестко считается равной `1` в основном пайплайне.
- Pairwise-результаты строятся только как `1 vs N`, без сравнения test-вариаций между собой.
- ECharts и Confluence-графики реализованы только для обычных метрик; графики для воронок нужно добавлять отдельно.
- `calculate_exp_info` может обновлять большие ClickHouse-кэши подписок. Для локальной разработки часто удобнее ставить `EXPERIMENT_UPDATE_SUBSCRIPTION_SOURCES=false`.
- Таблицы создаются по схеме первого датафрейма. Если добавляется новая колонка, для funnel-таблиц есть `ensure_table_columns`, но для остальных изменений схемы может понадобиться ручная миграция.
- `metrics.yaml` хранит элементы как список одноэлементных словарей; код нормализует их в обычный словарь через `normalize_metric_config`.
- `funnels.yaml` устроен так же и нормализуется через `normalize_funnel_config`.

## Как продолжать разработку

Для другого агента или разработчика самая короткая карта такая:

1. Главный orchestration-файл: `ug_experiment_calculator/calculator.py`.
2. ClickHouse I/O, создание таблиц и SQL-шаблоны: `ug_experiment_calculator/repository.py`.
3. Статистика, накопления, YAML-логика метрик и воронок: `ug_experiment_calculator/metrics.py`.
4. Конфиг окружения и имена таблиц: `ug_experiment_calculator/config.py`.
5. Генерация ECharts: `ug_experiment_calculator/echarts.py`.
6. Генерация Confluence Chart macro: `ug_experiment_calculator/confluence_charts.py`.
7. Генерация Confluence summary tables: `ug_experiment_calculator/confluence_tables.py`.
8. Latest summary DataFrame: `ug_experiment_calculator/summary_tables.py`.
9. Общие цвета таблиц: `ug_experiment_calculator/colors.py`.
10. Форматирование значений для таблиц: `ug_experiment_calculator/value_formatting.py`.
11. Публичные импорты: `ug_experiment_calculator/__init__.py`.
12. Метрики добавляются в `ug_experiment_calculator/metrics.yaml`.
13. Summary-статы добавляются в `ug_experiment_calculator/stats.yaml`.
14. Воронки добавляются в `ug_experiment_calculator/funnels.yaml` и `ug_experiment_calculator/queries`.

Перед изменениями в расчетах полезно прогнать:

```bash
python -m compileall ug_experiment_calculator
```

Если доступен ClickHouse и `clickhouse_worker`, дополнительно стоит запустить расчет на небольшом эксперименте или собрать ECharts-код для уже рассчитанного `exp_id`.
