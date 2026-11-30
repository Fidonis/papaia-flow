-- Non-idempotent SQL target (foreign system). Never frozen in the experiment.
create table attempts(id bigserial primary key, run_id bigint not null, kind text not null,
                      worker text not null, at double precision not null);
create table effects_amo(id bigserial primary key, run_id bigint not null, at double precision not null);
create table effects_idem(run_id bigint primary key, at double precision not null);
