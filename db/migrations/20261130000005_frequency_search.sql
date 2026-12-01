-- migrate:up

-- How far discovery has looked for a say-on-pay frequency meeting's own 10-Qs
-- and 10-Ks (BR-45 final review). Company coverage alone can't vouch for them:
-- a season is usually discovered before its proxies are extracted, when no
-- frequency meeting is stored yet, so those reports weren't looked for.
alter table meetings add column frequency_searched_through date;

-- migrate:down

alter table meetings drop column frequency_searched_through;
