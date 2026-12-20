create table pickup (
    sequence_no bigint generated always as identity primary key,
    intent varchar(80) unique not null,
    claim_until bigint,
    status varchar(16) default 'PENDING' not null
);
