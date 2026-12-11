-- Провенанс нормализации: запуски, метод и запуск у связей, решения оператора, неразрушающее слияние.

create table normalization_run (
    run_id                              bigserial                       primary key,
    component                           text                            not null,
    platform                            text,
    code_version                        text,
    config                              jsonb,
    started_at                          timestamp without time zone     not null default now(),
    finished_at                         timestamp without time zone,

    constraint ch_normalization_run_component
        check (component in ('etl', 'nlp', 'manual', 'research'))
);


-- mapping_dim_*.method: reference, exact, fuzzy_dict, self_hub, self_member, nlp, manual.
-- match_log_*.method дополнительно допускает tag_extract.
-- dim_*.merged_into: запись слита в другую, строка не удаляется, отмена по link_decision_item.

do $$
declare
    d text;
begin
    foreach d in array array[
        'country', 'currency', 'employer', 'employment', 'experience', 'field', 'grade',
        'language', 'language_level', 'location', 'platform', 'schedule', 'skill'
    ] loop
        execute format(
            'alter table mapping_dim_%1$s
                 add column method          text,
                 add column run_id          bigint references normalization_run (run_id),
                 add column created_at      timestamp without time zone,
                 add column deactivated_at  timestamp without time zone,
                 add constraint ch_mapping_dim_%1$s_method check (method in (
                     ''reference'', ''exact'', ''fuzzy_dict'', ''self_hub'', ''self_member'', ''nlp'', ''manual''))',
            d);
        execute format('alter table mapping_dim_%1$s alter column created_at set default now()', d);

        execute format(
            'alter table match_log_%1$s
                 add column method  text,
                 add column run_id  bigint references normalization_run (run_id),
                 add constraint ch_match_log_%1$s_method check (method in (
                     ''exact'', ''fuzzy_dict'', ''self_hub'', ''self_member'', ''tag_extract''))',
            d);

        execute format(
            'alter table dim_%1$s
                 add column merged_into  bigint references dim_%1$s (%1$s_id),
                 add column merged_at    timestamp without time zone,
                 add constraint ch_dim_%1$s_not_self_merged check (merged_into is distinct from %1$s_id)',
            d);

        execute format('create index on dim_%1$s (merged_into) where merged_into is not null', d);
    end loop;
end $$;


-- link_decision: accepted — кандидат слит в эталон, rejected — пара больше не предлагается.
-- Отмена не удаляет строку, а ставит reverted_at.

create table link_decision (
    decision_id                         bigserial                       primary key,
    run_id                              bigint                          references normalization_run (run_id),
    parent_decision_id                  bigint                          references link_decision (decision_id),
    dimension                           text                            not null,
    candidate_id                        bigint                          not null,
    candidate_value                     text                            not null,
    target_id                           bigint                          not null,
    target_value                        text                            not null,
    method                              text                            not null,
    score                               real,
    features                            jsonb,
    decision                            text                            not null,
    decided_by                          text,
    decided_at                          timestamp without time zone     not null default now(),
    reverted_at                         timestamp without time zone,
    reverted_by                         text,

    constraint ch_link_decision_decision check (decision in ('accepted', 'rejected')),
    constraint ch_link_decision_method check (method in ('nlp', 'manual', 'cascade'))
);

create index on link_decision (dimension, candidate_id);
create index on link_decision (dimension, target_id);
create unique index uq_link_decision_rejected
    on link_decision (dimension, candidate_id, target_id)
    where decision = 'rejected' and reverted_at is null;


-- kind: bridge_moved, bridge_dropped, fact_updated, mapping_moved, parent_moved, merged_redirect.
create table link_decision_item (
    item_id                             bigserial                       primary key,
    decision_id                         bigint                          not null references link_decision (decision_id),
    kind                                text                            not null,
    vacancy_id                          bigint,
    mapping_id                          bigint,
    new_mapping_id                      bigint,
    entity_id                           bigint,
    extra                               jsonb,

    constraint ch_link_decision_item_kind check (kind in (
        'bridge_moved', 'bridge_dropped', 'fact_updated', 'mapping_moved', 'parent_moved', 'merged_redirect'))
);

create index on link_decision_item (decision_id);
